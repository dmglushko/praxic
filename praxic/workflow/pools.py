"""One decision per published worker slot, for readers, controllers and peers."""

import os
import platform
import secrets
from collections import defaultdict
from typing import NamedTuple

from ..store import Error
from . import engine, slurm
from .state import Record

DISPUTES = "disputes"  # among the outcomes of a pool, next to its slots


def with_disputes(outcomes, disputes):
    """How the database and the workers get to know both."""
    rest = {slot: state for slot, state in outcomes.items() if slot != DISPUTES}
    return {**rest, DISPUTES: disputes} if disputes else rest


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
        self.record = record
        self.departed = departed
        self.confirmed = confirmed
        self.problem = None
        self.unchecked = None  # why the queue could not be read
        self.runner = ""
        self.jobs = {}
        self.outcomes = {}
        self.changes = {}  # what a poll found out about the submission
        self.workers = defaultdict(list)
        self.owner = manifest.get("owner")
        self.sizes = manifest.get("capacities", ())
        self.ids = list(record.jobs or ())
        self.known = record.jobs is not None
        self.request = record.request or {}
        self.saved = {slot: state for slot, state in record.outcomes.items() if slot != DISPUTES}
        self.disputes = record.outcomes.get(DISPUTES, {})  # {job: its other name}, see slurm.Scheduler
        self.submitting = submitting(record)
        self.pending = None
        if self.request and "refused" not in self.request and self.request["slot"] == len(self.ids):
            self.pending = slurm.job_name(batch, len(self.ids))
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
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.problem = f"cannot read workers ({exc})"
        self.conflicts = {
            i: f"Pool {batch.name} has multiple workers registered for single-use Slurm slot {i + 1}. "
               "Resource limits may have been exceeded. Check the worker logs before using timings."
            for i in range(len(self.sizes))
            if len(self.workers[i]) > 1
        }

    def _processes(self, i, collecting):
        """A process exit is final only when the slot cannot be reused."""
        here = present = gone = False
        left = None
        for info in self.workers[i]:
            if info.get("left") is True:
                left = info.get("reason", "ended")
                continue
            if info.get("host") != platform.node():
                present = True
                continue
            try:
                alive = engine._running(info)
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

    def _job(self, i, job, scheduler):
        """A missing ID is a gap unless submission positively stopped before that slot."""
        name, queued = slurm.job_name(self.batch, i), None
        if job in self.disputes:
            scheduler = None  # it knows some job with this number, but nothing about ours
        if scheduler:
            for match in [job] if job else scheduler.names.get(name, ()):
                if match in self.disputes:
                    continue  # another slot may be looking for its job by name
                live = scheduler.live.get(match, {})
                queued = queued or next(iter(live.values()), None)
                if job or scheduler.labels[match] == {name}:
                    self.jobs.update(live)  # these can be cancelled
        if job:
            state = scheduler.outcomes.get(job) if scheduler else None
            if state and state.partition(" ")[0] not in slurm.ENDED:
                self.jobs[job] = state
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
        # Every request is recorded before its sbatch call, so this one was never made.
        if i == self.request.get("slot") and "refused" in self.request:
            return queued, "refused " + self.request["reason"], None
        return queued, "not submitted", None

    def recover(self, scheduler):
        """Look for the number of a job whose reply was lost."""
        if self.pending and not self.problem and not scheduler.error and not self.elsewhere:
            job = scheduler.recover(self.batch, self.pending, confirm=self.confirmed)
            if job and job not in self.ids:
                self.ids.append(job)
                self.changes["jobs"] = self.ids
                self.pending = None

    def resolve(self, scheduler=None, *, collecting=False):
        if scheduler:
            self.disputes = scheduler.disputes(self.batch, self.ids, self.disputes)
            if scheduler.error:
                self.problem = self.unchecked = scheduler.error
        self.slots = []
        self.left = set()  # those whose worker is certainly done, although its job may be unclear
        remembered = {}
        count = len(self.sizes) or 1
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
            if processes["left"] or processes["gone"]:  # a slot starts once, and this worker is done
                if not self.known:
                    unknown = None
                if not processes["here"] and not self.problem:
                    self.left.add(i)
            decision = _decide(**processes, queued=queued, terminal=terminal, confirmed=self.confirmed,
                               accounting=self.jobs.get(job),
                               polled=scheduler is not None,
                               unknown=self.problem or unknown, departed=i in self.departed)
            self.slots.append(decision)
            if job and decision.lifetime == "ended":
                self.jobs.pop(job, None)
                if terminal:
                    self.outcomes[job] = remembered[str(i)] = terminal
        if self.submitting:
            self.pending = None
        if self.confirmed and self.running:
            raise Error(f"Batch {self.batch.name} still has active or unconfirmed jobs.{self.runner}")
        if scheduler and not self.problem and remembered != self.saved and not self.unknown:
            self.changes["outcomes"] = with_disputes(remembered, self.disputes)
        return self

    @property
    def rows(self):
        return [dict(size, job=self.ids[i] if i < len(self.ids) else None,
                     lifetime=slot.lifetime, state=slot.state)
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
        others = "".join(
            f"Slurm now calls job {self.ids[i]} {other!r}, not {slurm.job_name(self.batch, i)!r}. Its number was "
            "reused or someone renamed it, so Praxic neither cancels it nor relies on its state. "
            for i, slot in enumerate(self.slots) if slot.lifetime == "unknown"
            and i < len(self.ids) and (other := self.disputes.get(self.ids[i])) is not None)
        check = "Check squeue and sacct for jobs still working" if not self.owner else "Check the launcher and runner"
        return (f"Worker status unknown for pool {self.batch.name}: {', '.join(issues)}. "
                f"{others}{check} and retry when files are visible. Only after verifying all work has stopped, "
                f"use praxic collect {self.batch.name} --confirm-ended")

    @property
    def reachable(self):
        """The jobs that can be cancelled by number, even if the queue does not answer."""
        return [job for job in self.ids if job not in self.disputes]

    def require_known(self):
        if issue := self.unknown:
            raise Error(issue)


_SUBMISSIONS = set()  # of this process


def submitter():
    """Who calls sbatch for a pool. ``done`` says that this submission is over."""
    process = {**engine._identity(), "id": secrets.token_hex(8)}
    _SUBMISSIONS.add(process["id"])
    return process, lambda: _SUBMISSIONS.discard(process["id"])


def submitting(record):
    """Whether a process here still calls sbatch. Once it stops, nobody else continues for it."""
    process = record.submitter
    if not process or process["host"] != platform.node():
        return False
    if process["pid"] == os.getpid() and engine._running(process):
        return process["id"] in _SUBMISSIONS  # we may have failed to take our name out of the database
    return engine._running(process) is not False


def check_numbers(queue, state, batch, ids, record, *, confirmed):
    """Save which numbers are disputed before anything can fail, and then refuse to confirm over active work."""
    live = None
    if confirmed:
        try:
            queue.refuse_live(batch, ids)
        except Error as exc:
            live = exc
    outcomes = with_disputes(record.outcomes, queue.disputes(batch, ids, record.outcomes.get(DISPUTES, {})))
    if outcomes != record.outcomes:
        state.update(batch.name, outcomes=outcomes)
    if live:
        raise live


def poll(pools, state, *, collecting=False):
    """Check all selected jobs before importing or moving any batch."""
    scheduled = {p for p in pools if not p.owner and not p.submitting
                 and (p.problem or p.ids or p.pending or not p.known)}
    queue = slurm.Scheduler(j for p in scheduled for j in p.ids) if scheduled else None
    for pool in scheduled:  # the answer for one pool can contradict what we know about another
        pool.recover(queue)
    # A failed poll can still reveal a conflict for every pool. Confirmation
    # always names a single pool, so only then can check_numbers itself refuse.
    for pool in scheduled:
        check_numbers(queue, state, pool.batch, pool.ids, pool.record, confirmed=pool.confirmed)
    for pool in pools:
        pool.resolve(queue if pool in scheduled else None, collecting=collecting)
        if pool.changes:
            state.update(pool.batch.name, **pool.changes)
        if pool.known and pool.sizes and not (pool.submitting or pool.elsewhere or pool.problem):
            slurm.announce(pool.batch, pool.ids, pool.request,
                           pool.changes.get("outcomes", with_disputes(pool.saved, pool.disputes)))
        if pool.problem and not pool.confirmed:
            raise Error(pool.unknown or pool.problem)
