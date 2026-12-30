"""Keep a study going on Slurm until no decision asks for more.

Workers never open the study, so somebody has to import a decision, declare its
steps and hand them out. ``Study.follow`` does that in one small process on the
submitting host. All it has to know is in the study, also which pools are its
own. If it dies, the jobs finish what they were given, and starting it again
continues from there.
"""

import shutil
import sqlite3
import time
from collections import Counter

from .graph import FINE, Links, exact
from .store import Error
from .workflow import slurm
from .workflow.batches import summarize

TRIES = 3  # allocations that may end under one operation before we give up on it
PATIENCE = 600  # seconds in which the queue, a lock or a job may stay out of reach


class _Fatal(Exception):
    """Waiting would not help."""


class Follower:
    def __init__(self, study, targets, profiles, automatic, idle_seconds, tell):
        self.study, self.targets, self.tell = study, targets, tell
        self.sizes = dict(profiles=profiles, automatic=automatic)
        self.idle_seconds = idle_seconds
        self.partition = study._partitions(profiles, automatic)
        self.key = sorted(set(targets))  # a pool with these belongs to us, whichever process started it
        self.reports = {}  # {pool: its last report}
        self.others = set()  # pools that do work equal to ours, whoever asked for it
        self.unclear = {}  # {pool of unknown state: (what we last saw of it, since when)}
        self.tries = Counter()  # {operation: allocations that ended before it did}
        self.unfit = {}  # {operation: (its declaration, why no job of ours can run it)}
        self.chosen, self.reused, self.said = {}, {}, set()
        self.warnings = {}
        self.stopped = None
        self.idle = False  # nothing to start and nothing to wait for

    def run(self, every):
        since = None
        try:
            while True:
                try:
                    self._launch()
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
                if self.stopped or self.idle and not self._own():
                    return self._result()
                time.sleep(every)
        finally:
            self._close()

    # Pools ------------------------------------------------------------------

    def _own(self):
        return [name for name, record in self.study.batches.state.active().items() if record.follower == self.key]

    def _close(self):
        """Nobody gives more work to our pools once we are gone, so their workers need not wait for it."""
        try:
            for pool in self._own():
                self.study.close_pool(pool)
        except (Error, OSError, sqlite3.Error) as exc:
            self._say(f"Could not close every pool ({exc}). The jobs end by themselves "
                      f"{self.idle_seconds} seconds after their last work")

    def _related(self):
        """Active pools that we have to hear from: our own, and all with work that we need."""
        study = self.study
        wanted = self._operations(study._upstream(study._goals_and_steps(self.targets)))
        return [name for name, record in study.batches.state.active().items()
                if record.follower == self.key or name in self.others or any(
                    not wanted.isdisjoint(batch.operations) for batch in record.batches.values())]

    def _operations(self, data):
        return {maker["name"] for name in data if (maker := self.study.producer(name))}

    def _launch(self):
        """Look at everything once. Submit a new pool if ours cannot take the work."""
        study, plans = self.study, []

        def once():
            plans.append(self._advance())
            return plans[0]

        try:
            report = study._launch(once, idle_seconds=self.idle_seconds, follower=self.key, **self.sizes)
        except slurm.Refused as exc:
            raise _Fatal from exc
        except Error as exc:
            if not plans or not plans[0]:
                raise
            if not study.batches.state.holders({op["name"] for op in plans[0]["run"]}):
                raise _Fatal from exc  # We never got as far as asking Slurm.
            # Slurm may have accepted the job although the call failed. The pool keeps
            # its operations, so nothing runs twice, and each look asks for the job.
            self._say(f"Waiting: {exc}")
            return
        if report and report["pool"]:
            self._say(f"Submitted {', '.join(report['operations'])} as pool {report['pool']}, "
                      f"jobs {', '.join(report['jobs'])}")

    # One look -----------------------------------------------------------------

    def _advance(self):
        """Collect, follow decisions and hand out work, under the study lock.

        Returns a plan if it needs a new allocation.
        """
        study, self.idle = self.study, False
        # Somebody else can collect a pool before we look again. Its last report still counts.
        seen = [pool for pool, report in self.reports.items() if report["running"]]
        for pool in dict.fromkeys([*self._related(), *seen]):
            self._collected(pool, study.batches.collect(study._import, pool)[pool])
        if self.stopped:
            return None
        records = study.batches.state.active()
        held = {op: pool for pool, record in records.items() for op in record.reserved}
        plan, equal = self._plan(held)
        if not plan["run"]:
            waiting = {held[op] for op in held.keys() & self._operations(plan["inspected"])} | {
                held[op] for op in equal.values()}
            if not waiting:
                self.idle = True
                for pool in self._own():
                    study.batches.close_pool(pool)
            elif waiting <= self._lost():
                self._give_up(sorted(waiting))
            return None
        study._restore_inputs(self.targets)
        for pool in reversed(self._own()):
            if added := self._add(pool, plan):
                self._say(f"Added {', '.join(op['name'] for op in plan['run'])} to pool {pool} as {added}")
                return None
        # An addition that failed halfway keeps its operations until the next look settles it.
        study.batches.refuse_overlap({op["name"] for op in plan["run"]})
        # If sbatch fails, a job may exist all the same, and a person may have to look.
        # So ask for the queue first. Without it we can still wait, as nothing is reserved yet.
        if shutil.which("squeue") and (error := slurm.Scheduler(()).error):
            raise Error(error)
        return plan

    def _plan(self, held):
        """What can start now, and {operation: one at work that will give the same result}."""
        study, equal = self.study, {}
        while True:
            plan = study._plan_and_reuse(*self.targets, pending=held.keys() | equal.keys(), failed=self._failed())
            self._note(plan)
            self.reused |= dict.fromkeys(plan["reused"])
            report = {}
            study._warn_gpu_reuse(report, self.partition, (k for k in plan["goals"] if k in plan["available"]))
            self._warn(report)
            found = self._equal(plan, held)
            large = [] if found else [op for op in plan["run"] if not self._fits(op)]
            if not found and not large:
                self.others = {held[op] for op in equal.values()}
                return plan, equal
            for name, twin in found.items():
                self._say(f"{name} waits for {twin}, which does the same work")
            equal |= found

    def _equal(self, plan, held):
        """Work of this plan that a pool already does under another name."""
        from .study import _Twins

        study, links, twins, found = self.study, Links(self.study), _Twins(), {}
        busy = [study.records.ops[name] for name in held if name in study.records.ops]
        starts = {op["name"] for op in plan["run"]}
        makes = {name: op for op in (*busy, *plan["run"]) for name in op["outputs"].values()}
        same = {}  # {operation: the first one like it}
        for name in study._order(study._upstream(makes, links), links):
            op = makes.get(name)
            if op is None or op["name"] in same:
                continue
            own, inputs = study.own_names(op), {}
            for port, source in op["inputs"].items():
                if maker := makes.get(source):
                    made = next(p for p, d in maker["outputs"].items() if d == source)
                    inputs[port] = [same.get(maker["name"], maker["name"]), made, own.get(port)]
                else:
                    inputs[port] = exact(links.digest(source), own.get(port))
            ignored = frozenset.intersection(*(
                frozenset(e.port for e in links.edges(d) if e.ignored and not any(
                    op["inputs"][p] in makes for p in e.given)) for d in op["outputs"].values()))
            recipe = study.recipe(op)
            twin = twins.find(recipe, inputs, ignored)
            same[op["name"]] = twin or op["name"]
            if twin is None:
                twins.add(op["name"], recipe, inputs)
            elif op["name"] in starts and twin in held:
                found[op["name"]] = twin
        return found

    def _fits(self, op):
        """Whether a job as we would submit it can run this. If not, it counts as failed."""
        study = self.study
        try:
            task = {"name": op["name"], "resources": study._resources(op)}
            slurm.requests(study.home / "batches" / "<POOL>", [task], **self.sizes)
        except Error as exc:
            self.unfit[op["name"]] = study._attempt_basis(op), str(exc)
            self._say(f"FAILED {op['name']}: {exc}")
            return False
        return True

    def _add(self, pool, plan):
        """Try to use an allocation that we already have."""
        study = self.study
        try:
            root, parts, capacity = study.batches.open_pool(pool)
            return study._extend(root, parts, capacity, plan, study._tasks(plan))
        except Error:
            return None  # It closed, is ending or is too small.

    def _lost(self):
        """Pools of which nobody could tell for a while whether they still work."""
        return {pool for pool, (_, since) in self.unclear.items() if time.monotonic() - since > PATIENCE}

    def _give_up(self, pools):
        why = " ".join(self.reports[pool]["unknown"] for pool in pools)
        self.stopped = (f"Nothing is left to do except work that may or may not be running. {why}. "
                        "Then start praxic follow again")

    def _collected(self, pool, report):
        self.reports[pool] = report
        for part in (report, *report.get("additions", {}).values()):
            self._note(part)
            self._warn(part, keep=False)
            for name, failure in part["failed"].items():
                self._say(f"FAILED {name}: {failure['error']}. Its log is in praxic collect {pool}")
            if not report["running"] and report.get("job_ids"):
                for name in part["unfinished"]:
                    self.tries[name] += 1
                    self._say(f"Pool {pool} ended before {name} did (allocation {self.tries[name]} of {TRIES})")
        if report["running"] and "unknown" in report:
            sight = [report["unknown"], *(part["operations"] for part in (report, *report.get("additions", {}).values()))]
            if self.unclear.get(pool, (None,))[0] != sight:
                self.unclear[pool] = sight, time.monotonic()
        else:
            self.unclear.pop(pool, None)
        if report.get("cancelled"):
            self.stopped = f"Pool {pool} was cancelled. Start praxic follow again to continue"

    # What we tell -----------------------------------------------------------------

    def _note(self, part):
        for name, choice in part.get("chosen", {}).items():
            self.chosen[name] = choice
            self._say(f"{name} chose {', '.join(choice['steps']) or 'to stop'}")
        for name, why in part.get("not_followed", {}).items():
            self._say(f"FAILED {name}: {why}")

    def _warn(self, part, *, keep=True):
        for warning in part.get("warnings", ()):
            self._say(f"Warning: {warning}")
            if keep:
                self.warnings[warning] = None

    def _failed(self):
        """What not to try again: the same work already failed, outlived several allocations or fits none."""
        study, links = self.study, Links(self.study)
        failed = {name for name, count in self.tries.items() if count >= TRIES}
        for name, entry in study.batches.state.failures().items():
            op = study.records.ops.get(name)
            if op and "blocked_by" not in entry and study._last_failure(op, entry, links):
                failed.add(name)
        self.unfit = {name: (basis, why) for name, (basis, why) in self.unfit.items()
                      if name in study.records.ops and study._attempt_basis(study.records.ops[name]) == basis}
        return failed | self.unfit.keys()

    def _say(self, line):
        if self.tell and line not in self.said:
            self.said.add(line)
            self.tell(line)

    def _result(self):
        """How everything stands now. A new process gives the same answer, because it comes from the study."""
        study = self.study
        study.records.refresh(now=True)
        found = study._standing(self.targets)
        states = found["states"]
        check = study.check(*study._ranked(found["above"])) if found["above"] else {"problems": {}}

        def lacking(name):
            op = study.records.ops.get(name)
            return op and any(states.get(d, {"state": "current"})["state"] not in FINE for d in op["outputs"].values())

        parts = [p for r in self.reports.values() for p in (r, *r.get("additions", {}).values())]
        last = dict.fromkeys(w for part in parts for w in part.get("warnings", ()))
        conflicts = [c for part in self.reports.values() for c in part.get("worker_conflicts", ())]
        report = {
            "pools": list(self.reports),
            "ran": list(dict.fromkeys(name for part in parts for name in part["ran"])),
            "reused": list(dict.fromkeys([*self.reused, *(name for part in parts for name in part["reused"])])),
            "failed": {**{name: f for name, f in check.get("failures", {}).items() if lacking(name)},
                       **{name: {"error": why} for name, (_, why) in self.unfit.items() if lacking(name)}},
            "blocked": [name for name in check.get("blocked", {}) if lacking(name)],
            "unfinished": [name for name in self.tries if lacking(name)],
            **({"chosen": self.chosen} if self.chosen else {}),
            **{key: found[key] for key in ("not_followed", "not_chosen") if found[key]},
            **({"warnings": [*self.warnings, *last]} if self.warnings or last else {}),
            **({"worker_conflicts": conflicts} if conflicts else {}),
            **({"stopped": self.stopped} if self.stopped else {}),
        }
        summarize(report)
        named = set(found["names"])
        report["succeeded"] = report["succeeded"] and found["current"] and not self.stopped
        return {**report, "current": found["current"],
                "problems": {name: entry for name, entry in check["problems"].items() if name in named}}
