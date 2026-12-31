"""The life of a batch, from reserving its operations to its final report.

This module knows nothing about the graph. ``Study`` decides what to run and
passes a function that imports the results of one batch and reports on it.
"""

import errno
import json
import os
import platform
import secrets
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import NamedTuple

from .. import history, machine
from ..graph.records import NeedsClaim, claimed, takeover
from ..store import Error, Unclear, block, hash_file
from . import engine, failures, machines, slurm, submission, supplies
from .pools import Observations, Pool, poll, submitting
from .state import State

LOCK_TIMEOUT = 2
FINISH_TIMEOUT = 60  # for a run that has results to import and nothing else to do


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
class Outdated(Exception):
    """The plan of a new pool may no longer hold, so look again and make another one."""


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
        records.before_upgrade = self._check_old
        self.history = self.home / "history"
        # A caller that prints reports sets this, and calls ``acknowledge``
        # once they are out. Otherwise returning a report is delivery enough.
        self.defer = False
        self.locked = False
        self.passed_on = False  # whether open waits know of the last change, while locked
        self._delivered = []
        self._moved = []  # pools in the archive, which the records learn with the end of our claim
        self._asked = Observations()
        self._issues = {}  # {pool that cannot be read or judged from here: why}, while locked
        self._elsewhere = set()  # those of them that are local runs on another machine
        self._known = {}
        self._new = None  # the folder of the pool that we are starting
        self.local_started = False

    def path(self, name):
        return self.home / "batches" / name

    def active(self):
        """All pools that are not archived. Those of an older format only show up until the first change."""
        return sorted(map(self.path, [*self.state.owners(), *self._old()]))

    def _old(self):
        """Pools of a study in an older format, which only the version that submitted them can collect."""
        if self.state.ready:
            return []
        try:
            listed = json.loads((self.home / "active-pools.json").read_bytes())
        except (FileNotFoundError, ValueError):
            listed = []
        return sorted({*listed, *(p.parent.name for p in self.path("").glob("*/manifest.json"))})

    def check_format(self):
        """The first change to a study in one file makes it current."""
        self.state.records.refresh()
        if not self.state.records.in_changes:
            self._check_old()

    def _check_old(self):
        # Numbered studies carry archived notices through the upgrade.
        unread = [] if self.state.records.in_changes else self.unreported()
        if old := [*self._old(), *self.state.owners(), *unread]:
            raise Error(f"An older version of Praxic still has work here: {', '.join(old)}. "
                        "Collect it with the version that submitted it before changing the study")

    def check_host(self, name, owner):
        """A local run can only be judged and controlled where its processes are visible."""
        if owner and not machine.here(owner, self.home):
            where = owner["host"]
            same = (", which has the same name as this machine but is another one, a container, or this one before "
                    "its last restart") if where == platform.node() else ""
            raise Error(f"Cannot check local pool {name} from here. Manage it on {where}{same}. "
                        f"Use praxic status to inspect it. Only after verifying the run has "
                        f"stopped on {where}, use praxic collect {name} --confirm-ended")

    def _claim(self, key, *, wait):
        """Become the one process on any machine that changes pools and stored copies.

        The lock of this machine only decides between processes here. The claim is a
        change of the study, so two machines cannot both make it.
        """
        claim = {**engine._identity(self.home), "id": key,
                 "since": time.strftime("%Y-%m-%d %H:%M:%S")}
        deadline = time.monotonic() + (FINISH_TIMEOUT if wait else LOCK_TIMEOUT)
        while other := self.state.take(claim):
            if time.monotonic() >= deadline:
                raise Error(f"Busy: {claimed(other)} is updating batches in this study since {other['since']} "
                            f"by its clock. Nothing was changed. {takeover(other)}")
            while time.monotonic() < deadline and self.state.claim() == other:
                time.sleep(0.05)
                self.state.records.refresh(now=True)
        self.state.records.fence = key

    @block
    def lock(self, *, wait=False, only=None, confirmed=False):
        """Change pools or stored copies, as the only one on any machine."""
        records = self.state.records
        with records.files.lock("batches", timeout=LOCK_TIMEOUT, wait=wait):
            self.check_format()
            records.require_current()
            key = secrets.token_hex(4)
            try:
                self._claim(key, wait=wait)
                try:
                    self._prepare(only, confirmed)
                    self.locked = True
                    yield
                    history.dispose(records, self.home)
                finally:
                    self._unclaim(key)
            except BaseException as exc:
                if not isinstance(exc, Exception):
                    self._unclaim(key)  # An interrupt can come right before we did that.
                raise

    @block
    def looking(self):
        """Do the same without a claim, as long as there is nothing to change. Otherwise raises ``NeedsClaim``.

        Most polls of a running pool are like that. They then disturb nobody and leave nothing behind.
        """
        records = self.state.records
        self.check_format()
        records.refresh(now=True)
        self._asked.clear()
        try:
            records.only_look = True
            self._prepare(None, False)
            self.locked = True
            yield
            self._asked.clear()  # A successful look has no second half under the claim.
        finally:
            records.only_look = self.locked = False
            # Even a client that cannot get the claim must warn later callers.
            self._asked.save(self.state)

    def _unclaim(self, key):
        """Whatever was done is done, so this never raises. The next one with a claim can clear it up.

        If someone took the claim from us meanwhile, that was after our last change.
        """
        self._asked.clear()
        self.locked, self.state.records.fence = False, None
        moved, self._moved = self._moved, []
        with suppress(Error, OSError):
            self.state.give_back(key, moved)

    def _prepare(self, only, confirmed):
        """Finish what an interrupted client left, and find out which pools we cannot use."""
        self._known = {}
        self.passed_on = False
        self._issues.clear()
        self._elsewhere.clear()
        self._restore_copies()
        for name, owner in self.state.owners().items():
            # A collector can die between moving the folder and saying so.
            if (self.history / name).is_dir() and not self.path(name).exists():
                self.state.archive(name)
            elif not (confirmed and name == only):
                try:
                    self.check_host(name, owner)
                except Error as exc:
                    self._issues[self.path(name)] = str(exc)
                    self._elsewhere.add(self.path(name))
        for name, record in self.state.active().items():
            try:
                record = self._reconcile(self.path(name), record)
            except (submission.NewReceipt, OSError) as exc:
                self._issues[self.path(name)] = f"Cannot check the job receipt for {name}. {exc}"
                continue
            if not (confirmed and name == only) and (problem := foreign(name, record)):
                self._issues[self.path(name)] = problem
                self._elsewhere.add(self.path(name))
                continue
            for batch, info in record.batches.items():
                if not info.admitted and only in (None, name):
                    self._recover_add(self.path(name), batch, info)

    def _reconcile(self, batch, record, *, finished=False):
        """Keep the last receipt and release the submitter together, even after an interrupt."""
        if record.owner:
            return record
        told = submission.announced(batch)

        def changes(current):
            fields = submission.receipt(batch, current, told)
            if current.submitter and (finished or (batch / "ended").exists() or (
                    machine.here(current.submitter, batch) and not submitting(current, batch))):
                fields["submitter"] = None
            return fields

        def work():
            current = self.state.active().get(batch.name)
            if current and (fields := changes(current)):
                self.state.update(batch.name, **fields)
                return current._replace(**fields)
            return current or record

        if not changes(record):
            return record
        return self.state.records.repeat(work, self.state.edit)

    @staticmethod
    def leftovers(folder):
        """Files that nobody has written to for a day, by the clock of the filesystem and not by ours."""
        if not (found := list(folder.glob(".new-*"))):
            return set()
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".now-") as probe:
            now = os.fstat(probe.fileno()).st_mtime
        old = set()
        for path in found:
            with suppress(FileNotFoundError):
                if now - path.stat().st_mtime > 86400:
                    old.add(path)
        return old

    def _restore_copies(self):
        """Bring back copies that a lost process had moved aside, see ``remove_copies``."""
        for folder in self._aside.glob("*"):
            self.still_ours()
            self._bring_back(folder)
        # A late machine may have renamed an open copy after its folder was removed.
        self._restore_open()

    def _restore_open(self, claim=None):
        for directory in ("blobs", "logs"):
            for path in (self.home / directory).glob(f".aside-{claim or '*'}-*"):
                if claim is None:
                    self.still_ours()
                self._restore(path, path.name.split("-", 2)[2], directory)

    @property
    def _aside(self):
        return self.home / "aside"

    def _restore(self, path, name, directory="blobs"):
        """Publish the copy before removing its private name. Either step can be repeated."""
        target = self.home / directory / name
        target.parent.mkdir(exist_ok=True)
        with suppress(FileNotFoundError):
            try:
                os.link(path, target)
            except FileExistsError:
                pass  # The same bytes have already come back.
            except PermissionError:
                # Linux can forbid linking another user's read-only file. Keep the
                # private name until the complete copy has its public name again.
                if path.parent == target.parent:
                    os.replace(path, target)
                    return
                fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".new-")
                try:
                    with os.fdopen(fd, "wb") as out, path.open("rb") as source:
                        shutil.copyfileobj(source, out)
                        os.fchmod(out.fileno(), 0o444)
                    if not name.startswith(".new-") and hash_file(temp) != name:
                        raise Error(f"The private copy has the wrong contents. Restore it from a backup or "
                                    f"remove {path} and run again")
                    os.replace(temp, target)
                finally:
                    Path(temp).unlink(missing_ok=True)
            path.unlink()

    def _bring_back(self, folder):
        """Whoever was lost may still move one more copy in here, so only an empty folder is removed."""
        def copies():
            return [path for path in folder.glob("*") if not path.name.startswith(".nfs")]  # deleted, but still open

        while True:
            for path in copies():
                if path.name.startswith("log-"):
                    self._restore(path, path.name[4:], "logs")
                else:
                    self._restore(path, path.name)
            try:
                folder.rmdir()
            except OSError:
                if copies():
                    continue
            return

    def remove_copies(self, paths, *, on_removed=None):
        """Delete stored copies that nobody needs in the state after ``state.deleting``. Returns their size.

        If a person wrongly said that we are gone, someone may need them again, and we may
        not see that yet. So they are only moved, until another change proves that the claim is ours.
        """
        folder, moved, freed = self._aside / self.state.records.fence, [], 0
        folder.mkdir(parents=True)
        try:
            for path in paths:
                self.still_ours()
                with suppress(FileNotFoundError):
                    size = path.stat().st_size
                    target = folder / (f"log-{path.name}" if path.parent.name == "logs" else path.name)
                    try:
                        os.replace(path, target)
                    except OSError as exc:
                        if exc.errno != errno.EBUSY:
                            raise
                        # BeeGFS can only rename an open file within its folder. A link followed by
                        # unlink here would let a late unlink delete a copy that just came back.
                        target = path.with_name(f".aside-{folder.name}-{path.name}")
                        self.still_ours()
                        os.replace(path, target)
                    moved.append(target)
                    freed += size
            if moved:
                def finish():
                    self.state.deleting(False)
                    if on_removed:
                        on_removed()
                self.state.records.repeat(finish, self.state.edit)
            else:
                self.still_ours()  # Someone may have taken over, and removed the folder.
        except BaseException:
            self._bring_back(folder)
            self._restore_open(folder.name)
            raise
        for path in moved:
            path.unlink(missing_ok=True)
        with suppress(OSError):
            folder.rmdir()
        return freed

    def busy_elsewhere(self):
        """A process on another machine that changes pools now, or was lost while it did."""
        claim = self.state.claim()
        if not claim or machine.here(claim, self.home):
            return None
        return (f"{claimed(claim).capitalize()} is updating batches since {claim['since']} by its clock. "
                f"Until it finishes, only the graph can change. {takeover(claim)}")

    def take_over(self, key):
        """A person says that the process with this claim is gone. Praxic itself cannot know."""
        state = self.state
        claim = state.claim()
        if not claim or claim["id"] != key:
            raise Error(f"No process holds the claim {key!r}" + (
                f". Now {claimed(claim)} has {claim['id']}" if claim else ", so nothing is waiting for it"))
        if machine.here(claim, self.home) and machine.running(claim) is not False:
            raise Error(f"Cannot take over, because {claimed(claim)} is still running. Stop it or try again later")
        if not state.give_back(key):
            raise Error("That process has just finished. Try again")
        with suppress(Error), self.lock():
            pass  # This brings back copies that it was deleting. If we have to wait, someone else is doing so.
        return {"taken_over": key, "from": claim["host"], "pid": claim["pid"]}

    def wait_for_others(self):
        """Start nothing whose results could not be collected, because someone holds the claim and may be lost."""
        # A concurrent cancellation writes its marker, then may need a full poll to learn which jobs to stop.
        deadline = time.monotonic() + machines.POLL_TIMEOUT
        while (claim := self.state.claim()) and claim["id"] != self.state.records.fence:
            if self.state.over(claim) or time.monotonic() > deadline:
                raise NeedsClaim  # Then the usual rules and messages apply.
            time.sleep(0.02)
            self.state.records.refresh(now=True)

    def still_ours(self):
        """Check right before changing files. The records check it with every change."""
        self.state.records.check_fence()

    def _recover_add(self, pool, name, batch):
        """A client died while it gave this batch to the workers. Its complete manifest is there."""
        try:
            self.admit(pool, engine.addition(pool, batch.number, batch.attempt), batch.number, recovering=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._issues[pool] = f"Pool {pool.name} needs attention: {exc}"

    def new_pool(self):
        """Where to write a new pool. What earlier attempts of the same call left there is not needed."""
        self._give_up()
        batch = engine.new_pool(self.home)
        if batch.name in self.state.owners() or batch.exists() or (self.history / batch.name).exists():
            raise Error(f"Pool name {batch.name} is already in use. Try again")
        return batch

    def created(self, batch):
        """Only a successful mkdir makes this folder ours to clean up."""
        self._new = batch, batch.stat()

    @block
    def starting(self):
        """If the block fails or is interrupted, its new pool holds up nobody, not even in this process."""
        self._new = None
        self.local_started = False
        try:
            yield
        except BaseException as exc:
            self._give_up(exc)
            raise
        self._new = None

    def abandon_attempt(self):
        """A plan lost the race before registration. A retry may find nothing to submit."""
        self._give_up()

    def _give_up(self, exc=None):
        """Delete a new pool that is certainly not listed. If it is or may be, say that its launcher ended."""
        new, self._new = self._new, None
        if not new:
            return
        batch, created = new
        with suppress(Error, OSError):
            if not os.path.samestat(created, batch.stat()):
                return
            with suppress(OSError):
                (batch / "ended").touch()
            self.state.records.refresh(now=True)
            record = self.state.active().get(batch.name)
            if record and not self.local_started and not record.request and not record.jobs and not isinstance(exc, Unclear):
                # Before the first request or local worker, no result can be lost.
                # Take a claim and check again in case someone already collected it.
                with self.lock(wait=True):
                    current = self.state.active().get(batch.name)
                    if current and not current.request and not current.jobs and len(current.batches) == 1:
                        self.state.drop_pool(batch.name)
                        self._discard(batch)
            elif record and record.submitter:
                self._reconcile(batch, record, finished=True)
            elif not record and not isinstance(exc, Unclear):
                shutil.rmtree(batch, ignore_errors=True)

    def register(self, batch, operations, check, **pool):
        """List a new pool before its first worker or sbatch can start.

        This needs no claim. The change that reserves the operations decides who gets them, and
        nobody deletes copies while a pool is listed. ``check`` raises if that happened before.
        """
        def work():
            if batch.name in self.state.owners():
                # Someone listed this very folder. Do not mistake its operations for a different supplier.
                self.state.drop_pool(batch.name)
            check()
            if self.state.holders(set(operations)):
                self.refuse_overlap(set(operations))
            self.state.add_pool(batch.name, **pool)
            self.state.add_batch(batch.name, batch.name, 0, operations, admitted=True)

        self.state.records.repeat(work, partial(self.state.edit, unclaimed=True))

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
                remote = view.owner and not machine.here(view.owner, self.home)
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
        if submitting(record, pool):
            raise Error(f"Still submitting {name}. Retry add after submission")
        if "additions" not in parts[pool]:
            raise Error(f"An earlier version of Praxic started {name}, and its workers would not see additions of "
                        "this one. Use praxic submit for new work")
        view = Pool(pool, parts[pool], parts.departed, record)
        poll([view], self.state, asked=self._asked)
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
                    folder = engine.addition(root, batch.number, batch.attempt) if batch.number else root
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
                    if changes:
                        self.still_ours()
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
            if pool not in records:
                raise Outdated
            record, root = records[pool], self.path(pool)
            if record.machine != machine or not record.jobs or foreign(pool, record):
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
        self.still_ours()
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

    def add(self, pool, folder, number, operations, attempt, check):
        """Reserve the operations of a complete batch, then offer it to the workers. ``check`` as in ``register``."""
        try:
            self.state.add_batch(pool.name, folder.name, number, operations, admitted=False, attempt=attempt, check=check)
        except Outdated:
            shutil.rmtree(folder.parent, ignore_errors=True)  # This attempt has a folder of its own.
            raise
        self.admit(pool, folder, number)

    def admit(self, pool, folder, number, *, recovering=False):
        self.still_ours()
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
                self.still_ours()
                raise Error(f"Cannot confirm addition to {pool.name}: {exc}. "
                            f"Run praxic collect {pool.name} before retrying") from None
            self._withdraw(folder)
            if recovering:
                return
            raise Error(f"Pool {pool.name} closed during add. Use praxic submit for new work") from None
        self.state.admitted(folder.name)

    def _withdraw(self, folder):
        """The workers never got this batch."""
        self.still_ours()
        self.state.drop_batch(folder.name)
        self._discard(folder)
        self.still_ours()
        with suppress(OSError):
            folder.parent.rmdir()

    def submit(self, batch, slots, done, bring_in, adapter, ref):
        """Start the workers of a pool that names us as its submitter. If this process dies, any client here can go on."""
        known = []
        try:
            return submission.submit(adapter, ref, batch, slots, known, self.state)
        except (Error, OSError) as exc:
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
            self.deliver(batch.name, problems_of(batch.name, report))
            self.hand_over()
            raise machines.Rejected(f"{exc}. See praxic collect {batch.name}", later=exc.later) from None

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
        self.check_host(name, record.owner)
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
            self.still_ours()
            engine.cancel(batch)  # Tell workers before relying on any adapter call.
        except OSError as exc:
            marker_error = f"Could not ask workers to stop through the study folder ({exc})"
        marker = marker_error or "Cancellation marked for the workers in the study folder"
        if problem := foreign(name, record):
            raise Error(f"{marker}. {problem}")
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
            # Even a failed poll may have outlasted the last submission reply.
            if problem := foreign(name, self._reconcile(batch, record)):
                raise Error(f"Cancellation marked. {problem}")
            try:
                self.still_ours()
                self.state.check_disputes(name, view.disputes)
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
        submitting_there = f"{view.elsewhere} may still be submitting a job" if view.elsewhere else None
        notices = dependents, damage, marker_error, ended, unsent, submitting_there, view.unknown, *view.doubts, self._unread_warning({name})
        if warnings := [w for w in notices if w]:
            report["warnings"] = warnings
        return report

    # Collect ----------------------------------------------------------------

    def collect(self, bring_in, name=None, *, confirm_ended=False, set_aside=False):
        """Report on active batches, or on a named one even after it ended."""
        if name is None:
            batches = self._readable()
            reports = {**self._unread(), **self._collect(bring_in, batches, independent=True)}
            if self._issues:  # Only now, so that one damaged pool cannot hold up the others.
                raise self._interrupted(reports, Error(". ".join(self._issues.values())))
        else:
            parent, _, suffix = name.rpartition(".")
            if parent and suffix.isdigit():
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
            self.deliver(report.get("pool", key), problems_of(key, report))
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

    def interruptions(self, operations):
        """Unread interruptions of work requested again by a restarted follower."""
        for pool in self.state.unread():
            keys = {key for key in self.state.problems(pool) if key[1] in operations and key[2] == "unfinished"}
            if pending := self._pending(pool, keys):
                yield pool, pending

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
        pending = [name for name in self.unreported()
                   if name not in selected and self._pending(name, self.state.problems(name))]
        if pending:
            return f"Unread failures in other batches: {', '.join(pending)}. Run praxic collect"
        return None

    def _pending(self, name, keys):
        """A follower may already have these failures for delivery at the end of the command."""
        pending = keys - (self.state.delivered(name) or set())
        for pool, keys in self._delivered:
            if pool == name:
                pending -= keys
        return pending

    def finish_local(self, batch, bring_in):
        """Import what a local worker did. Keep its logs with the report."""
        (batch / "ended").touch()
        return self._collect(bring_in, {batch: self._read(batch)})[batch.name]

    def _discard(self, batch):
        """A crash during recursive removal must not leave a partial active batch."""
        retired = self.home / "discard" / secrets.token_hex(12)
        retired.parent.mkdir(exist_ok=True)
        self.still_ours()
        batch.rename(retired)
        # The claim also covers earlier, interrupted removals.
        for folder in retired.parent.iterdir():
            self.still_ours()
            shutil.rmtree(folder)

    def check_name(self, name):
        """Whether someone can confirm that this pool ended. Changes nothing."""
        if name is None:
            raise Error("Name the batch whose submission you checked")
        parent, _, suffix = name.rpartition(".")
        if parent and suffix.isdigit():
            raise Error(f"Name the whole pool, {parent}")
        self._archived(name)

    def _archived(self, name):
        """Whether only a report is left of this pool. Raises if there is no such pool."""
        if not name or Path(name).name != name or name == "..":
            raise Error(f"Invalid batch name {name!r}")
        pool = self.path(name)
        if name in self.state.owners() or (pool / "manifest.json").is_file():
            return False
        if not pool.exists() and ((self.history / name).is_dir() or name in self.state.unread()):
            return True
        raise Error(f"There is no batch {name!r}")

    def _collect_one(self, bring_in, name, confirm_ended, set_aside=False):
        if self._archived(name):
            return {name: self._saved(name)}
        pool = self.path(name)
        if name not in self.state.owners():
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
        def work():
            self.state.drop_pool(pool.name)  # It may have been archived before.
            self.state.add_pool(pool.name, owner=owner, jobs=None if owner else told.jobs,
                                request=told.request, outcomes=told.outcomes, cluster=told.cluster,
                                machine=parts[pool].get("machine"))
            for folder, manifest in parts.items():
                number = 0 if folder == pool else int(folder.name.rpartition(".")[2])
                saved = batches.get(folder.name, {})
                self.state.add_batch(pool.name, folder.name, number, manifest["order"], admitted=True,
                                     attempt=manifest.get("attempt"), reserve=saved.get("reserved"))
                if "report" in saved:
                    self.state.save_report(folder.name, saved["report"], ())

        self.state.records.repeat(work, self.state.edit)
        if not confirmed:
            self.check_host(pool.name, owner)

    def _release_missing(self, pool):
        """Only explicit confirmation of this exact pool can release a missing directory."""
        error = self._refuse_live(pool)
        # A cached negative lookup cannot distinguish a moved pool from a
        # temporarily invisible one. Exclusive creation reaches the server.
        self.still_ours()
        try:
            pool.mkdir(parents=True)
            self.still_ours()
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
        self.still_ours()
        if record.jobs is not None:
            self._preserve(pool, "jobs.json")
            # After release only jobs.json can tell a returning pool about disputed numbers.
            submission.announce(pool, record.jobs, record.request, record.outcomes, record.cluster, before=self.still_ours)
        # If the folder comes back, never import again what a newer result may have replaced.
        self.still_ours()
        self._preserve(pool, "imported.json")
        self.still_ours()
        engine.save(pool / "imported.json", {
            name: {"reserved": sorted(batch.reserved), "report": self.state.report(name)}
            for name, batch in record.batches.items() if len(batch.reserved) < len(batch.operations)})
        kept = self.home / "set-aside" / pool.name
        kept.parent.mkdir(exist_ok=True)
        if kept.exists():
            kept = kept.with_name(f"{pool.name}-{secrets.token_hex(3)}")
        self.still_ours()
        pool.rename(kept)
        return self._released(pool, f"Pool set aside. Its files are in {kept.relative_to(self.home.parent)}. If they "
                                    f"can be read again, move the folder back to .praxic/batches/{pool.name} "
                                    f"and run praxic collect {pool.name} before running its work", error)

    def _refuse_live(self, pool):
        """Confirmation never overrides a job or worker we can see. Return any queue error."""
        record = self.state.active()[pool.name]
        if submitting(record, pool):
            raise Error(f"Another process is still submitting {pool.name}. Retry afterwards")
        selected = machines.requests(pool, record.jobs or (), (record.request or {}).get("name"))
        problem = foreign(pool.name, record)
        # Known foreign numbers can belong to unrelated jobs here. A matching name is still a veto.
        if problem and slurm.cluster():
            selected = {}
        queue = machines.poll(record.machine, selected, check=pool) if record.machine else machines.Queue()
        if not problem:
            self.state.remember_disputes(pool, record, selected, queue)
        queue.refuse_live(pool, selected)
        if record.owner and engine._alive_here(record.owner, pool):
            raise Error(f"Pool {pool.name} still has active work. The run with PID {record.owner['pid']} on "
                        f"{record.owner['host']} is still active. Stop it or retry later")
        if sign := engine.seen_alive(pool):
            raise Error(f"Pool {pool.name} still has active work. {sign}. Stop it or retry later")
        return problem or queue.error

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
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if moved := self._moved_away(pool):
                raise moved from None
            self._issues[pool] = (f"Pool {pool.name} needs attention: {exc}. {_restore(pool)}"
                                  if pool.exists() else _missing_pool(pool))
        raise Error(self._issues[pool])

    def _moved_away(self, pool):
        """An error if a process that was taken over right before archived this pool. The next call records that."""
        if not pool.exists() and (self.history / pool.name).is_dir():
            return Error(f"Pool {pool.name} has just moved to the archive. Try again")
        return None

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
            if automatic and submitting(records[batch.name], batch):
                raise Error(f"Busy: another process is submitting batch {batch.name}. Try again")
        reports, suppliers = {}, supplies.Suppliers(self.home)
        try:
            views = {b: Pool(b, parts[b], parts.departed, records[b.name], confirmed=confirm_ended)
                     for b, parts in batches.items()}
            poll(views.values(), self.state, collecting=True, independent=independent, asked=self._asked)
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
                report = self._import(batch, parts, view, bring_in)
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
                done = set(theirs["order"]) - self.state.reserved(batch)
                _report(self.state, self.path(pool), source, theirs, together, True, False, done, [], {}, used=used)
            return bring_in(folder, manifest, results)

        return together

    def _import(self, batch, parts, view, bring_in):
        """The graph, the failures, the released operations and what will be in the report change in one step."""
        found = _look(self.state, batch, parts, view.running)

        def work():
            report = _pool_report(self.state, batch, parts, self._with_supplies(bring_in), view.running, found,
                                  release=not view.submitting and not view.unknown)
            history.trim(self.state.records)
            report.update(jobs=view.jobs, job_ids=view.ids, running=view.running)
            if view.doubts:
                for part in _reports(report):
                    part.setdefault("warnings", []).extend(view.doubts)
            if view.conflicts:
                for part in _reports(report):
                    part["worker_conflicts"] = list(view.conflicts.values())
            if not view.running:  # The folder moves next. If that is all we get to do, the problems are known.
                self.state.update(batch.name, problems=sorted(problems_of(batch.name, report)))
            return report

        return self.state.records.repeat(work, self.state.edit)

    def _interrupted(self, reports, exc, batch=None):
        """Name every known problem along with the error that stopped collection."""
        message = f"Cannot collect batch {batch.name}: {self._moved_away(batch) or exc}" if batch else str(exc)
        known = {**self._unread(), **reports}
        pending = {name: keys for name, report in known.items() if (keys := self._outstanding(name, report))}
        return Error(". ".join([message, *_notices(known, pending)]))

    # Reports ----------------------------------------------------------------

    def finish_moves(self):
        """Free the operations of collected pools when a follower needs them before releasing its claim."""
        while self._moved:
            self.state.archive(self._moved[-1])
            self._moved.pop()

    def _archive(self, batch, report):
        """Publish the report together with the original logs and worker results."""
        self.still_ours()
        destination = self.history / batch.name
        destination.parent.mkdir(exist_ok=True)
        report["archive"] = str(destination.relative_to(self.home.parent))
        engine.save(batch / "report.json", report)
        self.still_ours()
        batch.rename(destination)
        self._moved.append(batch.name)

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
        unread = self.state.unread()
        if not self.state.records.in_changes:
            unread.extend(p.name for p in (self.home / "unreported").glob("*")
                          if (self.history / p.name / "report.json").is_file() and p.name not in unread)
        return unread

    def _outstanding(self, name, report):
        seen = self.state.delivered(name)
        return set() if seen is None else self._pending(name, problems_of(name, report))

    def deliver_report(self, name, report):
        self.deliver(name, problems_of(name, report))

    def deliver(self, name, keys):
        """Acknowledge only the outcomes this caller actually received. They count from ``acknowledge`` on."""
        if keys:
            self._delivered.append((name, keys))

    def acknowledge(self):
        """After the reports are out. Only what was in them counts, whatever was collected since."""
        def work():
            for name, keys in self._delivered:
                self.state.deliver(name, keys)

        try:
            if self._delivered:
                self.state.records.repeat(work, self.state.edit)
        finally:
            self._delivered.clear()

    @block
    def delivering(self):
        """What the block delivers counts once the claim is given back. An ``Error`` tells its caller too."""
        self.forget_delivery()
        try:
            yield
        except Error:
            self.hand_over()
            raise
        self.hand_over()

    def forget_delivery(self):
        """Nothing that an earlier call left counts as delivered."""
        self._delivered.clear()

    def hand_over(self):
        """Python callers have a report as soon as it is returned. If this fails, they see its failures again."""
        if not self.defer:
            with suppress(Error, OSError):
                self.acknowledge()


def foreign(name, record):
    """Why the scheduler here says nothing for certain about these jobs, or None."""
    if not record.cluster or (here := slurm.cluster()) == record.cluster:
        return None
    return (f"The jobs of pool {name} are on the Slurm cluster {record.cluster}, and this machine "
            f"{f'uses {here}' if here else 'cannot tell which one it uses, as scontrol show config does not say. Try again'}. "
            f"Both can use the same job numbers. Manage the pool on {record.cluster}. Only after verifying there that its "
            f"jobs ended, use praxic collect {name} --confirm-ended")


def problems_of(name, report):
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
                not machine.here(worker, pool) or engine._alive_here(worker, pool)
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
            folder = engine.addition(pool, parts.next_slot, record.get("attempt"))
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


def _look(state, pool, parts, running):
    """{folder: (operations that were released before, claims, results)}, read before the change that needs them."""
    claims, found = _claims(parts, running), {}
    for folder, manifest in parts.items():
        done = set(manifest["order"]) - state.reserved(folder.name)
        # A local run too can be recovered from another host on shared storage.
        found[folder] = done, claims[folder], (
            None if len(done) == len(manifest["order"]) else engine.results(folder, manifest, final=not running))
    return found


def _pool_report(state, pool, parts, bring_in, running, found, *, release=True):
    report = _report(state, pool, pool, parts[pool], bring_in, running, release, *found[pool])
    report.update(_state(pool, parts), pool=pool.name)
    if not running:
        report["closed"] = True
    for folder, manifest in parts.items():
        if folder == pool:
            continue
        part = _report(state, pool, folder, manifest, bring_in, running, release, *found[folder])
        part.update(pool=pool.name, directory=str(folder.relative_to(pool)))
        report.setdefault("additions", {})[folder.name] = part
        if "warnings" in part:
            report.setdefault("warnings", []).extend(part["warnings"])
        if "worker_logs" in part:
            part.pop("worker_logs")
            report["worker_logs"] = sorted(f"logs/{p.name}" for p in (pool / "logs").iterdir()
                                           if p.name.startswith(("slurm-", "worker-")))
    return report


def _report(state, pool, batch, manifest, bring_in, running, release, done, claims, results, used=None):
    supplies_used = used is not None
    used = used or {}  # command -> outputs and digests another batch received, empty for a failure
    previous = state.report(batch.name)
    if done != set(manifest["order"]) - state.reserved(batch.name):
        raise Error("Busy: another process collected at the same time. Try again")
    if results is None:
        if not running:
            history.collect(state.records, batch, manifest, {}, (), final=True)
        return previous
    # A local run too can be recovered from another host on shared storage.
    if supplies_used:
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
        history.collect(state.records, batch, manifest, results, pending, final=not running)
        # A later poll must never bind these results again.
        if running and release and (released := _released(report) - done):
            state.save_report(batch.name, report, released)
        return report
