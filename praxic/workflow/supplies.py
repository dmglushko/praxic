"""What a batch gets from operations that another batch computes.

Each question has one answer here, for workers and clients alike:

- ``Log`` says where every wait of a batch looks now, and what it finally got.
- ``Suppliers`` says whether an operation elsewhere has a result, can still get one, or never will.
- ``settle`` is how a worker turns such an answer into a final entry of the log.
"""

import json
import os
import platform
import re
import time
from pathlib import Path

from ..store import Error
from . import engine, pools, slurm

_UNREADABLE = (Error, OSError, ValueError, KeyError, TypeError, AttributeError)
_NEVER = float("-inf")


class Log:
    """One ordered list of write-once files, ``supplies/1``, ``2`` and so on.

    An entry says for some waits either where to look from now on, which only a client
    under the study lock decides, or what they got. The first final word on a wait counts. Whoever adds
    an entry has read all earlier ones, or else its number is taken. So a decision about
    one supplier can never be applied to its successor.
    """

    def __init__(self, folder, manifest):
        self.folder = Path(folder) / "supplies"
        self.ports = {entry["name"]: entry["ports"] for entry in manifest["awaits"]}  # {name: {port: data}}
        self.at = {entry["name"]: {"operation": entry["name"], **{k: entry[k] for k in ("pool", "batch", "task")}}
                   for entry in manifest["awaits"]}
        self.made = {}
        self.turn = 1  # the number of the next entry

    @property
    def open(self):
        return [name for name in self.at if name not in self.made]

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
                self.made.update({name: {"status": "unfinished", "error": error} for name in self.open})
            self.turn += 1
        return self

    def _take(self, entry):
        for name, said in entry.items():
            outputs = said.get("outputs")
            if outputs is not None and not (outputs.keys() == self.ports[name].keys() and all(
                    re.fullmatch("[0-9a-f]{64}", d) for d in outputs.values())):
                raise ValueError("invalid outputs")
            if "status" not in said:
                if outputs is None and "lost" not in said:
                    said["pool"], said["batch"], said["operation"], said["task"]
            elif outputs is None and (said["status"] not in engine.DEAD or not isinstance(said["error"], str)):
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

    def visible(self):
        for place in ("batches", "history"):
            root = self.home / place / self.pool
            folder = root if self.batch == self.pool else root / "additions" / self.batch
            if (folder / "manifest.json").is_file():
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
                if str(self.index[name]) in listed and (result := self._result(name, final)):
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

    def confirm_absent(self, name):
        """Ask the server, because a cached listing can hide the last result."""
        try:
            engine._confirm_absent(self.folder / "results" / str(self.index[name]))
        except (Error, OSError):
            return False
        return True


class Crew:
    """The workers of one pool, as far as its files and Slurm can tell."""

    def __init__(self, pool, *, departed=None, slot=None):
        """A worker that looks at its own pool passes its ``slot`` and the departures that it knows."""
        self.pool, self.slot = pool, slot
        self.departed = set() if departed is None else departed
        self.next_entry = None if departed is not None else 1
        self.over = self.cancelled = self.quiet = False
        self.sizes = None  # of those that can still take work. None for a local run, which refuses what does not fit
        self.manifest = self.queue = None
        self.ids = []
        self.beats = {}
        self.next_look = self.next_query = _NEVER
        self.delay = 0

    def look(self, root, now):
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
        self._resolve(root, now)
        self.next_look = now + min(5, engine.LEASE / 4)

    def hear(self, root, queue, now):
        """Take in an answer from Slurm. Ask again soon at first, then once per lease."""
        self.delay = min(engine.LEASE, max(min(5, engine.LEASE / 4), 2 * self.delay))
        self.queue, self.next_query = queue, now + self.delay
        self._resolve(root, now)

    def _resolve(self, root, now):
        view = pools.Pool(root, self.manifest, self.departed, slurm.announced(root)).resolve(self.queue)
        if view.ids != self.ids:
            self.ids, self.next_query = view.ids, _NEVER
        ended = {i for i, slot in enumerate(view.slots) if slot.lifetime == "ended"}
        self.over = len(ended) == len(view.slots)
        if not view.owner:
            self.sizes = [size for i, size in enumerate(view.sizes) if i not in ended and i not in self.departed]
        # Files cannot tell whether a job waits, runs or is gone unless its worker gives a sign of life.
        self.quiet = bool(self.ids) and (self.cancelled or any(
            not self._heard(view.workers[i], now) for i in range(len(view.slots)) if i not in ended and i != self.slot))

    def _heard(self, workers, now):
        for info in workers:
            if info.get("left"):
                continue
            if info.get("host") == platform.node():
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
        """A worker passes ``ask``, which gets the state of these jobs from Slurm, and the crew of its ``own`` pool."""
        self.home, self.ask, self.own = Path(home), ask, own
        self.sources = {}
        self.crews = {own.pool: own} if own else {}

    def source(self, at):
        if at["batch"] not in self.sources:
            self.sources[at["batch"]] = Source(self.home, at["pool"], at["batch"])
        return self.sources[at["batch"]]

    def look(self, roots):
        """Update the crews of these pools, with at most one question to Slurm. ``roots`` is {pool: its folder}."""
        now = time.monotonic()
        crews = [self.crews.setdefault(pool, Crew(pool)) for pool in roots]
        for crew in crews:
            try:
                crew.look(roots[crew.pool], now)
            except _UNREADABLE:
                continue  # a delayed or moving folder
        quiet = [crew for crew in crews if crew.quiet and not crew.over and now >= crew.next_query]
        if self.ask and quiet:
            queue = self.ask(sorted({job for crew in quiet for job in crew.ids}))
            for crew in quiet:
                try:
                    crew.hear(roots[crew.pool], queue, now)
                except _UNREADABLE:
                    continue

    def judge(self, log):
        """{wait: what it gets or why it gets nothing}, for the open ones where that is certain."""
        answers, batches = {}, {}
        for name in log.open:
            at = log.at[name]
            if "outputs" in at:
                answers[name] = {"status": "supplied", "outputs": at["outputs"]}
            elif "lost" in at:
                answers[name] = {"status": "unfinished", "error": at["lost"]}
            else:
                batches.setdefault(at["batch"], []).append(name)
        waiting = {}
        for names in batches.values():
            source = self.source(log.at[names[0]])
            try:
                if source.visible() and source.refresh(self._tasks(log, names), final=self._final(source)):
                    waiting[source] = names
            except _UNREADABLE:
                continue  # Look again. Status says that it is not visible.
        self.look({source.pool: source.root for source in waiting if not source.archived})
        hopeless = {}
        for source, names in waiting.items():
            try:
                hopeless[source] = self._hopeless(source, self._tasks(log, names))
            except _UNREADABLE:
                continue
        for names in batches.values():
            source = self.source(log.at[names[0]])
            for name in names:
                at = log.at[name]
                if found := source.known.get(at["task"]) or hopeless.get(source, {}).get(at["task"]):
                    answers[name] = _outcome(at, log.ports[name], found)
        return answers

    @staticmethod
    def _tasks(log, names):
        return [log.at[name]["task"] for name in names]

    def _final(self, source):
        """Whether nobody will repair a damaged result. We treat one of our own pool as a failure at once."""
        crew = self.crews.get(source.pool)
        return source.archived or crew is not None and (crew.over or crew is self.own)

    def _hopeless(self, source, tasks):
        """{command that will never finish: why}. The question is about each command, not about the whole pool.

        A pool can go on for something else, which may in turn wait for our own pool.
        """
        why = self._stuck(source, source.refresh(tasks, final=self._final(source)))
        if not why:
            return {}
        # The last result can arrive between our look and the end of its worker.
        source.refresh(tasks, final=self._final(source))
        return {task: {"status": "unfinished", "why": why[task]} for task in tasks
                if task in why and task not in source.known
                and (source.archived or not self.ask or source.confirm_absent(task))}

    def _stuck(self, source, unfinished):
        crew = self.crews.get(source.pool)
        if source.archived or crew and crew.over:
            how = "was cancelled" if (source.root / "cancel").exists() else "ended"
            return dict.fromkeys(unfinished, f"Batch {source.batch} {how}")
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
                    why[name] = f"Pool {source.pool} lost all workers that can run {name}"
        return why


def _outcome(at, ports, found):
    """What another batch says about a command, in the words of the batch that waits."""
    name, batch, status = at["operation"], at["batch"], found["status"]
    where = {k: at[k] for k in ("pool", "batch", "operation", "task", "ports") if k in at}
    if status == "failed":
        return {"status": "failed", "error": f"{name} failed in batch {batch}. {found['error']}", **where}
    if status == "unfinished":
        why = f"{found['why']} before {name} finished" if "why" in found else found["error"]
        return {"status": "unfinished", "error": why, **where}
    if status == "blocked":
        cause = found["blocked_by"]
        return {"status": "blocked", "blocked_by": cause, **where,
                "error": f"{name} did not run in batch {batch}, because {cause} did not finish"}
    theirs = at.get("ports", {})
    outputs = {port: found["outputs"].get(theirs.get(port, port)) for port in ports}
    if lacking := [port for port, key in outputs.items() if key is None]:
        return {"status": "unfinished", "error": f"{name} has no output {lacking[0]!r} in batch {batch}", **where}
    return {"status": "supplied", "outputs": outputs, **where,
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
    for name in log.open:
        at, answer = log.at[name], answers.get(name)
        if answer is None:
            source = suppliers.source(at)
            reasons[name] = f"Waiting for {at['operation']} in batch {at['batch']}"
            if source.root is None:
                reasons[name] += ", whose files are not visible"
            elif (source.root / "cancel").exists():
                reasons[name] += ", which was cancelled"
        elif answer["status"] != "supplied":
            reasons[name] = (f"{answer['error'].rstrip('.')}. If you run {name} again before this batch gives up, "
                             "it uses the new result")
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
                blocks.setdefault(cause, []).append(name)
    report = {}
    for name, at in log.at.items():
        made = log.made.get(name)
        said = {"batch": at.get("batch"), "state": "waiting"}
        if made:
            said = {"batch": made.get("batch"), "state": made["status"], "error": made.get("error"),
                    "blocks": blocks.get(name)}
        report[name] = {k: v for k, v in said.items() if v}
    return report
