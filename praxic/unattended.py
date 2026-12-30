"""Keep a study going on Slurm until no decision asks for more.

Workers never open the study, so somebody has to import a decision, declare its
steps and hand them out. ``Study.follow`` does that in one small process on the
submitting host. All it knows is in the study: if it dies, the jobs finish what
they were given, and starting it again continues from there.
"""

import sqlite3
import time
from collections import Counter

from .graph import FINE, UNFOLLOWED, Links
from .store import Error
from .workflow.batches import summarize

TRIES = 3  # allocations that may end under one operation before we give up on it
PATIENCE = 600  # seconds in which the queue or a lock may stay out of reach


class _Fatal(Exception):
    """Waiting would not help."""


class Follower:
    def __init__(self, study, targets, launch, tell):
        self.study, self.targets, self.launch, self.tell = study, targets, launch, tell
        self.pools = []  # those that we started or gave work
        self.reports = {}  # {pool: its last report}
        self.tries = Counter()  # {operation: allocations that ended before it did}
        self.chosen, self.refused, self.reused, self.said = {}, {}, {}, set()
        self.stopped = None
        self.idle = False  # nothing to start and nothing to wait for

    def run(self, every):
        since = None
        while True:
            try:
                self.launch(self._advance)
                since = None
            except _Fatal as exc:
                raise exc.__cause__ from None
            except (Error, sqlite3.OperationalError) as exc:
                now = time.monotonic()
                since = since or now
                if now - since > PATIENCE:
                    raise Error(f"{exc}. This has not changed for {PATIENCE // 60} minutes. "
                                "Start praxic follow again to continue") from None
                self._say(f"Waiting: {exc}")
            if self.stopped or self.idle and not self._ours():
                return self._result()
            time.sleep(every)

    def _ours(self):
        return self.study.batches.state.owners().keys() & set(self.pools)

    def _advance(self):
        """One look at everything, under the study lock. Returns a plan if it needs a new allocation."""
        study, self.idle = self.study, False
        # Somebody else can collect a pool before we look again. Its last report still counts.
        ours = [p for p in self.pools if self.reports.get(p, {"running": True})["running"]]
        for pool in dict.fromkeys([*self._related(), *ours]):
            self._collected(pool, study.batches.collect(study._import, pool)[pool])
        if self.stopped:
            return None
        held = {op for record in study.batches.state.active().values() for op in record.reserved}
        plan = study._plan_and_reuse(*self.targets, pending=held, failed=self._failed())
        self._note(plan)
        self.reused |= dict.fromkeys(plan["reused"])
        if not plan["run"]:
            if not held & self._operations(plan["inspected"]):
                self.idle = True
                for pool in self._ours():
                    study.batches.close_pool(pool)
            return None
        study._restore_inputs(self.targets)
        for pool in reversed(self._related()):
            if study.batches.state.owners()[pool] is None and (added := self._add(pool, plan)):
                self._say(f"Added {', '.join(op['name'] for op in plan['run'])} to pool {pool} as {added}")
                return None
        return plan

    def _add(self, pool, plan):
        """Try to use an allocation that we already have."""
        study = self.study
        try:
            root, parts, capacity = study.batches.open_pool(pool)
            added = study._extend(root, parts, capacity, plan, study._tasks(plan))
        except Error:
            return None  # It closed, is ending or is too small.
        if pool not in self.pools:
            self.pools.append(pool)
        return added

    def started(self, report):
        self.pools.append(report["pool"])
        self._say(f"Submitted {', '.join(report['operations'])} as pool {report['pool']}, "
                  f"jobs {', '.join(report['jobs'])}")

    def _operations(self, data):
        return {maker["name"] for name in data if (maker := self.study.producer(name))}

    def _related(self):
        """Active pools that worked on what we follow, also those of a follower that died."""
        study = self.study
        wanted = self._operations(study._upstream(study._goals_and_steps(self.targets)))
        return [name for name, record in study.batches.state.active().items() if name in self.pools or any(
            not wanted.isdisjoint(batch.operations) for batch in record.batches.values())]

    def _collected(self, pool, report):
        self.reports[pool] = report
        for part in (report, *report.get("additions", {}).values()):
            self._note(part)
            for warning in part.get("warnings", ()):
                self._say(f"Warning: {warning}")
            for name, failure in part["failed"].items():
                self._say(f"FAILED {name}: {failure['error']}. Its log is in praxic collect {pool}")
            if not report["running"]:
                for name in part["unfinished"]:
                    self.tries[name] += 1
                    self._say(f"Pool {pool} ended before {name} did (allocation {self.tries[name]} of {TRIES})")
        if report.get("cancelled"):
            self.stopped = f"Pool {pool} was cancelled. Start praxic follow again to continue"

    def _note(self, part):
        for name, choice in part.get("chosen", {}).items():
            self.chosen[name] = choice
            self._say(f"{name} chose {', '.join(choice['steps']) or 'to stop'}")
        for name, why in part.get("not_followed", {}).items():
            self.refused[name] = why
            self._say(f"FAILED {name}: {why}")

    def _failed(self):
        """What not to try again: the same work already failed, or outlived several allocations."""
        study, links = self.study, Links(self.study)
        failed = {name for name, count in self.tries.items() if count >= TRIES}
        for name, entry in study.batches.state.failures().items():
            op = study.records.ops.get(name)
            if op and "blocked_by" not in entry and study._last_failure(op, entry, links):
                failed.add(name)
        return failed

    def _say(self, line):
        if self.tell and line not in self.said:
            self.said.add(line)
            self.tell(line)

    def _result(self):
        study = self.study
        study.records.refresh(now=True)
        names = study._goals_and_steps(self.targets)
        check = study.check(*names) if names else {"current": True, "problems": {}}
        problems = check["problems"]

        def lacking(name):
            op = study.records.ops.get(name)
            return op and any(d in problems for d in op["outputs"].values())

        parts = [p for r in self.reports.values() for p in (r, *r.get("additions", {}).values())]
        states = study.states(names) if names else {}
        refused = {name: why for name, why in self.refused.items() if name in study.records.ops and any(
            states.get(d, {}).get("state") == UNFOLLOWED for d in study.records.ops[name]["outputs"].values())}
        report = {
            "pools": list(self.reports),
            "ran": list(dict.fromkeys(name for part in parts for name in part["ran"])),
            "reused": list(dict.fromkeys([*self.reused, *(name for part in parts for name in part["reused"])])),
            "failed": {name: f for name, f in check.get("failures", {}).items() if lacking(name)},
            "blocked": [name for name in check.get("blocked", {}) if lacking(name)],
            "unfinished": [name for name in self.tries if lacking(name)],
            **({"chosen": self.chosen} if self.chosen else {}),
            **({"not_followed": refused} if refused else {}),
            **({"stopped": self.stopped} if self.stopped else {}),
        }
        summarize(report)
        report["succeeded"] = report["succeeded"] and not self.stopped
        return {**report, "current": all(states[n]["state"] in FINE for n in names), "problems": problems}
