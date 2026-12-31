"""Keep a study going on a machine until no decision asks for more.

Workers never open the study, so somebody has to import a decision, declare its
steps and hand them out. ``Study.follow`` does that in one small process on the
submitting host. All it has to know is in the study, also which pools are its
own. If it dies, the jobs finish what they were given, and starting it again
continues from there.
"""

import sqlite3
import time

from .store import Error, dumps
from .twins import Known
from .workflow import engine, failures, machines
from .workflow.batches import Outdated, problems_of

TRIES = 3  # allocations that may end while a command runs before we give up on it
PATIENCE = 600  # seconds in which the queue, a lock or a job may stay out of reach


class _Fatal(Exception):
    """Waiting would not help."""


class Follower:
    def __init__(self, study, aim, profiles, automatic, idle_seconds, tell, adapter, ref):
        self.study, self.aim, self.tell = study, aim, tell
        self.adapter, self.ref = adapter, ref
        self.sizes = dict(profiles=profiles, automatic=automatic)
        self.idle_seconds = idle_seconds
        self.partition = study._partitions(profiles, automatic)
        # A pool with these belongs to us, whichever process started it. An operation stands for its outputs.
        self.key = {"include_hidden": aim.include_hidden} if aim.every else sorted(set(aim.names))
        self.reports = {}  # {pool: its last report}
        self.interruptions = {}  # unread when this follower started, reported with the retry
        self.watched = {}  # pools to look at until their last report, also if somebody else collects it
        self.mine = set()  # those of them that we or an earlier process submitted
        self.limited = {}  # {pool that did not get all its jobs: the limit that Slurm named}
        self.unclear = {}  # {pool of unknown state: (what we last saw of it, since when)}
        self.cancelled = {name for name in study.batches.state.active()  # before us, so that does not mean us
                          if (study.batches.path(name) / "cancel").exists()}
        self.refusal = None  # (the last limit that Slurm named, pools that worked then, when)
        self.cut = Known()  # commands that ended with somebody else's cancelled pool, until the next plan
        self.cut_in = {}  # {operation: that pool}
        self.lost = {}  # {work: (operation, recipe, resources, inputs, pools that ended while it ran)}
        self.unfit = {}  # {operation: why no job of ours can run it}, at the last look
        self.fails = {}  # {operation: the one like it that failed}, at the last look
        self.chosen, self.reused, self.said = {}, {}, set()
        self.warnings = {}
        self.stopped = None
        self.idle = False  # nothing to start and nothing to wait for

    def run(self, every):
        batches = self.study.batches
        defer, batches.defer = batches.defer, True  # Wait for the final report, including for Python callers.
        since = None
        try:
            while True:
                try:
                    self._launch()
                    since = None
                except _Fatal as exc:
                    raise exc.__cause__ from None
                except (Error, OSError, sqlite3.OperationalError, Outdated) as exc:
                    if isinstance(exc, Outdated):
                        exc = Error("The plan changed before work could be reserved")
                        self._deliver()
                    now = time.monotonic()
                    if isinstance(exc, machines.Rejected) and self._working():
                        since = None  # The limit can pass when one of these ends.
                    since = since or now
                    if now - since > PATIENCE:
                        raise Error(f"{exc}. This has not changed for {PATIENCE // 60} minutes. "
                                    "Start praxic follow again to continue") from None
                    self._say(f"Waiting: {exc}")
                if self.stopped or self.idle and not self._own():
                    result = self._result()
                    break
                time.sleep(every)
        finally:
            self._close()
            # A refusal or an interrupt prints no final report. Its unseen problems stay unread.
            batches.defer = defer
            batches.forget_delivery()
        self._deliver()
        return result

    def _deliver(self):
        """Each look and close starts a new delivery. Keep all reports until the caller has them."""
        batches = self.study.batches
        for pool, report in self.reports.items():
            batches.deliver_report(pool, report)
        for pool, keys in self.interruptions.items():
            batches.deliver(pool, keys)
        batches.hand_over()

    # Pools ------------------------------------------------------------------

    def _own(self):
        return [name for name, record in self.study.batches.state.active().items()
                if record.follower == self.key and record.machine == self.ref]

    def _close(self):
        """Our pools get no more work, so their workers need not wait for it."""
        def attempt(action, *args):
            try:
                return action(*args)
            except (Error, OSError, sqlite3.Error) as exc:
                self._say(f"Could not close every pool ({exc}). The jobs end by themselves "
                          f"{self.idle_seconds} seconds after their last work")

        for pool in attempt(self._own) or ():
            attempt(self.study.close_pool, pool)

    def _watch(self, wanted):
        """Pools that we have to hear from: our own, and all with work that we need."""
        self.mine.update(self._own())
        for name, record in self.study.batches.state.active().items():
            if name in self.mine or any(
                    not wanted.isdisjoint(batch.operations) for batch in record.batches.values()):
                self.watched[name] = None
        return list(self.watched)

    def _working(self):
        return {pool for pool in self.watched if (report := self.reports.get(pool))
                and report["running"] and "unknown" not in report}

    def _submitted(self, pools):
        """Remember them at once, because somebody else can collect a pool before our next look."""
        self.mine.update(pools)
        self.watched |= dict.fromkeys(pools)

    def _operations(self, data):
        return {maker["name"] for name in data if (maker := self.study.producer(name))}

    def _launch(self):
        """Look at everything once. Submit a new pool if ours cannot take the work."""
        study, plans = self.study, []

        def once(size):
            plans.append(self._advance(size))
            return plans[0]

        try:
            report = study._launch(once, adapter=self.adapter, ref=self.ref, idle_seconds=self.idle_seconds, follower=self.key, **self.sizes)
        except Error as exc:
            held = plans and plans[0] and study.batches.state.holders({op["name"] for op in plans[0]["run"]})
            pools = {pool for pool, _ in held.values()} if held else set()
            self._submitted(pools)
            if isinstance(exc, machines.Rejected):
                if not exc.later:
                    raise _Fatal from exc
                self.limited |= dict.fromkeys(pools, str(exc))
                self._close()  # Our own idle jobs count towards the limit too.
                if plans:
                    self.refusal = exc, self._working(), time.monotonic()
                raise  # Other jobs have to end first, so we wait as for anything else that may pass.
            if not plans or not plans[0]:
                raise
            if not held:
                raise _Fatal from exc  # We never got as far as asking Slurm.
            # Slurm may have accepted the job although the call failed. The pool keeps
            # its operations, so nothing runs twice, and each look asks for the job.
            self._say(f"Waiting: {exc}")
            return
        if report and report["pool"]:
            self._submitted([report["pool"]])
            self._say(f"Submitted {', '.join(report['operations'])} as pool {report['pool']}, "
                      f"jobs {', '.join(report['jobs'])}")

    # One look -----------------------------------------------------------------

    def _advance(self, size):
        """Collect, follow decisions and hand out work, with the claim.

        Returns a plan if it needs a new allocation.
        """
        study, self.idle = self.study, False
        self._deliver()
        self.wanted = self._operations(study._upstream(study._goals_and_steps(self.aim)))
        # A previous follower may have collected the interruption and stopped before reporting it.
        for pool, keys in study.batches.interruptions(self.wanted):
            self.interruptions.setdefault(pool, set()).update(keys)
            study.batches.deliver(pool, keys)
        for pool in self._watch(self.wanted):
            try:
                report = study.batches.collect(study._import, pool)[pool]
            except Error:
                if study.batches.path(pool).exists() or pool in study.batches.state.owners():
                    raise
                # Someone released it without a report. Its work counts as not started.
                self.unclear.pop(pool, None)
                del self.watched[pool]
                continue
            self._collected(pool, report)
            if not report["running"]:
                del self.watched[pool]
        study.batches.finish_moves()
        if self.stopped:
            return None
        held = {op: pool for pool, record in study.batches.state.active().items() for op in record.reserved}
        study._restore_inputs(self.aim)
        plan, commands, waits, self.fails = self._plan(held, size)
        others = {held[op] for op in waits.values()}  # pools that do work equal to ours, whoever asked for it
        self.watched |= dict.fromkeys(others)
        cut = self.cut.among(commands.tasks)[0]
        if cut:
            # Give workers that still need the cancelled job time to report its loss.
            if not self.waiting_for:
                self._stop(", ".join(sorted({self.cut_in[name] for name in cut.values()})))
            return None
        self.cut = Known()
        if not plan["run"]:
            waiting = {held[op] for op in held.keys() & self._operations(plan["inspected"])} | others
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
        if self.refusal:
            exc, working, when = self.refusal
            if working and working == self._working() and time.monotonic() - when < PATIENCE:
                raise exc  # Nothing ended since, so do not ask Slurm at every look.
        # If sbatch fails, a job may exist all the same, and a person may have to look.
        # So ask for the queue first. Without it we can still wait, as nothing is reserved yet.
        if error := machines.poll(self.ref, {}).error:
            raise Error(error)
        return {**plan, "commands": commands}

    def _plan(self, held, size):
        """What can start now. What cannot be prepared or fits no job of ours counts as failed."""
        study, self.unfit = self.study, {}
        known = study._known_failures()
        for name, recipe, resources, inputs, _ in self._given_up():
            known.fail(name, recipe, resources, inputs)
        study._under_way(known)

        def told(plan):
            self._note(plan)
            self.reused |= dict.fromkeys(plan["reused"])
            report = {}
            study._warn_gpu_reuse(report, self.partition, self.ref, (k for k in plan["goals"] if k in plan["available"]))
            self._warn(report)

        def spoilt(name, why):
            self.unfit[name] = why
            self._say(f"FAILED {name}: {why}")

        self.waiting_for = study.batches.waiting_for(held.keys() & self.wanted) if held else set()
        work = study._new_work(
            self.aim, known, told=told, spoilt=spoilt, pending=held, supplies_needed=self.waiting_for,
            fits=lambda task: size([task]))
        work.plan["following"] = True
        for name, twin in work.waits.items():
            self._say(f"{name} waits for {twin}, which does the same work")
        given_up = {name for name, *_ in self._given_up()}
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
            engine.check_fit(commands.tasks, capacity)
            study.batches.require_startable(pool, commands)
            return study._extend(root, parts, plan, commands, {})
        except Error:
            return None  # It closed, is ending or is too small.

    def _given_up(self):
        """Commands during which too many allocations ended."""
        return [one for one in self.lost.values() if len(one[-1]) >= TRIES]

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
            if pool in self.mine:
                self._stop(pool)
            elif not report["running"]:
                self._cut(pool, report)

    def _stop(self, pool):
        self.stopped = f"Pool {pool} was cancelled. Start praxic follow again to continue"

    def _cut(self, pool, report):
        """Remember what somebody cancelled. It ends us only if the next plan would start the same work again."""
        for part, manifest, results in self._left(report):
            for name in manifest["tasks"].keys() & set(part["unfinished"]):
                self.cut.hold(name, manifest["tasks"][name], results)
                self.cut_in[name] = pool

    def _left(self, report):
        """(report, manifest, results) of each batch that an ended pool did not finish."""
        for part in (report, *report.get("additions", {}).values()):
            if part["unfinished"]:
                folder = self.study.root / report["archive"] / part.get("directory", ".")
                manifest = engine.load(folder)
                yield part, manifest, engine.results(folder, manifest)

    def _ended(self, pool, report):
        """Remember what an allocation did not finish.

        Only a command that it was running counts, or one could give up on
        steps that never had a turn. If it neither ran nor finished anything, all count.
        """
        parts = [report, *report.get("additions", {}).values()]
        begun = [name for part in parts for name in part.get("interrupted", ())]
        progress = any(state != "unfinished" for part in parts for state in part["operations"].values())
        if pool in self.limited and not begun and not progress:
            # Another pool like this one would not start them either.
            raise _Fatal from Error(f"{self.limited[pool]}. The jobs that Slurm did accept cannot run "
                                    + ", ".join(name for part in parts for name in part["unfinished"]))
        for part, manifest, results in self._left(report):
            limits = failures.requests(manifest)
            for name in part.get("interrupted", ()) if begun or progress else part["unfinished"]:
                if not (task := manifest["tasks"].get(name)):
                    continue
                inputs = failures.inputs(task, results)  # what it really got, also for those that share it
                for i, resources in enumerate(limits[name]):
                    one = self.lost.setdefault(dumps([task["recipe"], resources, inputs]),
                                               (name, task["recipe"], resources, inputs, set()))
                    one[-1].add(pool)
                    if i == 0:
                        self._say(f"Pool {pool} ended before {name} did (allocation {len(one[-1])} of {TRIES})")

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
        given_up = {name for name, *_ in self._given_up()}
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

        for keys in self.interruptions.values():
            for batch, operation, _ in sorted(keys):
                report.setdefault("earlier_interruptions", {}).setdefault(batch, []).append(operation)

        if waits := {name: wait for part in parts for name, wait in part.get("awaits", {}).items()}:
            report["awaits"] = waits

        def add(check, missed):
            def lacking(names):
                return [name for name in names if (op := study.records.ops.get(name))
                        and not missed.isdisjoint(op["outputs"].values())]

            failed = {**check.get("failures", {}), **{name: {"error": why} for name, why in self.unfit.items()}}
            report["failed"] = {name: failed[name] for name in lacking(failed)}
            # Equal work can fail outside the graph above the targets.
            causes = {self.fails[name] for name in lacking(self.fails)} - report["failed"].keys() - given_up
            if causes:
                latest = study.batches.state.failures()
                for name in sorted(causes):
                    op = study.records.ops.get(name)
                    if op and "error" in (entry := latest.get(name, {})):
                        failure = failures.describe(study.home, entry, command=True)
                        report["failed"][name] = {"results": list(op["outputs"].values()), **failure}
            report["unfinished"] = lacking(sorted(lost))
            report["blocked"] = [name for name in lacking(dict.fromkeys([*check.get("blocked", {}), *self.fails]))
                                 if name not in report["failed"] and name not in lost]

        result = study._conclude(self.aim, report, add)
        # A collected pool can also have failed work outside the requested targets.
        # Keep the verdict about those targets, but show every failure we acknowledge.
        for pool, collected in self.reports.items():
            for batch, operation, state in sorted(problems_of(pool, collected)):
                if operation in result.get(state, ()):
                    continue
                if state == "unfinished" and operation in result["ran"]:
                    continue
                part = collected if batch == pool else collected.get("additions", {}).get(batch, {})
                why = part.get("failed", {}).get(operation, {}).get("error") or part.get("not_followed", {}).get(operation)
                why = why or collected.get("stopped")
                detail = f": {why}" if why else ""
                result.setdefault("warnings", []).append(f"{operation} {state} in batch {batch}{detail}. "
                                                         f"See praxic collect {pool}")
        return {**result, "succeeded": result["succeeded"] and not self.stopped}
