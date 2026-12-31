"""One decision per published worker slot, for readers, controllers and peers."""

import os
import secrets
from collections import defaultdict
from typing import NamedTuple

from .. import machine
from ..store import Error
from . import engine, machines, slurm, submission
from .state import Record


class Slot(NamedTuple):
    lifetime: str
    state: str
    eligible: bool = False


def _decide(*, here, queued, accounting, terminal, left, gone, confirmed, unknown, present, departed, polled):
    """Live processes and queue entries veto even explicit confirmation.

    Finishing a command, closing admission and losing sight of a worker
    say nothing about whether it can still access the pool.
    """
    if unknown and not confirmed:
        return Slot("unknown", unknown)
    if here or queued:
        if departed:
            return Slot("alive", "departed")
        if here:
            return Slot("alive", "working", True)
        if left or gone:
            return Slot("alive", left or "worker exited")
        return Slot("alive", "working" if present else queued, True)
    if confirmed:
        return Slot("ended", terminal or left or "confirmed ended")
    if accounting:
        # A nonterminal sacct reply vetoes archival, even after a sign-off.
        # It can lag, so it cannot establish capacity for new work.
        return Slot("alive", f"sacct {accounting}")
    if terminal or left or gone:
        detail = left or terminal or "worker exited"
        if left and terminal:
            detail += f" ({terminal})"
        return Slot("ended", "departed" if departed else detail)
    if polled:
        return Slot("unknown", "no confirmed job state")
    return Slot("unknown", "working" if present else "awaiting worker")


class Pool:
    """Read each piece of evidence once. A queue poll is optional for read-only status.

    ``record`` is what the database says about the submission. Workers have
    only what the submitter announced to them.
    """

    def __init__(self, batch, manifest, departed=(), record=None, *, confirmed=False):
        record = record or Record()
        self.batch = batch
        self.departed = departed
        self.confirmed = confirmed
        self.problem = None
        self.unchecked = None  # why the queue could not be read
        self.runner = ""
        self.jobs = {}
        self.cancellable = {}  # ticket or component -> expected request name
        self.other_tickets = set()
        self.exit_warnings = {}
        self.heartbeats = defaultdict(list)
        self.outcomes = {}
        self.changes = {}  # what a poll found out about the submission
        self.workers = defaultdict(list)
        self.owner = manifest.get("owner")
        self.sizes = manifest.get("capacities", ())
        self.machine = record.machine or manifest.get("machine")
        self.external = self.machine is not None and self.machine["name"] != "slurm"
        self.ids = list(record.jobs or ())
        self.known = record.jobs is not None
        self.request = record.request or {}
        self.cluster = record.cluster
        self.saved = record.outcomes
        self.disputes = self.saved.get("disputes", {})
        self.submitting = submitting(record, batch)
        self.pending = None
        if self.request and "refused" not in self.request and self.request["slot"] == len(self.ids):
            self.pending = machines.job_name(batch, len(self.ids))
        # We cannot see if a submitter on another host is still there. Its known jobs are as good as any.
        self.elsewhere = record.submitter and not self.submitting and record.submitter["host"]
        try:
            for path, info in engine._registrations(batch):
                if info.get("left") is True and (info.get("id") != path.name or not info.get("host")
                                                 or not isinstance(info.get("reason", ""), str)):
                    continue  # An unidentifiable exit proves nothing about this slot.
                slot = info.get("slot", 0)
                if type(slot) is not int or not 0 <= slot < (len(self.sizes) or 1):
                    self.problem = "invalid worker slot"
                    slot = 0  # still check for a live local process before recovery
                self.workers[slot].append(info)
                if not machine.here(info, batch) and not info.get("left") and "beat" in info:
                    self.heartbeats[slot].append(path)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.problem = f"cannot read workers ({exc})"
        self.prevented = {i for i in range(len(self.sizes))
                          if not self.workers[i] and engine.start_prevented(batch, i)}
        self.conflicts = {
            i: f"Pool {batch.name} has multiple workers registered for single-use slot {i + 1}. "
               "Resource limits may have been exceeded. Check the worker logs before using timings."
            for i in range(len(self.sizes))
            if len(self.workers[i]) > 1
        }

    @property
    def needs_queue(self):
        # A crash can leave an interrupted request with a closed start marker.
        # Later slots without a request could never have been submitted.
        possible = len(self.ids) + bool(self.pending) if self.known else len(self.sizes)
        return any(i not in self.prevented for i in range(possible))

    @property
    def requests(self):
        if not self.known:
            return {machines.job_name(self.batch, i): None for i in range(len(self.sizes))}
        return machines.requests(self.batch, self.ids, self.pending)

    def _processes(self, i, collecting):
        """A process exit is final only when the slot cannot be reused."""
        here = present = gone = False
        left = None
        for info in self.workers[i]:
            if info.get("left") is True:
                left = info.get("reason", "ended")
                continue
            if not machine.here(info, self.batch):
                present = True
                continue
            try:
                # A launcher that goes on after it said that this run ended is no worker any more.
                alive = not self._ended(info) and engine._running(info)
                if alive is False and "runner" in info:
                    runner = info["runner"]
                    if collecting and engine._running(runner):
                        engine._wait_for_cleanup(runner["pid"])
                    alive = engine._running(runner)
                    if alive:
                        self.runner = f" Command runner PID {runner['pid']} on {info['host']} is still active."
            except (OSError, KeyError, TypeError, ValueError, IndexError):
                alive = None
            if alive is None:
                self.problem = "cannot verify worker process"
            elif alive:
                here = True
            else:
                gone = True
        if present or i in self.conflicts:
            left, gone = None, False
        return dict(here=here, present=present, left=left, gone=gone)

    def _ended(self, worker):
        return (self.owner and all(worker.get(k) == self.owner.get(k) for k in ("host", "pid", "start_ticks"))
                and (self.batch / "ended").exists())

    def _job(self, i, job, scheduler):
        """A missing ID is a gap unless submission positively stopped before that slot."""
        live = {}
        if scheduler:
            name = machines.job_name(self.batch, i)
            if job in self.disputes:
                label = self.machine["name"] if self.external else "Slurm"
                issue = (f"conflicting ownership of job {job}. {label} now calls job {job} {self.disputes[job]!r}, "
                         f"not {name!r}. Its number was reused for another job or someone renamed it. "
                         "Praxic neither cancels it nor relies on its state")
                if self.unchecked:
                    self.problem = self.unchecked = f"{self.unchecked}. {issue}"
                elif self.confirmed:
                    self.exit_warnings[i] = f"Used your confirmation for slot {i + 1} due to {issue}"
                return None, None, issue
            if job:
                if job in self.other_tickets or scheduler.conflicts(name, job):
                    return None, None, f"conflicting ownership of job {job}"
                live = scheduler.live.get(job, {})
                self.cancellable.update(dict.fromkeys(live, name))
                if scheduler.error and scheduler.cancel_by_receipt:
                    # Even during a queue outage Slurm accepts a job's original receipt.
                    self.cancellable[job] = name
            else:
                # All matches veto confirmation. Only an unambiguous one can be stopped.
                matches = scheduler.names.get(name, ())
                candidates = [m for m in matches if scheduler.labels[m] == {name}]
                for match in candidates:
                    live.update(scheduler.live.get(match, {}))
                    if len(candidates) == 1 and match not in self.other_tickets and match not in self.ids:
                        self.cancellable.update(dict.fromkeys(scheduler.live.get(match, {}), name))
                if not candidates and any(name in labels and len(labels) > 1 for labels in scheduler.labels.values()):
                    return None, None, f"unconfirmed. Another name for {name} may belong to another job"
        self.jobs.update(live)
        queued = next(iter(live.values()), None)
        if job in self.disputes:
            return None, None, "disputed job ID"
        if job:
            state = scheduler.outcomes.get(job) if scheduler else None
            if scheduler and job in scheduler.accounting:
                self.jobs[job] = scheduler.accounting[job]
                self.cancellable[job] = name
                return queued, None, None
            return queued, state or (self.saved.get(str(i)) if i not in self.conflicts else None), None
        if self.submitting:
            return queued, None, "submitting"
        if not self.known:
            return queued, None, "unknown job ID"
        if self.elsewhere:
            return queued, None, f"{self.elsewhere} may still be submitting"
        if self.pending and i == len(self.ids):
            return queued, None, "unconfirmed"
        # Every request is recorded before contacting the machine, so this one was never made.
        if i == self.request.get("slot") and "refused" in self.request:
            return queued, "refused " + self.request["reason"], None
        return queued, "not submitted", None

    def _terminal_issue(self, slot, job, terminal, recording, before):
        """Check a terminal report when the worker did not report its own exit."""
        if any(engine._fresh(path) for path in self.heartbeats[slot]):
            return f"recent worker heartbeat conflicts with {terminal}. After a kill, wait {engine.LEASE} seconds"
        if self.confirmed:
            return None
        if not self.workers[slot]:
            marker = self.batch / f"started-{slot}"
            if recording:
                # Even add and cancel save outcomes that later readers rely on.
                try:
                    before()
                    if engine.prevent_start(self.batch, slot):
                        return None
                except OSError as exc:
                    return f"cannot prevent a late worker start ({exc})"
                if not marker.is_dir():
                    return "cannot verify who claimed the worker slot"
                if engine._fresh(marker):
                    return f"worker just claimed slot despite {terminal}"
            elif not marker.is_dir():
                return None
        self.exit_warnings[slot] = (
            f"Pool {self.batch.name}, slot {slot + 1} has no verified worker exit. "
            f"Relying on {self.machine['name']} job {job} reporting {terminal}. "
            "Check the job before retrying unfinished work.")

    @property
    def doubts(self):
        return list(self.exit_warnings.values())

    def resolve(self, scheduler=None, *, recording=False, collecting=False, before=lambda: None):
        if scheduler and self.confirmed:
            scheduler.refuse_live(self.batch, self.requests)
        if scheduler and scheduler.error:
            self.problem = self.unchecked = scheduler.error
        if recording and scheduler and self.pending and not self.problem and not self.elsewhere:
            job = scheduler.recovered.get(self.pending)
            if (job and job not in self.ids and job not in self.other_tickets
                    and not scheduler.conflicts(self.pending, job)):
                self.ids.append(job)
                self.changes["jobs"] = self.ids
                self.pending = None
        remembered = {"disputes": self.saved["disputes"]} if "disputes" in self.saved else {}
        count = len(self.sizes) or 1
        self.left = set()
        self.slots = [Slot("unknown", "not checked")] * count
        if self.owner:
            ended = (self.batch / "ended").exists()
            if not ended:
                self.workers[0].append(self.owner)
        for i in range(count):
            job = self.ids[i] if i < len(self.ids) else None
            if not self.owner:
                queued, terminal, unknown = self._job(i, job, scheduler)
            else:
                queued, terminal, unknown = None, "launcher ended" if ended else None, None
            processes = self._processes(i, collecting)
            if processes["left"] or processes["gone"]:
                if not self.known or job in self.disputes:
                    unknown = None
                if not processes["here"] and not self.problem:
                    self.left.add(i)
            if i in self.prevented:
                # A live allocation cannot run the worker after losing the start race.
                decision = Slot("ended", terminal or "start prevented")
            else:
                if (job and terminal and not (queued or self.problem or unknown or self.jobs.get(job)
                                              or processes["here"] or processes["left"] or processes["gone"])):
                    unknown = self._terminal_issue(i, job, terminal, recording, before)
                decision = _decide(**processes, queued=queued, terminal=terminal, confirmed=self.confirmed,
                                   accounting=self.jobs.get(job), polled=scheduler is not None,
                                   unknown=self.problem or unknown, departed=i in self.departed)
            self.slots[i] = decision
            if job and decision.lifetime == "ended":
                self.jobs.pop(job, None)
                if terminal:
                    self.outcomes[job] = remembered[str(i)] = terminal
        if self.submitting:
            self.pending = None
        if self.confirmed and self.running:
            raise Error(f"Batch {self.batch.name} still has active or unconfirmed jobs.{self.runner}")
        if scheduler and not self.problem and remembered != self.saved and not self.unknown:
            self.changes["outcomes"] = remembered
        return self

    @property
    def rows(self):
        return [dict(size, job=self.ids[i] if i < len(self.ids) else None,
                     lifetime=slot.lifetime, state=slot.state, eligible=slot.eligible,
                     **({"exit_warning": self.exit_warnings[i]} if i in self.exit_warnings else {}))
                for i, (size, slot) in enumerate(zip(self.sizes, self.slots))]

    @property
    def running(self):
        return self.submitting or any(slot.lifetime != "ended" for slot in self.slots)

    @property
    def unknown(self):
        issues = [f"slot {i + 1} (job {self.ids[i] if i < len(self.ids) else '?'}, {slot.state})"
                  for i, slot in enumerate(self.slots) if slot.lifetime == "unknown"]
        if not issues or self.submitting:
            return None
        check = "Check squeue and sacct for jobs still working" if not self.owner else "Check the launcher and runner"
        if self.external:
            check = f"Check jobs on {self.machine['name']}"
        return (f"Worker status unknown for pool {self.batch.name}: {', '.join(issues)}. "
                f"{check} and retry when files are visible. Only after verifying all work has stopped, "
                f"use praxic collect {self.batch.name} --confirm-ended")

    def require_known(self):
        if issue := self.unknown:
            raise Error(issue)


_SUBMISSIONS = set()  # of this process


def submitter(place):
    """Who calls sbatch for a pool. ``done`` says that this submission is over."""
    process = {**engine._identity(place), "id": secrets.token_hex(8)}
    _SUBMISSIONS.add(process["id"])
    return process, lambda: _SUBMISSIONS.discard(process["id"])


def submitting(record, place):
    """Whether a process here still calls sbatch. Once it stops, nobody else continues for it."""
    process = record.submitter
    if not process or not machine.here(process, place) or (place / "ended").exists():
        return False
    if process["pid"] == os.getpid() and engine._running(process):
        return process["id"] in _SUBMISSIONS  # we may have failed to take our name out of the database
    return engine._running(process) is not False


class Observations:
    """A preliminary poll can save a second query. Its conflicts count even if the group changes."""

    def __init__(self):
        self.replies = {}
        self.conflicts = {}

    def clear(self):
        self.replies.clear()
        self.conflicts.clear()

    def remember(self, pool, queue):
        if conflicts := queue.disputes(pool.requests, {}):
            self.conflicts[pool.batch] = pool.machine, conflicts

    def save(self, state):
        """Only add evidence here. Clearing it and updating worker receipts need the claim."""
        if not self.conflicts:
            return

        def record_conflicts():
            records = state.active()
            for batch, (ref, conflicts) in self.conflicts.items():
                record = records.get(batch.name)
                if not record or record.machine != ref or not record.jobs:
                    continue
                disputes = record.outcomes.get("disputes", {})
                new = {job: conflicts[job] for job in record.jobs if job in conflicts and job not in disputes}
                if new:
                    state.update(batch.name, outcomes={**record.outcomes, "disputes": disputes | new})

        state.records.repeat(record_conflicts, state.edit)
        # Another collector can identify the job again before we obtain the claim.
        # An earlier conflict is no longer a safe answer even if the disputed set is empty again.
        self.clear()


def poll(pools, state, *, collecting=False, independent=False, asked=None):
    """Check all selected jobs before importing or moving any batch."""
    for pool in pools:
        if pool.cluster and pool.cluster != slurm.cluster():
            pool.problem = pool.unchecked = f"its jobs are on the Slurm cluster {pool.cluster}"
    scheduled = {p for p in pools if not p.owner and not p.submitting and not p.unchecked
                 and (p.problem or p.needs_queue)}
    # A ticket can mean different jobs on different machines. Poll each installation once.
    queues = {}
    for group, selected in machines.grouped(scheduled):
        recover = {p.pending: (str(p.batch), p.confirmed) for p in group if p.pending and not p.elsewhere}
        check = group[0].batch if group[0].confirmed else None  # Confirmation always names one pool.
        ref = group[0].machine
        # A reply from before the claim cannot settle a dispute that someone
        # else recorded in the meantime, even when the job IDs are unchanged.
        disputes = tuple(sorted((p.batch.name, job, label) for p in group for job, label in p.disputes.items()))
        key = ref["name"], ref.get("sha256"), tuple(sorted(selected.items())), tuple(sorted(recover.items())), check, disputes
        if asked is not None and key in asked.replies:
            queue = asked.replies.pop(key)
        else:
            queue = machines.poll(ref, selected, recover=recover, check=check)
            if asked is not None and state.records.only_look:
                asked.replies[key] = queue
                for pool in group:
                    asked.remember(pool, queue)
        queues.update(dict.fromkeys(group, queue))
    records = state.active()
    # A later query can contradict an earlier receipt. Save every dispute even if one pool fails.
    for pool, queue in queues.items():
        record = records[pool.batch.name]
        if pool.disputes != record.outcomes.get("disputes", {}):
            raise Error(f"Job ownership changed during the poll of {pool.batch.name}. Try again")
        pool.saved = state.remember_disputes(pool.batch, record, pool.requests, queue)
        pool.disputes = pool.saved.get("disputes", {})
    for pool in queues:
        if pool.disputes and pool.known and pool.batch.is_dir():
            submission.announce(pool.batch, pool.ids, pool.request, pool.saved, pool.cluster,
                                before=state.records.check_fence)
    for pool in pools:
        if pool.machine:
            pool.other_tickets = submission.other_tickets(records, pool.machine, pool.batch.name)
        pool.resolve(queues.get(pool), recording=True, collecting=collecting, before=state.records.check_fence)
        if pool.changes:
            # Resolving a slot can close its start marker. Only repeat the record change,
            # checking ownership against every submission that won the race to save first.
            def check(pool=pool):
                state.check_disputes(pool.batch.name, pool.disputes)
                if jobs := pool.changes.get("jobs"):
                    if jobs[-1] in submission.other_tickets(state.active(), pool.machine, pool.batch.name):
                        raise Error(f"Duplicate job ID {jobs[-1]} on {pool.machine['name']}")

            state.update(pool.batch.name, check=check, **pool.changes)
            records[pool.batch.name] = records[pool.batch.name]._replace(**pool.changes)
        if pool.known and pool.sizes and not (pool.submitting or pool.elsewhere or pool.problem):
            submission.announce(pool.batch, pool.ids, pool.request, pool.changes.get("outcomes", pool.saved),
                                pool.cluster, before=state.records.check_fence)
        if pool.problem and not (pool.confirmed or independent):
            raise Error(pool.unknown or pool.problem)
