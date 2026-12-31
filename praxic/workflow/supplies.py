"""What a batch gets from others that still compute it.

A wait is for one data item. Each question about it has one answer here, for workers and clients alike:

- ``Makers`` says what gives a data item now: a value, a command of some batch, or nothing.
- ``Log`` says where every wait of a batch looks, and what it finally got.
- ``Suppliers`` says whether a command elsewhere has a result, can still get one, or never will.
- ``settle`` is how a worker turns that into a final entry of the log.
"""

import json
import os
import re
import stat
import time
from pathlib import Path

from .. import machine
from ..store import Error
from . import engine, machines, pools, slurm, submission

_UNREADABLE = (Error, OSError, ValueError, KeyError, TypeError, AttributeError)
_NEVER = float("-inf")


def wait(data):
    """The name under which the commands of a batch refer to data from elsewhere. No operation can have it."""
    return f"data {data}"


def data_of(wait):
    return wait.removeprefix("data ")


def is_wait(name):
    return bool(name) and name.startswith("data ")


def check(awaits, tasks):
    """Raise unless a manifest says for each wait of its commands which output of which batch it needs."""
    for name, at in awaits.items():
        places = [at[key] for key in ("pool", "batch", "operation", "task", "output")]
        if not is_wait(name) or not all(isinstance(place, str) for place in places):
            raise ValueError(f"invalid wait {name!r}")
    for task in tasks.values():
        if lost := {parent for parent in engine._parents(task) if is_wait(parent)} - awaits.keys():
            raise ValueError(f"unknown wait {min(lost)!r}")


class Makers:
    """What gives each data item now, as the graph and the reservations say."""

    def __init__(self, held, part):
        """``held`` is {operation: (pool, batch)}. ``part`` gets the manifest of a batch."""
        self.held, self.part = held, part

    def command(self, operation):
        """Twins share the command of another operation."""
        pool, batch = self.held[operation]
        twin = self.part(pool, batch)["twins"].get(operation, {})
        return {"pool": pool, "batch": batch, "operation": operation, "task": twin.get("of", operation)}

    def place(self, operation, port):
        """The output of a command, or None if no batch is making it."""
        if operation in self.held:
            at = self.command(operation)
            if port in self.part(at["pool"], at["batch"])["tasks"][at["task"]]["outputs"]:
                return {**at, "output": port}
        return None

    def better(self, at, now, answer, *, circular, gone):
        """Where a wait that looks ``at`` one place should look, or None if that is right already.

        ``now`` is the (digest, operation, port) that the graph has for its data, if any, and ``answer`` what is
        certain about the present place. ``circular`` says whether a place itself waits for this, and ``gone``
        whether there is no such pool any more. A wait of work that was submitted with a repeat is ``fresh``:
        "itself" if its data was to be made again, "inputs" if only something above it was.
        """
        keep = {"fresh": at["fresh"]} if at.get("fresh") else {}
        if now:
            digest, operation, port = now
            # A value that is there comes first. A repeat may fail, and nobody should
            # wait for it, except work that was asked for together with that repeat.
            if digest and digest in (at.get("digest"), (answer or {}).get("digest")):
                return None
            if digest and not (keep and operation):  # nobody can repeat a value that you set
                return {"operation": operation or at["operation"], "digest": digest}
            place = self.place(operation, port)
            if place and not circular(place):
                return None if at == {**place, **keep} else {**place, **keep}
        if answer is None and gone(at):
            return {**keep, "operation": at["operation"], "error":
                    f"The files of batch {at['batch']} are gone, and it had not finished {at['operation']}"}
        return None


class Log:
    """One ordered list of write-once files, ``supplies/1``, ``2`` and so on.

    An entry says for some waits either where to look from now on, which only a client
    with the claim decides, or what they got. The first final word on a wait counts. Whoever adds
    an entry has read all earlier ones, or else its number is taken. So a decision about
    one supplier can never be applied to its successor.
    """

    def __init__(self, folder, manifest):
        self.folder = Path(folder) / "supplies"
        self.at = dict(manifest["awaits"])  # {wait: an operation with a place, a digest, or why it has neither}
        self.made = {}
        self.turn = 1  # the number of the next entry

    @property
    def open(self):
        return {name: at for name, at in self.at.items() if name not in self.made}

    def read(self):
        while self.open:
            try:
                entry = (self.folder / str(self.turn)).read_bytes()
            except (FileNotFoundError, IsADirectoryError):  # the latter is a probe by ``confirm``
                break
            try:
                self._take(json.loads(entry))
            except (ValueError, KeyError, TypeError, AttributeError):
                error = f"Damaged supplies/{self.turn}"
                self.made.update({name: _nothing(at, "unfinished", error) for name, at in self.open.items()})
            self.turn += 1
        return self

    def _take(self, entry):
        for name, said in entry.items():
            self.at[name], said["operation"]
            if said.get("status", "supplied") == "supplied":
                if "digest" in said:
                    if not re.fullmatch("[0-9a-f]{64}", said["digest"]):
                        raise ValueError("invalid digest")
                elif "status" in said:
                    raise ValueError("no digest")
                elif "error" not in said:
                    said["pool"], said["batch"], said["task"], said["output"]
            elif said["status"] not in engine.DEAD or not isinstance(said["error"], str):
                raise ValueError("invalid outcome")
        for name, said in entry.items():
            if name not in self.made:
                (self.made if "status" in said else self.at)[name] = said

    def publish(self, entry):
        """Add what follows from all that we have read. False if there was something newer."""
        path = self.folder / str(self.turn)
        try:
            done = engine._publish(path, entry)
        except FileNotFoundError:
            if not self.folder.is_dir():
                raise
            done = False  # The number is taken, but our client does not show the file yet.
        if not done:
            try:
                path.rmdir()  # what a probe left behind
            except (FileNotFoundError, NotADirectoryError):
                pass
        self.read()
        return done

    def confirm(self):
        """Once all writers have ended, make sure that a cached listing hides no entry."""
        while self.open:
            turn = self.turn
            try:
                return engine._confirm_absent(self.folder / str(turn))
            except Error:
                if self.read().turn == turn:
                    raise


class Source:
    """The results of another batch, wherever its files are now. Archiving moves the whole pool."""

    def __init__(self, home, pool, batch):
        self.home, self.pool, self.batch = Path(home), pool, batch
        self.root = self.manifest = None
        self.archived = False
        self.known = {}  # {command: its result, or what blocked it}
        self.damaged = {}  # {command: since when we see a result that nobody can read}
        self.published = set()  # commands with a result that our listing may still hide

    def visible(self):
        for place in ("batches", "history"):
            root = self.home / place / self.pool
            folder = root
            if self.batch != self.pool:
                number = int(self.batch.rpartition(".")[2])
                slot = engine.read_slot(root, number)
                if not slot:
                    continue
                folder = engine.addition(root, number, slot.get("attempt"))
            # A client may end a wait on a missing archive. An unreadable one can still return.
            try:
                mode = (folder / "manifest.json").stat().st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISREG(mode):
                if self.manifest is None:
                    self.manifest = engine.load(folder)
                    self.index = {name: i for i, name in enumerate(self.manifest["tasks"])}
                    self.reusable = {r["run"]: r["outputs"] for r in self.manifest["reuse"].values()}
                    self.log = Log(folder, self.manifest)
                self.root, self.folder, self.archived = root, folder, place == "history"
                self.log.folder = folder / "supplies"
                return True
        return False

    def refresh(self, names, *, final=False):
        """Look for news of these commands. Returns those without an outcome, with all they wait for, inputs first."""
        todo = [name for name in names if name not in self.known]
        if not todo:
            return []
        listed, unfinished = set(os.listdir(self.folder / "results")), set()
        self.known.update(self.log.read().made)
        while todo:
            name = todo.pop()
            if name in self.known or name in unfinished:
                continue
            if name in self.index:
                there = name in self.published or str(self.index[name]) in listed
                if there and (result := self._result(name, final)):
                    self.known[name] = result
                    continue
                if name not in self.damaged:
                    todo += engine._parents(self.manifest["tasks"][name])
            unfinished.add(name)
        rest = [name for name in self.log.at if name in unfinished]
        for name in sorted(unfinished & self.index.keys(), key=self.index.get):
            for parent in sorted(engine._parents(self.manifest["tasks"][name])):
                cause = self.known.get(parent, {})
                if cause.get("status") in engine.DEAD and name not in self.damaged:
                    self.known[name] = {"status": "blocked", "blocked_by": cause.get("blocked_by", parent)}
                    break
            else:
                rest.append(name)
        return rest

    def _result(self, name, final):
        try:
            result = engine._result(self.folder / "results" / str(self.index[name]),
                                    self.manifest["tasks"][name], self.reusable)
        except (FileNotFoundError, IsADirectoryError):
            return None
        if engine.damaged(result) and not final:
            # Somebody may still restore the file. Two pools must not wait for that forever.
            since = self.damaged.setdefault(name, time.monotonic())
            if time.monotonic() - since < engine.LEASE:
                return None
        self.damaged.pop(name, None)
        return result

    def absent(self, name):
        """Ask the server whether there is no result, because a cached listing can hide one."""
        try:
            engine._confirm_absent(self.folder / "results" / str(self.index[name]))
            return True
        except Error:
            self.published.add(name)
        except OSError:
            pass
        return False


class Crew:
    """The workers of one pool, as far as its files and machine can tell."""

    def __init__(self, pool, *, departed=None, slot=None):
        """A worker that looks at its own pool passes its ``slot`` and the departures that it knows."""
        self.pool, self.slot = pool, slot
        self.departed = set() if departed is None else departed
        self.next_entry = None if departed is not None else 1
        self.over = self.cancelled = self.quiet = False
        self.sizes = None  # of those that can still take work. None for a local run, which refuses what does not fit
        self.manifest = self.queue = None
        self.requests = {}
        self.disputes = {}
        self.beats = {}
        self.next_look = self.next_query = _NEVER
        self.delay = 0

    def look(self, root, now, cluster):
        """Read the files of the pool, at most every few seconds."""
        cancelled = (root / "cancel").exists()
        if cancelled and not self.cancelled:
            self.next_look = self.next_query = _NEVER
            self.delay = 0
        self.cancelled = cancelled
        if self.over or now < self.next_look:
            return
        self.manifest = self.manifest or engine.load(root)
        while self.next_entry and (record := engine.read_slot(root, self.next_entry)):
            if "departed" in record:
                self.departed.add(record["departed"])
            self.next_entry += 1
        self._resolve(root, now, cluster)
        self.next_look = now + min(5, engine.LEASE / 4)

    def hear(self, root, queue, now, cluster):
        """Take in an answer from the machine. Ask again soon at first, then once per lease."""
        self.delay = min(engine.LEASE, max(min(5, engine.LEASE / 4), 2 * self.delay))
        self.next_query = now + self.delay
        # A partial answer can reveal a conflict but cannot settle one.
        self.disputes = queue.disputes(self.requests, self.disputes)
        self.queue = None if queue.error else queue
        self._resolve(root, now, cluster)

    def _resolve(self, root, now, cluster):
        view = pools.Pool(root, self.manifest, self.departed, submission.announced(root))
        self.machine = view.machine
        if view.cluster and view.cluster != cluster():
            self.machine = self.queue = None
        if view.requests != self.requests:
            self.requests, self.next_query, self.queue = view.requests, _NEVER, None
        # A cached poll must never override a dispute saved by a client.
        view.disputes = {**self.disputes, **view.disputes}
        view.resolve(self.queue)
        ended = {i for i, slot in enumerate(view.slots) if slot.lifetime == "ended" or i in view.left}
        self.over = len(ended) == len(view.slots)
        if not view.owner:
            self.sizes = [size for i, size in enumerate(view.sizes) if i not in ended and i not in self.departed]
        # Files cannot tell whether a job waits, runs or is gone unless its worker gives a sign of life.
        self.quiet = bool(self.machine and any(self.requests.values())) and (self.cancelled or any(
            not self._heard(view.workers[i], now, root) for i in range(len(view.slots)) if i not in ended and i != self.slot))

    def _heard(self, workers, now, root):
        for info in workers:
            if info.get("left"):
                continue
            if machine.here(info, root):
                if engine._running(info) or "runner" in info and engine._running(info["runner"]):
                    return True
            else:
                beat, since = self.beats.get(info.get("id"), (None, now))
                if beat != info.get("beat"):
                    since = now
                self.beats[info.get("id")] = info.get("beat"), since
                if now - since < engine.LEASE:
                    return True
        return False


class Suppliers:
    """Decides whether operations of other batches have come, can still come, or never will."""

    def __init__(self, home, *, ask=None, own=None):
        """A worker passes ``ask``, which gets the state of these jobs from a machine, and the crew of its ``own`` pool."""
        self.home, self.ask, self.own = Path(home), ask, own
        self.sources = {}
        self.crews = {own.pool: own} if own else {}
        self.next_cluster = _NEVER

    def _cluster(self):
        # If scontrol hangs, give the worker a lease to run other commands and send heartbeats.
        # This delay belongs to this observer alone, never to submission, collection or cancellation.
        if time.monotonic() >= self.next_cluster:
            if name := slurm.cluster():
                return name
            self.next_cluster = time.monotonic() + engine.LEASE
        return None

    def source(self, at):
        if at["batch"] not in self.sources:
            self.sources[at["batch"]] = Source(self.home, at["pool"], at["batch"])
        return self.sources[at["batch"]]

    def look(self, roots):
        """Update the crews of these pools, with at most one poll per machine. ``roots`` is {pool: its folder}."""
        now = time.monotonic()
        crews = [self.crews.setdefault(pool, Crew(pool)) for pool in roots]
        for crew in crews:
            try:
                crew.look(roots[crew.pool], now, self._cluster)
            except _UNREADABLE:
                continue  # a delayed or moving folder
        quiet = [crew for crew in crews if crew.quiet and not crew.over and now >= crew.next_query]
        if not self.ask:
            return
        for group, requests in machines.grouped(quiet):
            queue = self.ask(group[0].machine, requests, timeout=machines.POLL_TIMEOUT)
            for crew in group:
                try:
                    crew.hear(roots[crew.pool], queue, now, self._cluster)
                except _UNREADABLE:
                    continue

    def judge(self, log):
        """{wait: what it gets or why it gets nothing}, for the open ones where that is certain."""
        waits, answers = log.open, {}
        found = self.find({name: at for name, at in waits.items() if "batch" in at})
        for name, at in waits.items():
            if "digest" in at:
                answers[name] = {"status": "supplied", **at}
            elif "error" in at:
                answers[name] = _nothing(at, "unfinished", at["error"])
            elif name in found:
                answers[name] = outcome(at, found[name])
        return answers

    def find(self, places):
        """{name: the result of its command, or why there will be none}, where that is certain."""
        batches = {}
        for at in places.values():
            batches.setdefault(at["batch"], set()).add(at["task"])
        sources = {at["batch"]: self.source(at) for at in places.values()}
        waiting, hopeless = {}, {}
        for batch, tasks in batches.items():
            source = sources[batch]
            try:
                if source.visible() and source.refresh(tasks, final=self._final(source)):
                    waiting[batch] = source
            except _UNREADABLE:
                continue  # Look again. Status says that it is not visible.
        self.look({source.pool: source.root for source in waiting.values() if not source.archived})
        for batch, source in waiting.items():
            try:
                hopeless[batch] = self._hopeless(source, batches[batch])
            except _UNREADABLE:
                continue
        found = {name: sources[at["batch"]].known.get(at["task"]) or hopeless.get(at["batch"], {}).get(at["task"])
                 for name, at in places.items()}
        return {name: result for name, result in found.items() if result}

    def _final(self, source):
        """Whether nobody will repair a damaged result. We treat one of our own pool as a failure at once."""
        crew = self.crews.get(source.pool)
        return source.archived or crew is not None and (crew.over or crew is self.own)

    def _hopeless(self, source, tasks):
        """{command that will never finish: why}. The question is about each command, not about the whole pool.

        A pool can go on for something else, which may in turn wait for our own pool.
        """
        # The last result can arrive between our look and the end of its worker.
        lost = self._stuck(source, source.refresh(tasks, final=self._final(source)))
        if self.ask:  # A client only shows this. A worker acts on it.
            absent = {root: source.absent(root) for root in {root for task, (_, root) in lost.items() if task in tasks}}
            lost = {task: (why, root) for task, (why, root) in lost.items() if absent.get(root)}
        return {task: {"status": "unfinished", "why": lost[task][0]} for task in tasks if task in lost}

    def _stuck(self, source, unfinished):
        """{command that nobody will do: (why, the command whose missing result shows it)}"""
        crew = self.crews.get(source.pool)
        if source.archived or crew and crew.over:
            how = "was cancelled" if (source.root / "cancel").exists() else "ended"
            return {name: (f"Batch {source.batch} {how}", name) for name in unfinished if name in source.index}
        why = {}
        if crew is None or crew.sizes is None:
            return why
        for name in unfinished:  # inputs first
            if name not in source.index or name in source.damaged:
                continue
            task = source.manifest["tasks"][name]
            parents = engine._parents(task)
            if cause := next((why[p] for p in sorted(parents) if p in why), None):
                why[name] = cause
            elif parents <= source.known.keys():
                need = engine.per_node(task["resources"])
                if any(not engine.missing(need, size) for size in crew.sizes):
                    continue
                if not engine.match(task, source.manifest["reuse"], source.known):  # any worker can publish a reuse
                    why[name] = f"Pool {source.pool} lost all workers that can run {name}", name
        return why


def _nothing(at, status, error, cause=None):
    """The end of a wait without a value. ``cause`` is what failed first."""
    return {**at, "status": status, "error": error, "blocked_by": cause or at["operation"]}


def outcome(at, found):
    """What another batch says about a command, in the words of the batch that waits."""
    name, batch, status = at["operation"], at["batch"], found["status"]
    if status == "failed":
        return _nothing(at, status, f"{name} failed in batch {batch}. {found['error']}")
    if status == "blocked":
        cause = found["blocked_by"]
        return _nothing(at, status, f"{name} did not run in batch {batch}, because {cause} did not finish", cause)
    if status == "unfinished":
        return _nothing(at, status, f"{found['why']} before {name} finished" if "why" in found else found["error"])
    if status == "reused" and at.get("fresh") == "itself":  # after "inputs", they turned out to be the same
        return _nothing(at, "unfinished", f"Batch {batch} took an earlier result for {name}, "
                                          "but this work was submitted for a new one")
    if at["output"] not in found["outputs"]:
        return _nothing(at, "unfinished", f"{name} has no output {at['output']!r} in batch {batch}")
    return {**at, "status": "supplied", "digest": found["outputs"][at["output"]],
            **({"run": found["run"]} if status == "reused" else {})}


def settle(log, suppliers):
    """For a worker: write down what its batch gets, as soon as that is certain."""
    while log.read().open:
        turn, answers = log.turn, suppliers.judge(log)
        if not answers or log.publish(answers) or log.turn == turn:
            return


def explain(folder, manifest, states, suppliers):
    """{unfinished operation: what it waits for}, including those behind another one that waits."""
    log = Log(folder, manifest).read()
    if not log.open:
        return {}
    answers, reasons = suppliers.judge(log), {}
    for name, at in log.open.items():
        answer = answers.get(name)
        if answer is None:
            source = suppliers.source(at)
            reasons[name] = f"Waiting for {at['operation']} in batch {at['batch']}"
            if source.root is None:
                reasons[name] += ", whose files are not visible"
            elif (crew := suppliers.crews.get(source.pool)) and crew.cancelled:
                reasons[name] += ", which was cancelled"
        elif answer["status"] != "supplied":
            reasons[name] = (f"{answer['error'].rstrip('.')}. If you run {data_of(name)} again before this batch "
                             "gives up, it uses the new result")
    waiting = {}
    if not reasons:
        return waiting
    for name, task in manifest["tasks"].items():  # parents first
        if states.get(name) in ("queued", "unfinished"):
            if parent := next((p for p in sorted(engine._parents(task)) if p in reasons), None):
                waiting[name] = reasons[name] = reasons[parent]
    for name, twin in manifest["twins"].items():
        if twin["of"] in waiting:
            waiting[name] = waiting[twin["of"]]
    return waiting


def summary(folder, manifest, states):
    """{operation from elsewhere: what became of it, and what did not run because of it}"""
    log = Log(folder, manifest).read()
    causes = {name: {name} for name, made in log.made.items() if made["status"] in engine.DEAD}
    if causes:
        for name, task in manifest["tasks"].items():  # parents first
            causes[name] = set().union(*(causes.get(parent, ()) for parent in engine._parents(task)))
    blocks = {}
    for name in manifest["order"] if causes else ():
        if states.get(name) == "blocked":
            for cause in causes.get(manifest["twins"].get(name, {}).get("of", name), ()):
                blocks.setdefault(cause, set()).add(name)
    report = {}
    for name, at in log.at.items():
        now = log.made.get(name) or {"status": "waiting", **at}
        entry = report.setdefault(now["operation"], {})
        if now["status"] in engine.DEAD or entry.get("state") in (None, "supplied"):  # one entry for all its outputs
            entry.update(state=now["status"], **{k: now[k] for k in ("batch", "error") if k in now})
        if name in blocks:
            entry["blocks"] = [n for n in manifest["order"] if n in blocks[name] or n in entry.get("blocks", ())]
    return report
