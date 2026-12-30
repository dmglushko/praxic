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

from .store import Error, dumps
from .workflow import engine, failures, slurm

TRIES = 3  # allocations that may end while a command runs before we give up on it
PATIENCE = 600  # seconds in which the queue, a lock or a job may stay out of reach


class _Fatal(Exception):
    """Waiting would not help."""


class Follower:
    def __init__(self, study, targets, profiles, automatic, idle_seconds, tell):
        self.study, self.targets, self.tell = study, targets, tell
        self.sizes = dict(profiles=profiles, automatic=automatic)
        self.idle_seconds = idle_seconds
        self.partition = study._partitions(profiles, automatic)
        # A pool with these belongs to us, whichever process started it. An operation and its output are the same here.
        self.key = sorted({maker["name"] if (maker := study.producer(name)) else name for name in study._targets(targets)})
        self.reports = {}  # {pool: its last report}
        self.others = set()  # pools that do work equal to ours, whoever asked for it
        self.unclear = {}  # {pool of unknown state: (what we last saw of it, since when)}
        self.cancelled = {name for name in study.batches.state.active()  # before us, so that does not mean us
                          if (study.batches.path(name) / "cancel").exists()}
        self.lost = []  # (name, command, inputs) of all that an allocation did not finish
        self.unfit = {}  # {operation: why no job of ours can run it}, at the last look
        self.fails = {}  # {operation: the one like it that failed}, at the last look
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
                except (Error, OSError, sqlite3.OperationalError) as exc:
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
        def attempt(action, *args):
            try:
                return action(*args)
            except (Error, OSError, sqlite3.Error) as exc:
                self._say(f"Could not close every pool ({exc}). The jobs end by themselves "
                          f"{self.idle_seconds} seconds after their last work")

        for pool in attempt(self._own) or ():
            attempt(self.study.close_pool, pool)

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
            if exc.later:
                raise  # Other jobs have to end first, so we wait as for anything else that may pass.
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
        held = {op: pool for pool, record in study.batches.state.active().items() for op in record.reserved}
        study._restore_inputs(self.targets)
        plan, commands, waits, self.fails = self._plan(held)
        self.others = {held[op] for op in waits.values()}
        if not plan["run"]:
            waiting = {held[op] for op in held.keys() & self._operations(plan["inspected"])} | self.others
            if not waiting:
                self.idle = True
                for pool in self._own():
                    study.batches.close_pool(pool)
            # A pool of ours can also stay unknown when nobody needs its work any more.
            if (left := waiting or set(self._own())) and left <= self._lost():
                self._give_up(sorted(left))
            return None
        for pool in reversed(self._own()):
            if added := self._add(pool, plan, commands):
                self._say(f"Added {', '.join(op['name'] for op in plan['run'])} to pool {pool} as {added}")
                return None
        # An addition that failed halfway keeps its operations until the next look settles it.
        study.batches.refuse_overlap({op["name"] for op in plan["run"]})
        # If sbatch fails, a job may exist all the same, and a person may have to look.
        # So ask for the queue first. Without it we can still wait, as nothing is reserved yet.
        if shutil.which("squeue") and (error := slurm.Scheduler(()).error):
            raise Error(error)
        return {**plan, "commands": commands}

    def _plan(self, held):
        """What can start now. What cannot be prepared or fits no job of ours counts as failed."""
        study, self.unfit = self.study, {}
        known = study._known_failures(study.batches.state.failures())
        for name, task, inputs in self._given_up():
            known.fail(name, task["recipe"], task["resources"], inputs)
        for name, task, results in study.batches.under_way():
            known.hold(name, task, results)

        def told(plan):
            self._note(plan)
            self.reused |= dict.fromkeys(plan["reused"])
            report = {}
            study._warn_gpu_reuse(report, self.partition, (k for k in plan["goals"] if k in plan["available"]))
            self._warn(report)

        def spoilt(name, why):
            self.unfit[name] = why
            self._say(f"FAILED {name}: {why}")

        work = study._new_work(self.targets, known, told=told, spoilt=spoilt, pending=held, fits=lambda task: (
            slurm.requests(study.home / "batches" / "<POOL>", [task], **self.sizes)))
        for name, twin in work.waits.items():
            self._say(f"{name} waits for {twin}, which does the same work")
        given_up = {name for name, _, _ in self._given_up()}
        for name, twin in work.fails.items():
            if twin in given_up:
                self._say(f"FAILED {name}: {TRIES} allocations ended while {'it' if twin == name else twin} ran")
            elif twin != name:
                self._say(f"FAILED {name}: {twin} does the same work and failed")
        return work

    def _add(self, pool, plan, commands):
        """Try to use an allocation that we already have."""
        study = self.study
        try:
            root, parts, capacity = study.batches.open_pool(pool)
            return study._extend(root, parts, capacity, plan, commands)
        except Error:
            return None  # It closed, is ending or is too small.

    def _given_up(self):
        """Commands during which too many allocations ended."""
        counts = Counter(self._work(*one) for one in self.lost)
        return {self._work(*one): one for one in self.lost if counts[self._work(*one)] >= TRIES}.values()

    @staticmethod
    def _work(name, task, inputs):
        """The same after a restart of the command, but not after a change to it."""
        return dumps([task["recipe"], task["resources"], inputs])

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
            self._ended(pool, report)
        if report["running"] and "unknown" in report:
            sight = [report["unknown"], *(part["operations"] for part in (report, *report.get("additions", {}).values()))]
            if self.unclear.get(pool, (None,))[0] != sight:
                self.unclear[pool] = sight, time.monotonic()
        else:
            self.unclear.pop(pool, None)
        if report.get("cancelled") and pool not in self.cancelled:
            self.stopped = f"Pool {pool} was cancelled. Start praxic follow again to continue"

    def _ended(self, pool, report):
        """Remember what an allocation did not finish.

        Only a command that it was running counts, or one could give up on
        steps that never had a turn. If it neither ran nor finished anything, all count.
        """
        parts = [(report, "."), *((part, part["directory"]) for part in report.get("additions", {}).values())]
        begun = [name for part, _ in parts for name in part.get("interrupted", ())]
        progress = any(state != "unfinished" for part, _ in parts for state in part["operations"].values())
        for part, folder in parts:
            counted = part.get("interrupted", ()) if begun or progress else part["unfinished"]
            if not counted:
                continue
            folder = self.study.root / report["archive"] / folder
            manifest = engine.load(folder)
            results = engine.results(folder, manifest)
            for name in counted:
                if task := manifest["tasks"].get(name):
                    one = name, task, failures.inputs(task, results)
                    self.lost.append(one)
                    count = sum(self._work(*other) == self._work(*one) for other in self.lost)
                    self._say(f"Pool {pool} ended before {name} did (allocation {count} of {TRIES})")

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

    def _say(self, line):
        if self.tell and line not in self.said:
            self.said.add(line)
            self.tell(line)

    def _result(self):
        """How everything stands now. A new process gives the same answer, because it comes from the study."""
        study = self.study
        parts = [p for r in self.reports.values() for p in (r, *r.get("additions", {}).values())]
        warnings = dict.fromkeys([*self.warnings, *(w for part in parts for w in part.get("warnings", ()))])
        conflicts = [c for part in self.reports.values() for c in part.get("worker_conflicts", ())]
        given_up = {name for name, _, _ in self._given_up()}
        lost = {name for part in parts for name in part["unfinished"]} | {
            name for name, twin in self.fails.items() if twin in given_up}
        report = {
            "pools": list(self.reports),
            "ran": list(dict.fromkeys(name for part in parts for name in part["ran"])),
            "reused": list(dict.fromkeys([*self.reused, *(name for part in parts for name in part["reused"])])),
            **({"chosen": self.chosen} if self.chosen else {}),
            **({"warnings": list(warnings)} if warnings else {}),
            **({"worker_conflicts": conflicts} if conflicts else {}),
            **({"stopped": self.stopped} if self.stopped else {}),
        }

        def add(check):
            def lacking(names):
                return [name for name in names if (op := study.records.ops.get(name))
                        and not check["problems"].keys().isdisjoint(op["outputs"].values())]

            failed = {**check.get("failures", {}), **{name: {"error": why} for name, why in self.unfit.items()}}
            report["failed"] = {name: failed[name] for name in lacking(failed)}
            report["unfinished"] = lacking(sorted(lost))
            report["blocked"] = [name for name in lacking(dict.fromkeys([*check.get("blocked", {}), *self.fails]))
                                 if name not in report["failed"] and name not in lost]

        result = study._conclude(self.targets, report, add)
        return {**result, "succeeded": result["succeeded"] and not self.stopped}
