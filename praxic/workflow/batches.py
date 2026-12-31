"""The life of a batch, from reserving its operations to its final report.

This module knows nothing about the graph. ``Study`` decides what to run and
passes a function that imports the results of one batch and reports on it.
"""

import fcntl
import json
import os
import platform
import secrets
import shutil
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import NamedTuple

from ..graph.records import WITH_POOLS
from ..store import Error
from . import engine, failures, machines, submission, supplies
from .pools import Pool, poll, submitter, submitting
from .state import State

LOCK_TIMEOUT = 2


def _missing_pool(pool):
    return (f"Pool {pool.name} is missing its files and has no archive. Wait for the files or restore them. "
            "Only if the entire folder was moved or lost and you verified all its workers stopped, "
            f"use praxic collect {pool.name} --confirm-ended to release its operations")


def _aside(pool):
    return (f"verify that all its work stopped and use praxic collect {pool.name} --set-aside "
            "to release it without importing results")


def _restore(pool):
    return f"Retry when its files are visible, restore them, or {_aside(pool)}"


class _UnreadableSupplier(Error):
    """The files of another pool are needed to import this batch."""

    def __init__(self, pool, batch, problem):
        self.pool = pool
        super().__init__(f"Cannot import inputs from batch {batch}. {problem}")


class Progress(NamedTuple):
    operations: dict
    unreadable: dict
    pools: dict
    pending: dict
    incompatible: list


class Commands(NamedTuple):
    """What a plan needs from the workers of one new batch."""

    order: list  # its operations, inputs first
    tasks: list  # their commands
    reuse: dict  # earlier runs that a command may turn out to repeat
    twins: dict  # operations that share a command
    asked: dict  # operations of the plan that another batch holds, as the graph wants them now
    needs: dict = {}  # {operation of the plan: those of the plan that make its inputs}
    awaits: dict = {}  # {wait: the output of another batch that the commands need}
    repeated: dict = {}  # {input that has a result: batch that computes it again}
    makes: dict = {}  # {data that its operations make: the command}
    elsewhere: dict = {}  # {operation that is not needed by the commands: the batch that keeps it}
    fed: list = []  # operations of other batches that should use what the commands make


class Batches:
    def __init__(self, home, records):
        self.home = Path(home)
        self.state = State(records)
        self.history = self.home / "history"
        # A caller that prints reports sets this, and calls ``acknowledge``
        # once they are out. Otherwise returning a report is delivery enough.
        self.defer = False
        self.locked = False
        self.passed_on = False  # whether open waits know of the last change, while locked
        self._delivered = []
        self._issues = {}  # {pool that cannot be read: why}, while locked
        self._known = {}  # {batch: (folder, manifest)}, while locked

    def path(self, name):
        return self.home / "batches" / name

    def active(self):
        """All pools that are not archived. Those of an older format only show up until the first change."""
        return sorted(map(self.path, [*self.state.owners(), *self._old()]))

    def _old(self):
        """Pools of a study in an older format, which only the version that submitted them can collect."""
        if self.state.ready:
            return []
        if self.state.records.version >= WITH_POOLS:
            return [row["name"] for row in self.state.records.db.execute(
                "SELECT name FROM pool WHERE NOT archived ORDER BY name")]
        try:
            listed = json.loads((self.home / "active-pools.json").read_bytes())
        except (FileNotFoundError, ValueError):
            listed = []
        return sorted({*listed, *(p.parent.name for p in self.path("").glob("*/manifest.json"))})

    def check_format(self):
        """The first change to a study in an older format makes it current."""
        if self.state.ready:
            return
        unread = [p.name for p in (self.home / "unreported").glob("*")
                  if (self.history / p.name / "report.json").is_file()]
        if old := [*self._old(), *self.state.unread(), *unread]:
            raise Error(f"An older version of Praxic still has work here: {', '.join(old)}. "
                        "Collect it with the version that submitted it before changing the study")

    def check_host(self, *, only=None, confirmed=False):
        """Check before recovery or import. The study lock may be local to this host.

        ``only`` one pool can be controlled whatever state the others are in.
        """
        elsewhere = {name: owner["host"] for name, owner in self.state.owners().items()
                     if owner and owner["host"] != platform.node()}
        if confirmed and only in elsewhere:
            return  # Releasing a pool must work, but importing must not race another host.
        if only is not None and not confirmed:
            elsewhere = {name: host for name, host in elsewhere.items() if name == only}
        for name, host in elsewhere.items():
            raise Error(f"Cannot check local pool {name} from here. Manage it on {host}. "
                        f"Use praxic status to inspect it. Only after verifying the run has "
                        f"stopped on {host}, use praxic collect {name} --confirm-ended")

    @contextmanager
    def _file_lock(self, *, wait):
        with (self.home / "batches.lock").open("a") as lock:
            deadline = time.monotonic() + LOCK_TIMEOUT
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise Error("Busy: another process is updating batches in this study. Try again") from None
                    time.sleep(0.01)
            yield

    @contextmanager
    def lock(self, *, wait=False, only=None, confirmed=False):
        """Protect the set of batches across planning, registration and collection."""
        with self._file_lock(wait=wait):
            self.check_format()
            self.state.records.require_current()
            self._issues.clear()
            self._known.clear()
            for name in self.state.owners():
                # A collector can die between moving the folder and saying so.
                if (self.history / name).is_dir() and not self.path(name).exists():
                    self.state.archive(name)
            self.check_host(only=only, confirmed=confirmed)
            for name, record in self.state.active().items():
                if record.submitter and record.submitter["host"] == platform.node() and not submitting(record):
                    self.state.update(name, submitter=None)  # Only this host can tell that it died.
                for batch, info in record.batches.items():
                    if not info.admitted and only in (None, name):
                        self._recover_add(self.path(name), batch, info.number)
            self.locked, self.passed_on = True, False
            try:
                yield
            finally:
                self.locked = False

    def _recover_add(self, pool, batch, number):
        """A client died while it gave this batch to the workers. Its complete manifest is there."""
        try:
            self.admit(pool, engine.addition(pool, number), number, recovering=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._issues[pool] = f"Pool {pool.name} needs attention: {exc}"

    def register(self, batch, operations, *, owner=None, machine=None, follower=None):
        """List a new pool before its first worker or submission can start."""
        with self.state.edit():
            self.state.add_pool(batch.name, owner=owner, jobs=None if owner else [], machine=machine, follower=follower)
            self.state.add_batch(batch.name, batch.name, 0, operations, admitted=True)

    def progress(self):
        """Read published files only. A launcher may archive its batch as we look."""
        progress, unreadable, pools, pending = {}, {}, {}, {}
        suppliers = supplies.Suppliers(self.home)
        incompatible = self._old()
        for name in incompatible:
            unreadable[name] = f"Pool {name} is from an older version of Praxic"
        for name, record in self.state.active().items():
            batch = self.path(name)
            try:
                parts = _parts(batch)
                view = Pool(batch, parts[batch], parts.departed, record).resolve()
                remote = view.owner and view.owner["host"] != platform.node()
                active = view.running
                pools[batch.name] = dict(_state(batch, parts), running=active)
                if view.sizes:
                    pools[batch.name]["machine"] = view.machine
                if view.conflicts:
                    pools[batch.name]["worker_conflicts"] = list(view.conflicts.values())
                if view.doubts:
                    pools[batch.name]["warnings"] = view.doubts
                if remote:
                    pools[batch.name]["remote_host"] = view.owner["host"]
                elif view.problem or view.pending:
                    pools[batch.name]["unknown"] = view.unknown
                rows = view.rows
                if rows:
                    pools[batch.name]["workers"] = rows
                claims = _claims(parts, active)
                for folder, manifest in parts.items():
                    results = engine.results(folder, manifest)
                    states = _operations(folder, manifest, results, active, batch, claims[folder])
                    progress[folder.name] = states
                    # A published result can still await import. Once released
                    # the same name can already be in progress in a later batch.
                    known = record.batches.get(folder.name)
                    elsewhere = supplies.explain(folder, manifest, states, suppliers) if active else {}
                    for name, state in states.items():
                        if (known is None or name in known.reserved) and state != "unfinished":
                            pending[name] = {"batch": folder.name, "state": state,
                                             **({"waiting": elsewhere[name]} if name in elsewhere else {})}
                    waiting = {**(submission.waiting(manifest, states, rows) if rows else {}), **elsewhere}
                    if waiting:
                        pools[batch.name].setdefault("waiting", {}).update(waiting)
            except FileNotFoundError as exc:
                if not (self.history / batch.name / "report.json").is_file():
                    unreadable[batch.name] = (f"Missing pool file: {exc}. Retry when visible"
                                              if batch.exists() else _missing_pool(batch))
            except supplies._UNREADABLE as exc:
                unreadable[batch.name] = str(exc)
                if isinstance(exc, engine.BatchFormatError):
                    incompatible.append(batch.name)
        return Progress(progress, unreadable, pools, pending, incompatible)

    # Start ------------------------------------------------------------------

    def refuse_overlap(self, operations):
        """An active batch owns its operations, also those that share a command."""
        held = self._held(operations)
        for batch, (pool, names) in held.items():
            parts = self._read(pool)
            folder = next((f for f in parts if f.name == batch), None)
            if folder is None:
                raise Error(f"Batch {batch} did not reach its workers yet, but holds {', '.join(sorted(names))}. "
                            "Try again")
            _check_publications(pool, folder, parts[folder])
            view = Pool(pool, parts[pool], parts.departed, self.state.active()[pool.name]).resolve()
            raise Error(f"Batch {batch} is still working on {', '.join(sorted(names))}. "
                        f"Collect {pool.name} later, or cancel it.{view.runner}")

    def _held(self, operations):
        """{batch: (pool, those of the operations that it holds)}"""
        held = {}
        for operation, (pool, batch) in self.state.holders(operations).items():
            held.setdefault(batch, (self.path(pool), set()))[1].add(operation)
        return dict(sorted(held.items()))

    def under_way(self):
        """(operation, its command, the results of its batch so far) for all commands that a pool still holds.

        A step that shares the command of another is not listed, because its own inputs are not used.
        """
        for name, record in self.state.active().items():
            try:
                parts = self._read(self.path(name))
            except Error:
                continue  # Its operations stay reserved under their own names.
            for folder, manifest in parts.items():
                held = record.batches[folder.name].reserved if folder.name in record.batches else ()
                results = engine.results(folder, manifest) if held else {}
                for operation in held & manifest["tasks"].keys() if held else ():
                    yield operation, manifest["tasks"][operation], results

    def pool(self, name):
        pool = self.path(name)
        if name not in self.state.owners():
            raise Error(f"No active pool {name!r}. Use praxic submit for new work")
        return pool

    def open_pool(self, name):
        pool = self.pool(name)
        parts = self._read(pool)
        if (pool / "cancel").exists():
            raise Error(f"Pool {name} was cancelled. Collect it and submit again")
        if _state(pool, parts)["closed"]:
            raise Error(f"Pool {name} is closed. Use praxic submit for new work")
        record = self.state.active()[name]
        if submitting(record):
            raise Error(f"Still submitting {name}. Retry add after submission")
        view = Pool(pool, parts[pool], parts.departed, record)
        poll([view], self.state)
        view.require_known()
        if view.conflicts:
            raise Error(" ".join(view.conflicts.values()) + " Close the pool and collect it before submitting again")
        available = view.rows
        if view.owner and view.slots[0].eligible:
            capacity = pool / "capacity.json"
            if capacity.exists():
                available = [json.loads(capacity.read_bytes())]
        if not any(row.get("eligible", True) for row in available):
            raise Error(f"No live or pending worker for {name}. Collect it and submit again")
        return pool, parts, available

    def holding(self, operations):
        """{operation: (pool, batch)} for those that an active batch has."""
        return self.state.holders(set(operations)) if self.state.ready else {}

    def join(self, commands, *, named):
        """Let new commands wait for operations that other batches still compute.

        Raises unless those batches do what the graph asks for now. ``named`` operations
        must all belong to this step, or the caller would think that they were submitted.
        """
        if not commands.asked:
            return commands
        if not commands.order:
            self.refuse_overlap(commands.asked.keys())
        below = {}
        for name, parents in commands.needs.items():
            for parent in parents:
                below.setdefault(parent, set()).add(name)
        fed = engine.reach(commands.order, below.get)
        # What the held work needs besides belongs to the step too.
        if named and (other := commands.asked.keys() - engine.reach(fed, commands.needs.get)):
            self.refuse_overlap(other)
        makers = self.require_same(commands)
        awaits = {ref["task"]: commands.awaits[ref["task"]] for task in commands.tasks
                  for ref in task["inputs"].values() if ref.get("task") in commands.awaits}
        for wait, (operation, port, fresh) in awaits.items():
            awaits[wait] = {**makers.place(operation, port), **({"fresh": fresh} if fresh else {})}
        elsewhere = sorted(commands.asked.keys() - engine.reach(commands.order, commands.needs.get))
        return commands._replace(awaits=awaits, elsewhere={name: makers.held[name][1] for name in elsewhere},
                                 fed=sorted(commands.asked.keys() & fed))

    def queued_in(self, root, commands, requested):
        """The batch of this pool that already does exactly what is requested, or None."""
        held = self.holding(commands.asked)
        if len({held[name] for name in requested}) > 1 or held[requested[0]][0] != root.name:
            return None  # One receipt names one batch.
        self.require_same(commands, wanted=True)
        return held[requested[0]][1]

    def _part(self, pool, batch):
        """A manifest never changes. Read each one once per lock."""
        if batch not in self._known:
            self._known.update((folder.name, (folder, manifest)) for folder, manifest in self._read(self.path(pool)).items())
        return self._known[batch]

    def _manifest(self, pool, batch):
        return self._part(pool, batch)[1]

    def require_same(self, commands, *, wanted=False):
        """Raise unless other batches do what is asked for now, and can still finish it."""
        asked, new = commands.asked, set(commands.order)
        makers = supplies.Makers(self.holding(asked), self._manifest)
        places = {name: makers.command(name) for name in asked}
        found = supplies.Suppliers(self.home).find(places)
        for name, at in places.items():
            result = found.get(name)
            if result is None and (self.path(at["pool"]) / "cancel").exists():
                raise Error(f"Batch {at['batch']} was cancelled before it finished {name}. "
                            f"Collect {at['pool']} once it has stopped, then try again")
            if result and result["status"] in engine.DEAD and not engine.damaged(result):
                raise Error(f"{supplies.outcome(at, result)['error'].rstrip('.')}. "
                            f"Run praxic collect {at['pool']}, then try again")
        checked, lost = {}, {}
        for name, at in places.items():
            batch = at["batch"]
            if batch not in checked:
                folder, manifest = self._part(at["pool"], batch)
                checked[batch] = manifest, _check_publications(self.path(at["pool"]), folder, manifest)
                lost |= self._lost_repeats(batch, folder, manifest)
            if not _same_request(asked[name], name, batch, *checked[batch], makers, new, wanted):
                raise Error(f"Batch {batch} works on a different recipe, input or request for {name}. "
                            f"Wait for it to finish, then run praxic collect {at['pool']} and try again, or cancel it")
            for parent in engine._parents(checked[batch][0]["tasks"][at["task"]]):
                data, answer = supplies.data_of(parent), lost.get((batch, parent))
                # The wait goes on if this work makes the data, somebody set it by hand or another batch makes it now.
                if (answer and data not in commands.makes and (maker := asked[name]["sources"].get(data))
                        and self.holding({maker}).get(maker, (0, at["batch"]))[1] in (at["batch"], answer.get("batch"))):
                    raise Error(f"{name} in batch {batch} waits for a repeat that will not come. "
                                f"{answer['error'].rstrip('.')}. "
                                f"Cancel {at['pool']} or let it give up, collect it, then try again")
        return makers

    def _lost_repeats(self, batch, folder, manifest):
        """{(batch, wait): its end}, for those of a repeat that did not come. No earlier result can replace it."""
        if not any(at.get("fresh") for at in manifest["awaits"].values()):
            return {}
        log = supplies.Log(folder, manifest).read()
        return {(batch, name): answer for name, answer in supplies.Suppliers(self.home).judge(log).items()
                if answer["status"] in engine.DEAD and answer.get("fresh")}

    # Wait for other batches -------------------------------------------------

    def _waiting(self):
        """[(pool, batch, log)] of the active batches that still wait for something."""
        found = []
        for pool, record in self.state.active().items():
            root = self.path(pool)
            for name, batch in record.batches.items():
                try:
                    folder = engine.addition(root, batch.number) if batch.number else root
                    if not (folder / "supplies").is_dir():
                        continue
                    log = supplies.Log(*self._part(pool, name)).read()
                except supplies._UNREADABLE:
                    continue  # Others say what is wrong with it.
                if log.open:
                    found.append((pool, name, log))
        return found

    def waiting_for(self, operations):
        """Inputs that active batches with these operations still need from another batch."""
        batches = {batch for _, batch in self.holding(operations).values()}
        return {supplies.data_of(wait) for _, batch, log in self._waiting() if batch in batches for wait in log.open}

    def redirect(self, present):
        """Point open waits at the value that they need, or at the batch that computes it now.

        ``present`` gives {data: (its digest if the graph has a fitting one, the operation
        that makes it, the port)}. This only follows from the present state, so the next change makes up
        for one that was interrupted.
        """
        self.passed_on = True
        try:
            waiting = self._waiting()
            if not waiting:
                return
            now = present({supplies.data_of(name) for *_, log in waiting for name in log.open})
            makers = supplies.Makers(self.holding({operation for _, operation, _ in now.values()}), self._manifest)
        except supplies._UNREADABLE:
            return  # The change itself succeeded. Status still shows what this waits for.
        suppliers, needs, active = supplies.Suppliers(self.home), self._needs(waiting), self.state.owners()

        def gone(at):
            return at["pool"] not in active and not suppliers.source(at).visible()

        for pool, batch, log in waiting:
            try:
                while True:  # Workers may write down what they got as we look. Each entry ends some waits.
                    turn, answers = log.turn, suppliers.judge(log)
                    old, changes = dict(log.at), {}
                    for name, at in log.open.items():
                        new = makers.better(
                            at, now.get(supplies.data_of(name)), answers.get(name), gone=gone,
                            circular=lambda to, wait=(pool, batch, name): wait in engine.reach([_node(to)], needs))
                        if new:
                            changes[name] = log.at[name] = new  # The next one must not close a circle with it.
                    log.at = old
                    if not changes or log.publish(changes) or log.turn == turn:
                        break
            except supplies._UNREADABLE:
                continue

    def _needs(self, waiting, pool=None, commands=None, after=None):
        """What must happen before a (pool, batch, command or wait), or before the ("start" or "end", pool).

        This is the one answer to whether something can ever happen: it cannot if it needs itself. ``commands``
        are new ones for ``pool``, in no batch yet. If the pool is new, ``after`` says what would hold back its jobs.
        """
        logs, known, new = {batch: log for _, batch, log in waiting}, {}, {}
        if commands:
            new = {task["name"]: [(pool, None, parent) for parent in engine._parents(task)] for task in commands.tasks}
            new |= {wait: [_node(at)] for wait, at in commands.awaits.items()}

        def pool_needs(what, name):
            root, active = self.path(name), name in self.state.owners()
            if what == "start":
                conditions = dict(after or {}) if name == pool else {}
                if active and not _occupied(root / "workers"):  # nothing holds back jobs that already started
                    conditions |= self._manifest(name, name).get("after", {})
                return [("start" if kind == "after" else "end", other) for other, kind in conditions.items()]
            if (root / "cancel").exists():
                return []
            batches = self._read(root) if active else {}
            return [("start", name), *((name, None, command) for command in new if name == pool),
                    *((name, folder.name, command) for folder, part in batches.items() for command in part["tasks"])]

        def look(node):
            if len(node) == 2:
                return pool_needs(*node)
            name, batch, command = node
            if batch is None:
                return [("start", name), *new.get(command, ())]
            if batch in logs and command in logs[batch].at:
                at = logs[batch].open.get(command, {})
                again = commands.makes.get(supplies.data_of(command)) if commands and at else None
                return [*([_node(at)] if "batch" in at else []), *([(pool, None, again)] if again else [])]
            task = self._manifest(name, batch)["tasks"].get(command)
            return [("start", name), *((name, batch, parent) for parent in engine._parents(task))] if task else []

        def needs(node):
            if len(node) == 3 and supplies.is_wait(node[2]):
                return look(node)  # A redirect changes these.
            if node not in known:
                try:
                    known[node] = look(node)
                except supplies._UNREADABLE:
                    known[node] = []
            return known[node]

        return needs

    def _stuck(self, pool, commands, after=None):
        """A pool whose jobs would only start after work that waits for them, or None."""
        waiting = self._waiting()
        if not waiting and not commands.awaits:
            return None
        needs = self._needs(waiting, pool, commands, after)
        # There was no such circle before, so it goes through the new work.
        ahead = engine.reach([("start", pool), *((pool, None, task["name"]) for task in commands.tasks)], needs)
        return next((node[1] for node in sorted(n for n in ahead if n[0] == "start" and len(n) == 2)
                     if node in engine.reach(needs(node), needs)), None)

    def fed(self, batch, commands):
        """{operation elsewhere that needs the new work of this batch: whether it will use it}

        Each input on the way there counts, also those that arrived or were given up as we looked.
        """
        makers, logs = supplies.Makers(self.holding(commands.fed), self._manifest), {}

        def reached(at):
            found, todo, seen = False, [at], set()
            while todo:
                at = todo.pop()
                if at["batch"] == batch:
                    found = True
                if at["batch"] == batch or _node(at) in seen:
                    continue
                seen.add(_node(at))
                try:
                    folder, manifest = self._part(at["pool"], at["batch"])
                except Error:
                    continue  # It was collected, so nothing there still changes.
                log = logs.get(at["batch"]) or logs.setdefault(at["batch"], supplies.Log(folder, manifest).read())
                for parent in engine._parents(manifest["tasks"][at["task"]]):
                    if not supplies.is_wait(parent):
                        todo.append({**at, "task": parent})
                        continue
                    now = log.made.get(parent) or log.at[parent]
                    if "error" in now or supplies.data_of(parent) in commands.makes and now.get("batch") != batch:
                        return False
                    if "batch" in now:
                        todo.append(now)
            return found

        return {name: name in makers.held and reached(makers.command(name)) for name in commands.fed}

    def early(self, batch):
        """Pools whose jobs still wait in the queue, but for the end of other work than this batch, which they need."""
        return sorted({pool for pool, _, log in self._waiting()
                       if pool != batch.partition(".")[0] and any(at.get("batch") == batch for at in log.open.values())
                       and self._manifest(pool, pool).get("after") and not _occupied(self.path(pool) / "workers")})

    def start_after(self, batch, commands, machine):
        """{pool: "after" or "afterany"} and the sbatch condition, if none of the commands can do anything earlier.

        A job that waits in the queue costs nothing. One that has started pays for its wait and may reach its
        time limit. A pool that stays open for additions says little by ending, so only wait for its start.
        """
        kinds, jobs, records = {}, {}, self.state.active()
        for pool in sorted({at["pool"] for at in commands.awaits.values()}):
            record, root = records[pool], self.path(pool)
            if record.machine != machine or not record.jobs:
                continue
            # Slurm may refuse to wait for a job that ended long ago, and one that left has nothing more to do.
            parts = self._read(root)
            slots = Pool(root, parts[root], parts.departed, record).resolve().slots
            if ids := [job for i, (job, slot) in enumerate(zip(record.jobs, slots))
                       if job not in record.outcomes.get("disputes", {}) and slot.lifetime != "ended" and i not in parts.departed]:
                state = _state(root, parts)
                kinds[pool] = "after" if state["idle_seconds"] and not state["closed"] else "afterany"
                jobs[pool] = ids
        held_back = {wait for wait, at in commands.awaits.items() if at["pool"] in kinds}
        inside = {t["name"] for t in commands.tasks}
        if any(not (parents & held_back or parents & inside) for parents in map(engine._parents, commands.tasks)):
            return {}, None
        if not kinds or self._stuck(batch.name, commands, kinds):
            return {}, None
        return kinds, ",".join(":".join([kinds[pool], *jobs[pool]]) for pool in kinds)

    def require_startable(self, pool, commands):
        if late := self._stuck(pool, commands):
            advice = "Submit this as a new pool" if pool in self.state.owners() else (
                f"Wait until they start, or cancel {late} and submit its work again together with this")
            raise Error(f"The jobs of pool {late} start only after work that would now wait for them. {advice}")

    def _check_pool(self, pool):
        if pool in self._issues:
            raise Error(self._issues[pool])

    def close_pool(self, name):
        pool = self.pool(name)
        self._check_pool(pool)
        try:
            parts = _parts(pool)
            number = parts.next_slot
            while not (closed := engine.close_slot(pool, number)):
                winner = engine.read_slot(pool, number)
                if not winner or "departed" not in winner:
                    closed = winner == {}
                    break
                number += 1
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Error(f"Pool {name} needs attention: {exc}") from None
        if not closed:
            raise Error(f"Cannot confirm closure of {name}. Retry praxic close {name}")
        return {"closed": name}

    def stage(self, folder):
        """Clear what a client left here that died before it reserved anything."""
        if folder.exists():
            self._discard(folder)

    def add(self, pool, folder, number, operations):
        """Reserve the operations of a complete batch, then offer it to the workers."""
        self.state.add_batch(pool.name, folder.name, number, operations, admitted=False)
        self.admit(pool, folder, number)

    def admit(self, pool, folder, number, *, recovering=False):
        slot = engine.entry(pool, number)
        try:
            os.link(folder / "manifest.json", slot)
        except OSError as exc:
            try:
                if (os.path.samefile(folder / "manifest.json", slot)
                        or slot.read_bytes() == (folder / "manifest.json").read_bytes()):
                    self.state.admitted(folder.name)
                    return
                winner = engine.read_slot(pool, number)
                if winner and "departed" in winner:
                    self._withdraw(folder)
                    if recovering:
                        return
                    raise Error(f"A worker left {pool.name} during add. Retry add to check remaining capacity")
                closed = winner == {}
            except OSError:
                closed = False
            if not closed:
                raise Error(f"Cannot confirm addition to {pool.name}: {exc}. "
                            f"Run praxic collect {pool.name} before retrying") from None
            self._withdraw(folder)
            if recovering:
                return
            raise Error(f"Pool {pool.name} closed during add. Use praxic submit for new work") from None
        self.state.admitted(folder.name)

    @contextmanager
    def unstarted(self, pool):
        """Set up a new pool. If anything goes wrong, nobody can have started it, so leave nothing reserved."""
        try:
            yield
        except BaseException:
            self.state.drop_pool(pool.name)
            if pool.exists():
                self._discard(pool)
            raise

    def _withdraw(self, folder):
        """The workers never got this batch."""
        self.state.drop_batch(folder.name)
        self._discard(folder)

    @contextmanager
    def submission(self, batch, bring_in, adapter, ref):
        """Take this under the study lock. If this process dies, any client can take over."""
        process, done = submitter()
        self.state.update(batch.name, submitter=process)
        known = []
        try:
            yield lambda slots: submission.submit(adapter, ref, batch, slots, known, self.state)
        except BaseException as exc:
            record = self.state.active().get(batch.name)
            if record and not known and not record.request:  # we never asked for a job
                with self.lock(wait=True), self.unstarted(batch):
                    raise
            if not isinstance(exc, Error):
                raise
            if known:
                told = f"{exc}. Already submitted {', '.join(known)}. Run praxic collect {batch.name}"
                if isinstance(exc, machines.Rejected):
                    raise machines.Rejected(told, later=exc.later) from None
                raise Error(told) from None
            if not isinstance(exc, machines.Rejected):
                raise
            # A definite refusal of the first request ends the entire allocation.
            # Keep the report and deliver the error now, before anyone else collects it.
            with self.lock(wait=True):
                done()
                self.state.update(batch.name, submitter=None)
                report = self._collect(bring_in, {batch: self._read(batch)})[batch.name]
                self._acknowledge(batch.name, _problems(batch.name, report))
            raise machines.Rejected(f"{exc}. See praxic collect {batch.name}", later=exc.later) from None
        finally:
            done()
            self.state.update(batch.name, submitter=None)

    def _cancel_warning(self, name):
        """Other batches that still need an unpublished result of this pool."""
        waiting = {f"{at['operation']} for batch {batch}": at
                   for pool, batch, log in self._waiting() if pool != name and not (self.path(pool) / "cancel").exists()
                   for at in log.open.values() if at.get("pool") == name}
        missing = waiting.keys() - supplies.Suppliers(self.home).find(waiting).keys()
        if missing:
            return f"Other batches were waiting for {', '.join(sorted(missing))}"

    def cancel(self, name):
        batch, pools = self.path(name), self.state.active()
        if name not in pools:
            for pool, record in pools.items():
                if name in record.batches:
                    raise Error(f"{name} shares its workers. To stop the entire pool run praxic cancel {pool}")
            raise Error(f"There is no batch {name!r}")
        record = pools[name]
        try:
            manifest = engine.load(batch)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            if record.owner and not batch.exists():
                raise Error(_missing_pool(batch)) from None
            # The database knows enough to stop the workers.
            manifest = {"owner": record.owner} if record.owner else {"capacities": [{}] * max(1, len(record.jobs or ()))}
            damage = f"Cannot read the manifest ({exc})"
        else:
            damage = None
        # A worker can close its wait as soon as it sees the cancellation.
        try:
            dependents = self._cancel_warning(name)
        except Exception as exc:  # A warning must never prevent stopping the jobs.
            dependents = f"Could not check which batches were waiting for {name} ({exc})"
        detail = f". {dependents}" if dependents else ""
        marker_error = None
        try:
            engine.cancel(batch)  # Tell workers before relying on any adapter call.
        except OSError as exc:
            marker_error = f"Could not ask workers to stop through the study folder ({exc})"
        marker = marker_error or "Cancellation marked for the workers in the study folder"
        view = Pool(batch, manifest, record=record)
        try:
            poll([view], self.state)
        except (Error, OSError) as exc:
            if not hasattr(view, "slots"):
                raise Error(f"{marker}. Cannot check jobs for {name}: {exc}{detail}") from None
            if not view.problem:
                damage = damage or f"Could not update the pool during cancellation ({exc})"
        # A worker may already have seen the marker and exited while we polled.
        if view.submitting:
            raise Error(f"{marker}. Submission in progress, retry praxic cancel {name} after the reply{detail}")
        # Multiple live matches for an uncertain name veto confirmation but do
        # not tell us which jobs we own. Only stop identified jobs.
        if view.unchecked and not view.cancellable:
            raise Error(f"{marker}. {view.unchecked}. Retry praxic cancel {name}{detail}")
        jobs = dict(sorted(view.cancellable.items()))
        if jobs:
            try:
                machines.cancel(view.machine, jobs)
            except Error as exc:
                raise Error(f"{marker}. {exc}. Retry praxic cancel {name}{detail}") from None
        elif marker_error and view.running:
            raise Error(f"{marker_error}. Check the jobs directly. Retry praxic cancel {name}{detail}")
        report = {"cancelled": name}
        ended = None if view.running else f"Pool {name} has ended. Run praxic collect {name}"
        unsent = None
        if not jobs and view.machine and view.running:
            unsent = "Asked workers to stop through the study folder. Check queued jobs directly."
        notices = dependents, damage, marker_error, ended, unsent, view.unknown, *view.doubts, self._unread_warning({name})
        if warnings := [w for w in notices if w]:
            report["warnings"] = warnings
        return report

    # Collect ----------------------------------------------------------------

    def collect(self, bring_in, name=None, *, confirm_ended=False, set_aside=False):
        """Report on active batches, or on a named one even after it ended."""
        if (confirm_ended or set_aside) and name is None:
            raise Error("Name the batch whose submission you checked")
        if name is None:
            batches = self._readable()
            reports = {**self._unread(), **self._collect(bring_in, batches, independent=True)}
            if self._issues:  # Only now, so that one damaged pool cannot hold up the others.
                raise self._interrupted(reports, Error(". ".join(self._issues.values())))
        else:
            parent, _, suffix = name.rpartition(".")
            if parent and suffix.isdigit():
                if confirm_ended or set_aside:
                    raise Error(f"Name the whole pool, {parent}")
                full = self._collect_one(bring_in, parent, False)[parent]
                if name not in full.get("additions", {}):
                    raise Error(f"There is no batch {name!r}")
                part = full["additions"][name]
                reports = {name: {**part, "pool_running": full["running"], "closed": full["closed"],
                                  "job_ids": full["job_ids"], "jobs": full["jobs"]}}
                if "workers" in full:
                    reports[name]["workers"] = full["workers"]
                    if "machine" in full:
                        reports[name]["machine"] = full["machine"]
                if "archive" in full:
                    reports[name]["archive"] = full["archive"]
                if any(batch != name for batch, _, _ in self._outstanding(parent, full)):
                    reports[name].setdefault("warnings", []).append(
                        f"Unread failures in other batches of this pool. Run praxic collect {parent}")
            else:
                reports = self._collect_one(bring_in, name, confirm_ended, set_aside)
            if warning := self._unread_warning({reports[name].get("pool", name)}):
                reports[name].setdefault("warnings", []).append(warning)
        for key, report in reports.items():
            summarize(report, pool_running=report.get("pool_running"))
            self.deliver(report.get("pool", key), _problems(key, report))
        return reports

    def settle(self, bring_in, operations=None):
        """Collect before new work. Stop if something needs attention, else return warnings."""
        unread, batches = self._unread(), self._readable()
        records = self.state.active()
        for pool in self._issues:
            if operations is None or operations & records[pool.name].reserved:
                self._check_pool(pool)
        if operations is not None:
            batches = {b: parts for b, parts in batches.items()
                       if any(operations.intersection(m["order"]) for m in parts.values())}
        reports = {**unread, **self._collect(bring_in, batches, automatic=True)}
        self.check_retries(operations, reports)
        warnings = [f"Batch {name}: {warning}" for name, r in reports.items() for warning in r.get("warnings", [])]
        warnings.extend(self._issues.values())
        if operations is not None and (warning := self._unread_warning(set())):
            warnings.append(warning)
        return warnings

    def check_retries(self, operations, reports=None):
        """Stop once for an earlier problem with work this call would repeat."""
        if reports is None:
            reports = self._unread()
        problems = {}
        for name, report in reports.items():
            pending = self._outstanding(name, report)
            if operations is not None:
                pending = {key for key in pending if key[1] in operations}
            if pending:
                problems[name] = pending
        if notices := _notices(reports, problems):
            for name, keys in problems.items():
                self.deliver(name, keys)
            raise Error(". ".join([*notices, "No new work started"]))

    def _unread_warning(self, selected):
        pending = [name for name in self.unreported() if name not in selected]
        if pending:
            return f"Unread failures in other batches: {', '.join(pending)}. Run praxic collect"
        return None

    def finish_local(self, batch, bring_in):
        """Import what a local worker did. Keep its logs with the report."""
        (batch / "ended").touch()
        return self._collect(bring_in, {batch: self._read(batch)})[batch.name]

    def _discard(self, batch):
        """A crash during recursive removal must not leave a partial active batch."""
        retired = self.home / "discard" / secrets.token_hex(12)
        retired.parent.mkdir(exist_ok=True)
        batch.rename(retired)
        # The study lock also covers earlier, interrupted removals.
        for folder in retired.parent.iterdir():
            shutil.rmtree(folder)

    def _collect_one(self, bring_in, name, confirm_ended, set_aside=False):
        if not name or Path(name).name != name or name == "..":
            raise Error(f"Invalid batch name {name!r}")
        pool = self.path(name)
        if name not in self.state.owners():
            if not pool.exists() and ((self.history / name).is_dir() or name in self.state.unread()):
                return {name: self._saved(name)}
            if not (pool / "manifest.json").is_file():
                raise Error(f"There is no batch {name!r}")
            self._adopt(pool, confirmed=confirm_ended or set_aside)
        if confirm_ended or set_aside:
            if not pool.exists():
                return {name: self._release_missing(pool)}
            if set_aside:
                try:
                    return {name: self._set_aside(pool)}
                except OSError as exc:
                    raise Error(f"Cannot set aside pool {name} ({exc}). Check access to its folder and retry") from None
            self._refuse_live(pool)
        try:
            return self._collect(bring_in, {pool: self._read(pool)}, confirm_ended=confirm_ended)
        except (Error, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            if not confirm_ended:
                raise
            raise Error(f"{exc}. If this stays so, {_aside(pool)}") from None

    def _adopt(self, pool, *, confirmed):
        """List a pool whose folder came back, from its files alone."""
        try:
            parts = _parts(pool)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise Error(f"Cannot read the folder of {pool.name}, which holds no work in this study: {exc}. "
                        "Restore its files or move it out of .praxic/batches") from None
        owner = parts[pool].get("owner")
        try:
            batches = json.loads((pool / "imported.json").read_bytes())
            if not isinstance(batches, dict) or not all(
                    isinstance(entry, dict) and isinstance(entry.get("reserved"), list)
                    and all(isinstance(op, str) for op in entry["reserved"])
                    and isinstance(entry.get("report"), dict) for entry in batches.values()):
                raise ValueError("invalid batch records")
        except FileNotFoundError:
            batches = {}
        except (OSError, ValueError) as exc:
            raise Error(f"Cannot restore {pool.name} from imported.json ({exc}). Restore the saved file first") from None
        told = submission.announced(pool)
        with self.state.edit():
            self.state.drop_pool(pool.name)  # It may have been archived before.
            self.state.add_pool(pool.name, owner=owner, jobs=None if owner else told.jobs,
                                request=told.request, outcomes=told.outcomes, machine=parts[pool].get("machine"))
            for folder, manifest in parts.items():
                number = 0 if folder == pool else int(folder.name.rpartition(".")[2])
                saved = batches.get(folder.name, {})
                self.state.add_batch(pool.name, folder.name, number, manifest["order"], admitted=True,
                                     reserve=saved.get("reserved"))
                if "report" in saved:
                    self.state.save_report(folder.name, saved["report"], ())
        self.check_host(only=pool.name, confirmed=confirmed)

    def _release_missing(self, pool):
        """Only explicit confirmation of this exact pool can release a missing directory."""
        error = self._refuse_live(pool)
        # A cached negative lookup cannot distinguish a moved pool from a
        # temporarily invisible one. Exclusive creation reaches the server.
        try:
            pool.mkdir(parents=True)
            pool.rmdir()
        except OSError as exc:
            raise Error(f"Cannot confirm the absence of pool {pool.name}: {exc}. Retry when visible") from None
        return self._released(pool, "Missing pool confirmed ended", error)

    @staticmethod
    def _preserve(pool, name):
        """Keep even an unreadable file or directory while rebuilding a recovery record from SQLite."""
        try:
            (pool / name).rename(pool / f"{name}.previous-{secrets.token_hex(4)}")
        except FileNotFoundError:
            pass

    def _set_aside(self, pool):
        """The way out if a pool cannot be collected. Keep all its files, but let the work run again."""
        error = self._refuse_live(pool)
        record = self.state.active()[pool.name]
        if record.jobs is not None:
            self._preserve(pool, "jobs.json")
            # After release only jobs.json can tell a returning pool about disputed numbers.
            submission.announce(pool, record.jobs, record.request, record.outcomes)
        # If the folder comes back, never import again what a newer result may have replaced.
        self._preserve(pool, "imported.json")
        engine.save(pool / "imported.json", {
            name: {"reserved": sorted(batch.reserved), "report": self.state.report(name)}
            for name, batch in record.batches.items() if len(batch.reserved) < len(batch.operations)})
        kept = self.home / "set-aside" / pool.name
        kept.parent.mkdir(exist_ok=True)
        if kept.exists():
            kept = kept.with_name(f"{pool.name}-{secrets.token_hex(3)}")
        pool.rename(kept)
        return self._released(pool, f"Pool set aside. Its files are in {kept.relative_to(self.home.parent)}. If they "
                                    f"can be read again, move the folder back to .praxic/batches/{pool.name} "
                                    f"and run praxic collect {pool.name} before running its work", error)

    def _refuse_live(self, pool):
        """Confirmation never overrides a job or worker we can see. Return any queue error."""
        record = self.state.active()[pool.name]
        if submitting(record):
            raise Error(f"Another process is still submitting {pool.name}. Retry afterwards")
        selected = machines.requests(pool, record.jobs or (), (record.request or {}).get("name"))
        queue = machines.poll(record.machine, selected, check=pool) if record.machine else machines.Queue()
        self.state.remember_disputes(pool, record, selected, queue)
        queue.refuse_live(pool, selected)
        if record.owner and engine._alive_here(record.owner):
            raise Error(f"Pool {pool.name} still has active work. The run with PID {record.owner['pid']} on "
                        f"{record.owner['host']} is still active. Stop it or retry later")
        if sign := engine.seen_alive(pool):
            raise Error(f"Pool {pool.name} still has active work. {sign}. Stop it or retry later")
        return queue.error

    def _released(self, pool, stopped, error):
        self.state.drop_pool(pool.name)
        self._issues.pop(pool, None)
        report = dict(pool=pool.name, running=False, missing_pool=True, operations={}, ran=[], reused=[],
                      failed={}, blocked=[], unfinished=[],
                      stopped=f"{stopped}. Released its operations with no results imported")
        if error:
            _warn_unchecked(report, error)
        return report

    def _read(self, pool):
        """The batches of a pool. Raises unless all that the workers were given are visible."""
        self._check_pool(pool)
        given = self.state.given(pool.name)
        if given is None:
            raise Error(f"No active pool {pool.name!r}. See praxic collect {pool.name}")
        try:
            return _parts(pool, given)
        except supplies._UNREADABLE as exc:
            self._issues[pool] = (f"Pool {pool.name} needs attention: {exc}. {_restore(pool)}"
                                  if pool.exists() else _missing_pool(pool))
        raise Error(self._issues[pool])

    def _readable(self):
        """{pool: batches}. The others need attention, but hold up only their own operations."""
        batches = {}
        for pool in map(self.path, self.state.owners()):
            try:
                batches[pool] = self._read(pool)
            except Error:
                pass  # It is among the issues now.
        return batches

    def _collect(self, bring_in, batches, *, confirm_ended=False, automatic=False, independent=False):
        records = self.state.active()
        for batch in batches:
            if automatic and submitting(records[batch.name]):
                raise Error(f"Busy: another process is submitting batch {batch.name}. Try again")
        reports, suppliers = {}, supplies.Suppliers(self.home)
        try:
            views = {b: Pool(b, parts[b], parts.departed, records[b.name], confirmed=confirm_ended)
                     for b, parts in batches.items()}
            poll(views.values(), self.state, collecting=True, independent=independent)
            if automatic:
                for view in views.values():
                    if not view.pending:
                        view.require_known()
        except Error as exc:
            raise self._interrupted(reports, exc) from None
        # A machine can be unreachable while its published results are readable.
        # Let other batches import the inputs they used before reporting these problems.
        deferred, keep = {}, set()
        for batch, view in views.items():
            if independent and view.problem:
                deferred[batch] = view.unknown or view.problem
                continue
            try:
                parts = batches[batch]
                report = _pool_report(self.state, batch, parts, self._with_supplies(bring_in), view.running,
                                      release=not view.submitting and not view.unknown)
                report.update(jobs=view.jobs, job_ids=view.ids, running=view.running)
                if view.doubts:
                    for part in _reports(report):
                        part.setdefault("warnings", []).extend(view.doubts)
                if view.conflicts:
                    for part in _reports(report):
                        part["worker_conflicts"] = list(view.conflicts.values())
                rows = view.rows
                if rows:
                    report["machine"] = view.machine
                    report["workers"] = rows
                for folder, manifest in parts.items():
                    part = report if folder == batch else report["additions"][folder.name]
                    waiting = submission.waiting(manifest, part["operations"], rows) if rows else {}
                    if view.running:
                        waiting |= supplies.explain(folder, manifest, part["operations"], suppliers)
                    if waiting:
                        part["waiting"] = waiting
                if view.outcomes:
                    report["job_outcomes"] = view.outcomes
                    states = ", ".join(f"{j} {state}" for j, state in view.outcomes.items())
                    for part in _reports(report):
                        if "stopped" in part:
                            label = view.machine["name"] if view.external else "Slurm"
                            part["stopped"] += f". {label} reported {states}"
                if view.submitting:
                    report["submitting"] = True
                elif view.request and view.problem == view.unchecked:
                    submission.add_submission_details(view.request, report)
            except (Error, OSError, json.JSONDecodeError, sqlite3.OperationalError) as exc:
                if independent and isinstance(exc, _UnreadableSupplier):
                    keep.add(exc.pool)  # Its own report may have counted a missing result as unfinished.
                    deferred[batch] = f"Cannot collect batch {batch.name}: {exc}"
                    continue
                raise self._interrupted(reports, exc, batch) from None
            if view.unknown:
                report["unknown"] = view.unknown
                report.setdefault("warnings", []).append(view.unknown)
                if view.pending:
                    report["unconfirmed"] = view.pending
            reports[batch.name] = report
        self._issues.update(deferred)
        # Archive last, so that an error in a later batch cannot hide an
        # earlier failure on retry. Importing again is harmless.
        for batch, view in views.items():
            if batch in deferred or batch in keep:
                continue
            report = reports[batch.name]
            if not report["running"]:
                if confirm_ended:
                    report["confirmed_ended"] = True
                    if view.unchecked:
                        _warn_unchecked(report, view.unchecked)
                try:
                    self._archive(batch, report)
                except OSError as exc:
                    raise self._interrupted(reports, exc, batch) from None
        return reports

    def _with_supplies(self, bring_in):
        """Import what a batch used from others first, or its results would look out of date.

        This follows from the very results that are imported. Another look could show other entries.
        """
        seen = set()  # what we made sure of already. Each addition may have used more of the same batch

        def together(folder, manifest, results):
            sources = {}
            for wait in manifest["awaits"]:
                made = results.get(wait, {})
                if "batch" in made:
                    names, used = sources.setdefault((made["pool"], made["batch"]), (set(), {}))
                    names.add(made["operation"])
                    if made["status"] in ("supplied", "failed"):
                        outputs = used.setdefault(made["task"], {})
                        if made["status"] == "supplied":
                            outputs[made["output"]] = made["digest"]
            for (pool, batch), (names, used) in sources.items():
                more = {(batch, "operation", name) for name in names} | {(batch, "command", name) for name in used}
                if more <= seen or not names & self.state.reserved(batch):
                    continue
                seen.update(more)
                try:
                    source, theirs = self._part(pool, batch)
                except Error as exc:
                    raise _UnreadableSupplier(self.path(pool), batch, exc) from None
                # Leave the report and the release to a collection of that batch.
                _report(self.state, self.path(pool), source, theirs, together, True, False, [], used=used)
            return bring_in(folder, manifest, results)

        return together

    def _interrupted(self, reports, exc, batch=None):
        """Name every known problem along with the error that stopped collection."""
        message = f"Cannot collect batch {batch.name}: {exc}" if batch else str(exc)
        known = {**self._unread(), **reports}
        pending = {name: keys for name, report in known.items() if (keys := self._outstanding(name, report))}
        return Error(". ".join([message, *_notices(known, pending)]))

    # Reports ----------------------------------------------------------------

    def _archive(self, batch, report):
        """Publish the report together with the original logs and worker results."""
        destination = self.history / batch.name
        destination.parent.mkdir(exist_ok=True)
        report["archive"] = str(destination.relative_to(self.home.parent))
        engine.save(batch / "report.json", report)
        self.state.update(batch.name, problems=sorted(_problems(batch.name, report)))
        batch.rename(destination)
        self.state.archive(batch.name)

    def _saved(self, name):
        """The final report. If its file is lost, the database still knows what went wrong."""
        try:
            return json.loads((self.history / name / "report.json").read_bytes())
        except (OSError, ValueError) as exc:
            problems = sorted(self.state.problems(name))
            return dict(pool=name, running=False, missing_pool=True, operations={op: state for _, op, state in problems},
                        ran=[], reused=[], failed={}, blocked=[], unfinished=[], problems=problems,
                        stopped=f"The report in .praxic/history/{name} cannot be read ({exc})")

    def _unread(self):
        return {name: self._saved(name) for name in self.unreported()}

    def unreported(self):
        return self.state.unread()

    def _outstanding(self, name, report):
        seen = self.state.delivered(name)
        return set() if seen is None else _problems(name, report) - seen

    def deliver_report(self, name, report):
        self.deliver(name, _problems(name, report))

    def deliver(self, name, keys):
        """Acknowledge only the outcomes this caller actually received."""
        if not keys:
            return
        if self.defer:
            self._delivered.append((name, keys))
        else:
            self._acknowledge(name, keys)

    def _acknowledge(self, name, keys):
        self.state.deliver(name, keys)

    def acknowledge(self):
        """After the CLI printed its reports. Only what it printed counts, whatever was collected since."""
        with self.state.edit() if self._delivered else nullcontext():
            while self._delivered:
                self._acknowledge(*self._delivered.pop())


def _problems(name, report):
    if "problems" in report:
        return set(map(tuple, report["problems"]))
    keys = set()
    for batch, part in [(name, report), *report.get("additions", {}).items()]:
        if part.get("worker_conflicts"):
            keys.update((batch, op, "worker conflict") for op in part["operations"])
        keys.update((batch, op, "not followed") for op in part.get("not_followed", ()))
        for state in ("failed", "blocked", "unfinished"):
            # Each failed command carries the notice for its descendants.
            # Independent failures still have their own keys.
            if state == "blocked" and part["failed"]:
                continue
            if state != "unfinished" or not report.get("running"):
                keys.update((batch, op, state) for op in part[state])
        for wait in part.get("awaits", {}).values():  # Nothing in this batch says that these did not run.
            keys.update((batch, op, "blocked") for op in wait.get("blocks", ()))
    return keys


def _reports(report):
    yield report
    yield from report.get("additions", {}).values()


def summarize(report, *, pool_running=None):
    """Derive the outcome on return, including when reading an older archive."""
    if pool_running is not None:
        report["running"] = pool_running and bool(report["unfinished"])
    running = report.get("running", False)
    additions = report.get("additions", {}).values()
    for part in additions:
        summarize(part, pool_running=running)
    if additions:
        # A later addition can retry a failed operation with the same name.
        report["pool_counts"] = dict(Counter(state for batch in _reports(report)
                                             for state in batch["operations"].values()))
    report["succeeded"] = (
        not (running or report["failed"] or report["blocked"] or report["unfinished"]
             or report.get("elsewhere") or report.get("unreached")
             or report.get("not_followed") or report.get("not_chosen") or report.get("worker_conflicts") or report.get("missing_pool"))
        and all(part["succeeded"] for part in additions)
    )


def _warn_unchecked(report, error):
    report.setdefault("warnings", []).append(
        f"Released on your word alone, because the queue could not be checked ({error})")


def _notices(reports, problems):
    notices = [f"Submission of {r['unconfirmed']} is uncertain. Run praxic collect {name}"
               for name, r in reports.items() if "unconfirmed" in r]
    for name, keys in problems.items():
        affected = ", ".join(sorted({op for _, op, _ in keys}))
        for worker in reports[name].get("workers", ()):
            if warning := worker.get("exit_warning"):
                notices.append(f"{warning} This affects {affected}")
    if problems:
        commands = ", ".join(f"praxic collect {name}" for name in problems)
        notices.append(f"Earlier work failed or ended early. See {commands}")
    return notices


def _claims(parts, active):
    # Take the whole pool's claim lists before reading the first result.
    # Otherwise one worker finishing a command and starting an addition
    # during the scan can make both look active at once.
    return {folder: os.listdir(folder / "claims") if active else [] for folder in parts}


def _operations(batch, manifest, results, active, pool, claim_names):
    states = {}
    claims = set()
    if active and not results.keys() >= manifest["tasks"].keys():
        finished = {i for i, name in enumerate(manifest["tasks"]) if name in results}
        for claim in claim_names:
            index, _, attempt = claim.partition(".")
            if not index.isdigit() or not attempt.isdigit():
                continue
            if int(index) in finished:
                continue
            worker = engine._heartbeat(pool, batch / "claims" / claim, snapshot=True)
            if worker and not worker.get("left") and (
                worker["host"] != platform.node() or engine._alive_here(worker)
            ):
                claims.add(int(index))
    for index, name in enumerate(manifest["tasks"]):
        if name in results:
            status = results[name]["status"]
            states[name] = "finished" if status in ("ran", "reused") else status
        elif not active:
            states[name] = "unfinished"
        else:
            states[name] = "running" if index in claims else "queued"
    for name, twin in manifest["twins"].items():
        state = states[twin["of"]]
        states[name] = "blocked" if state == "failed" else state
    return states


def _same_request(now, name, batch, manifest, results, makers, new, wanted):
    """Whether this batch does for an operation what is asked for ``now``.

    An input is the same if it has the same bytes, or comes from the same output of the same command.
    ``new`` operations run again, so what is there of them is not the same.
    """
    # A twin may now be requested on its own. Compare its original
    # inputs, including ignored ones, rather than its command's inputs.
    old = manifest["twins"].get(name) or manifest["tasks"][name]
    if (old["recipe"] != now["recipe"] or old["inputs"].keys() != now["inputs"].keys()
            or not set(old["ignored"]) <= set(now["ignored"]) or (now["fresh"] and not old["fresh"])
            or wanted and not set(now["wanted"]) <= set(old["wanted"])):
        return False
    for port, was in old["inputs"].items():
        ref = now["inputs"][port]
        maker, output, fresh = now["makers"].get(port, (None, None, False))
        if was["name"] != ref["name"]:
            return False
        got = results.get(was.get("task"), {})
        if supplies.is_wait(was.get("task")) and not got:
            # It will be pointed at whatever makes this data now, but never at other data. An input of a
            # twin that does not matter has no wait of its own.
            if was["task"] != supplies.wait(now["data"][port]):
                return False
            if fresh and manifest["awaits"].get(was["task"], now).get("fresh") not in ("itself", fresh):
                return False
        elif "blob" in ref:  # also a collected parent, which now appears as stored bytes
            if engine._key(was, results) != ref["blob"]:
                return False
        else:
            place = None if maker in new else makers.place(maker, output)
            at = got if supplies.is_wait(was.get("task")) else {**was, "batch": batch}
            if place is None or any(at.get(k) != place[k] for k in ("batch", "task", "output")):
                return False
    return True


def _node(at):
    return at["pool"], at["batch"], at["task"]


def _occupied(folder):
    """Whether a folder has a file in it."""
    try:
        with os.scandir(folder) as entries:
            return any(entries)
    except FileNotFoundError:
        return False


def _check_publications(pool, batch, manifest):
    results = engine.results(batch, manifest)
    if any(r.get("error", "").startswith("Damaged results/") for r in results.values()):
        raise Error(f"Damaged publication in {batch.name}. Run praxic close {pool.name}, "
                    f"then collect {pool.name} after the workers leave")
    return results


class _Parts(dict):
    """The accepted manifests and departures in one contiguous prefix."""

    def __init__(self, pool):
        super().__init__({pool: engine.load(pool)})
        self.next_slot = 1
        self.departed = set()


def _parts(pool, expected=None):
    """Follow the entries as the workers do. A cached miss can hide one, which only ``expected`` shows."""
    parts = _Parts(pool)
    while record := engine.read_slot(pool, parts.next_slot):
        if "departed" in record:
            parts.departed.add(record["departed"])
        else:
            folder = engine.addition(pool, parts.next_slot)
            parts[folder] = engine._manifest(folder, record)
        parts.next_slot += 1
    if expected is not None and (unseen := expected - {folder.name for folder in parts}):
        raise Error(f"Missing entry of {min(unseen)} in pool {pool.name}")
    return parts


def _state(pool, parts):
    return {"batches": [b.name for b in parts], "idle_seconds": parts[pool].get("idle_seconds", 0),
            "closed": engine.read_slot(pool, parts.next_slot) == {}, "cancelled": (pool / "cancel").exists()}


def _released(report):
    # A damaged publication may still be repaired. Keep the affected
    # commands and their blocked descendants reserved until final collection.
    damaged = {name for name, f in report.get("failed", {}).items()
               if f["error"].startswith("Damaged results/")}
    return {n for n, state in report.get("operations", {}).items()
            if state == "finished" or (state == "failed" and n not in damaged)
            or (state == "blocked" and not damaged)}


def _pool_report(state, pool, parts, bring_in, running, *, release=True):
    claims = _claims(parts, running)
    report = _report(state, pool, pool, parts[pool], bring_in, running, release, claims[pool])
    report.update(_state(pool, parts), pool=pool.name)
    if not running:
        report["closed"] = True
    for folder, manifest in parts.items():
        if folder == pool:
            continue
        part = _report(state, pool, folder, manifest, bring_in, running, release, claims[folder])
        part.update(pool=pool.name, directory=f"additions/{folder.name}")
        report.setdefault("additions", {})[folder.name] = part
        if "warnings" in part:
            report.setdefault("warnings", []).extend(part["warnings"])
        if "worker_logs" in part:
            part.pop("worker_logs")
            report["worker_logs"] = sorted(f"logs/{p.name}" for p in (pool / "logs").iterdir()
                                           if p.name.startswith(("slurm-", "worker-")))
    return report


def _report(state, pool, batch, manifest, bring_in, running, release, claims, used=None):
    used = used or {}  # command -> outputs and digests another batch received, empty for a failure
    previous = state.report(batch.name)
    done = set(manifest["order"]) - state.reserved(batch.name)
    if len(done) == len(manifest["order"]):
        return previous
    # A local run too can be recovered from another host on shared storage.
    results = engine.results(batch, manifest, final=not running, used=used)
    # A worker already used these outputs. A missing or damaged publication cannot
    # be treated as an unfinished command when importing what depended on it.
    for name, expected in used.items():
        outputs = results.get(name, {}).get("outputs", {})
        if name not in done and not expected.items() <= outputs.items():
            raise _UnreadableSupplier(pool, batch.name, f"Restore the result of {name} and retry collection")
    # Twins and their command finish together. Never bind a released
    # operation again, even if a later edit makes the old run fit better.
    pending = [n for n in manifest["order"] if n not in done]
    # The graph, the failures and the released operations change in one step.
    with state.edit():
        if done != set(manifest["order"]) - state.reserved(batch.name):
            raise Error("Busy: another process collected at the same time. Try again")
        report = bring_in(batch, {**manifest, "order": pending}, results)
        report["operations"] = _operations(batch, manifest, results, running, pool, claims)
        if done:
            for name in done:
                report["operations"][name] = previous["operations"][name]
            for key in ("ran", "blocked"):
                names = set(report[key]) | done.intersection(previous[key])
                report[key] = [n for n in manifest["order"] if n in names]
            for key in ("failed", "executions", "work_files", "chosen", "not_followed"):
                for name, value in previous.get(key, {}).items():
                    if name in done:
                        report.setdefault(key, {})[name] = value
            for key in ("reused", "warnings"):
                if previous.get(key):
                    report[key] = list(dict.fromkeys(previous[key] + report.get(key, [])))
        if manifest["awaits"]:
            report["awaits"] = supplies.summary(batch, manifest, report["operations"])
        if report["failed"] or (not running and report["unfinished"]):
            logs = {}
            for file in sorted(p.name for p in (batch / "logs").glob("*")):
                logs.setdefault(file.partition("-")[0], []).append(f"logs/{file}")
            missing = set(report["unfinished"])
            report["logs"] = {name: logs.get(str(i), []) for i, name in enumerate(manifest["tasks"])
                              if name in report["failed"] or name in missing}
            report["worker_logs"] = logs.get("slurm", []) + logs.get("worker", [])
        if not running and report["unfinished"]:
            begun = {claim.partition(".")[0] for claim in os.listdir(batch / "claims")}
            report["interrupted"] = [n for i, n in enumerate(manifest["tasks"]) if n in missing and str(i) in begun]
            if (pool / "cancel").exists():
                report["stopped"] = "Some results are missing. The pool also received a cancellation request"
            else:
                report["stopped"] = "No workers remain. No result was published for the unfinished operations"
            if late := [f"{name} from batch {wait['batch']}" if "batch" in wait else name
                        for name, wait in report.get("awaits", {}).items() if wait["state"] == "waiting"]:
                more = f" and {len(late) - 3} more" if len(late) > 3 else ""
                report["stopped"] += f". They still waited for {', '.join(late[:3])}{more}"
        failures.update(state, pool, batch, manifest, pending, results, report)
        # A later poll must never bind these results again.
        if running and release and (released := _released(report) - done):
            state.save_report(batch.name, report, released)
        return report
