"""Results that a batch needs from operations which another batch computes.

The manifest of a batch says which operations it waits for and which batch had
each of them then. A worker watches the files of that batch and writes down once
what it got, in ``supplies/N``, so that all commands and workers here use the same
value and a reader sees it later. Until then a client can point the wait at a
newer attempt or at an existing value with ``supplies/N.1``, ``N.2`` and so on.
Like results, all of these are write-once links.
"""

import json
from pathlib import Path

from ..store import Error
from . import engine, pools, slurm

_UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)


class Source:
    """Another batch, wherever its files are now. Archiving moves the whole pool."""

    def __init__(self, home, pool, batch):
        self.home, self.pool, self.batch = Path(home), pool, batch
        self.root = self.folder = self.manifest = None
        self.archived = False
        self.final = False  # no worker is left that could repair a damaged result
        self.known = {}  # results that we read already

    def visible(self):
        if self.folder and (self.folder / "manifest.json").is_file():
            return True
        for place in ("batches", "history"):
            root = self.home / place / self.pool
            folder = root if self.batch == self.pool else root / "additions" / self.batch
            if (folder / "manifest.json").is_file():
                if self.manifest is None:
                    self.manifest = engine.load(folder)
                    self.index = {name: i for i, name in enumerate(self.manifest["tasks"])}
                self.root, self.folder, self.archived = root, folder, place == "history"
                self.final |= self.archived
                return True
        return False

    @property
    def cancelled(self):
        return bool(self.root) and (self.root / "cancel").exists()

    def _published(self, name):
        if name not in self.known:
            if name in self.index:
                task, reuse = self.manifest["tasks"][name], self.manifest["reuse"].values()
                try:
                    result = engine._result(self.folder / "results" / str(self.index[name]), task,
                                            {r["run"]: r["outputs"] for r in reuse})
                except (FileNotFoundError, IsADirectoryError):
                    return None
                if engine.damaged(result) and not self.final:
                    return None
            else:
                result = next((engine.supply(self.folder, i) for i, wait in enumerate(self.manifest["awaits"])
                               if wait["name"] == name), None)
            if result is None:
                return None
            self.known[name] = result
        return self.known[name]

    def outcome(self, name):
        """The result of one command, or what blocked it. None while it may still come."""
        try:
            if not self.visible():
                return None
            todo, seen = [name], {name}
            while todo:
                one = todo.pop()
                result = self._published(one)
                if result is None:
                    parents = engine._parents(self.manifest["tasks"][one]) - seen if one in self.index else ()
                    seen.update(parents)
                    todo.extend(sorted(parents))
                elif one == name:
                    return result
                elif result["status"] in engine.DEAD:
                    return {"status": "blocked", "blocked_by": result.get("blocked_by", one)}
        except _UNREADABLE:
            pass  # A moving or delayed directory. Look again.
        return None

    def ended(self, ask=lambda ids: None):
        """Whether nobody can publish here any more. ``ask`` may get the state of these jobs from Slurm."""
        if not self.root or self.archived:
            return self.archived
        try:
            manifest, record = engine.load(self.root), slurm.announced(self.root)
            view = pools.Pool(self.root, manifest, (), record)
            self.final |= not view.resolve(ask(view.ids) if view.ids else None).running
        except (Error, *_UNREADABLE):
            return False
        return self.final

    def confirm_absent(self, name):
        """Ask the server, because a cached listing can hide the last result."""
        try:
            engine._confirm_absent(self.folder / "results" / str(self.index[name]))
        except (Error, OSError):
            return False
        return True


class Wait:
    """One operation that a batch needs from elsewhere."""

    def __init__(self, home, folder, number, entry, sources=None):
        self.home, self.folder = home, folder
        self.name, self.ports = entry["name"], entry["ports"]
        self.path = Path(folder) / "supplies" / str(number)
        self.at = {k: entry[k] for k in ("pool", "batch", "task")}
        self.turn = 0
        self.sources = {} if sources is None else sources

    def follow(self):
        """Read where the clients pointed this wait last."""
        while True:
            try:
                self.at = json.loads(self.path.with_name(f"{self.path.name}.{self.turn + 1}").read_bytes())
            except FileNotFoundError:
                return self.at
            self.turn += 1

    def point(self, at):
        """Only for a client that holds the study lock."""
        self.follow()
        engine._publish(self.path.with_name(f"{self.path.name}.{self.turn + 1}"), at)
        self.follow()

    @property
    def supply(self):
        return engine.supply(self.folder, int(self.path.name))

    @property
    def source(self):
        """The batch it waits for, or None if a client gave it a value or gave up."""
        if "batch" not in self.at:
            return None
        batch = self.at["batch"]
        if batch not in self.sources:
            self.sources[batch] = Source(self.home, self.at["pool"], batch)
        return self.sources[batch]

    def look(self, *, ended=False):
        """What it would get now, or None. With ``ended`` that no result came is an answer too."""
        self.follow()
        if "outputs" in self.at:
            return {"status": "supplied", "outputs": self.at["outputs"]}
        if "lost" in self.at:
            return {"status": "unfinished", "error": self.at["lost"]}
        source, where = self.source, {k: self.at[k] for k in ("pool", "batch")}
        found = source.outcome(self.at["task"])
        if found is None:
            if not ended:
                return None
            how = "was cancelled" if source.cancelled else "ended"
            return {"status": "unfinished", "error": f"Batch {source.batch} {how} before {self.name} finished", **where}
        if found["status"] == "failed":
            return {"status": "failed", "error": f"{self.name} failed in batch {source.batch}. {found['error']}", **where}
        if found["status"] in engine.DEAD:
            cause = found.get("blocked_by") or self.name
            return {"status": "blocked", "blocked_by": cause, **where,
                    "error": found.get("error") or f"{self.name} did not run in batch {source.batch}, because {cause} failed"}
        return {"status": "supplied", "outputs": found["outputs"], **where,
                **({"run": found["run"]} if found["status"] == "reused" else {})}

    def settle(self, ended):
        """For a worker: write down what this batch gets, once that is certain. Returns it, or None."""
        if made := self.supply:
            return made
        found = self.look()
        if found is None:
            source = self.source
            if not ended(source):
                return None
            # The last result can arrive between our look and the end of its workers.
            found = self.look()
            if found is None:
                if not source.confirm_absent(self.at["task"]) or self.source is not source:
                    return None
                found = self.look(ended=True)
        elif found["status"] in engine.DEAD:
            found = self.look()  # A correction may just have arrived.
            if found is None:
                return None
        if engine._publish(self.path, found):
            return found
        return self.supply

    def explain(self):
        """Why the work that needs this has not started, for a reader. None if nothing holds it up."""
        if self.supply:
            return None
        found = self.look()
        if found is None:
            source = self.source
            if source.archived:
                found = self.look(ended=True)
            elif source.cancelled:
                return f"Waiting for {self.name} in batch {source.batch}, which was cancelled"
            else:
                return f"Waiting for {self.name} in batch {source.batch}"
        if found["status"] == "supplied":
            return None
        return (f"{found['error'].rstrip('.')}. If you run {self.name} again before this batch gives up, "
                "it uses the new result")


def waits(home, folder, manifest, sources=None):
    return [Wait(home, folder, i, entry, sources) for i, entry in enumerate(manifest["awaits"])]


def explain(home, folder, manifest, states):
    """{unfinished operation: what it waits for}, including those behind another one that waits."""
    reasons = {}
    for wait in waits(home, folder, manifest):
        try:
            if reason := wait.explain():
                reasons[wait.name] = reason
        except _UNREADABLE as exc:
            reasons[wait.name] = f"Cannot see what became of {wait.name} ({exc})"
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


def summary(folder, manifest):
    """{operation from elsewhere: what became of it}, as far as this batch knows."""
    report = {}
    for number, entry in enumerate(manifest["awaits"]):
        made = engine.supply(folder, number)
        wait = {"batch": Wait(None, folder, number, entry).follow().get("batch")}
        if made:
            wait = {"batch": made.get("batch"), "state": made["status"], "error": made.get("error")}
        report[entry["name"]] = {"state": "waiting", **{k: v for k, v in wait.items() if v is not None}}
    return report
