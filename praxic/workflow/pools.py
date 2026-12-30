"""One decision per published worker slot, for readers, controllers and peers."""

import json
import platform
from collections import defaultdict
from typing import NamedTuple

from ..store import Error
from . import engine, slurm


class Slot(NamedTuple):
    lifetime: str
    state: str
    eligible: bool = False


def _decide(*, here, beating, queued, accounting, terminal, left, gone, confirmed, unchecked, unknown, present, departed, polled):
    """Live processes and queue entries veto even explicit confirmation.

    Finishing a command, closing admission and losing sight of a worker
    say nothing about whether it can still access the pool.
    """
    if unknown and not confirmed:
        return Slot("unknown", unknown)
    if beating and not (queued or terminal):
        return Slot("alive", "working")  # Seen within a lease, so confirming now would be a mistake.
    if here or queued:
        if departed:
            return Slot("alive", "departed")
        if here:
            return Slot("alive", "working", True)
        if left or gone:
            return Slot("alive", left or "worker exited")
        return Slot("alive", "working" if present else queued, True)
    if confirmed and not (accounting and unchecked):
        # Accounting can be stale, so it only counts when the queue cannot answer.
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
    """Read each piece of evidence once. A queue poll is optional for read-only status."""

    def __init__(self, batch, manifest, departed=(), *, submitting=False, capacities=None, confirmed=False):
        self.batch = batch
        self.departed = departed
        self.submitting = submitting
        self.confirmed = confirmed
        self.problem = None
        self.unchecked = None  # why the queue could not be read
        self.runner = ""
        self.ids = []
        self.jobs = {}
        self.outcomes = {}
        self.pending = None
        self.intent = self.refused = self.saved = {}
        self.workers = defaultdict(list)
        self.owner = None
        self.sizes = capacities
        if capacities is None:
            try:
                self.owner = engine._owner(batch, manifest)
            except engine.UnknownOwner:
                if not confirmed:
                    raise
                self.owner = {}
            if self.owner is None:
                self.sizes = self._read("capacity.json", list)
                required = {"kind", "minutes", "partition", *engine.DIMENSIONS}
                if not self.sizes or not all(isinstance(size, dict) and required <= size.keys()
                                             and all(type(size[k]) is int for k in required - {"partition"})
                                             for size in self.sizes):
                    self.problem = "missing or invalid capacity.json"
                    self.sizes = []
        if self.owner is None:
            ids = self._read("jobs.json", list)
            if (all(isinstance(j, str) and j.isascii() and j.isdigit() for j in ids)
                    and len(ids) == len(set(ids)) and len(ids) <= len(self.sizes)):
                self.ids = ids
            else:
                self.problem = self.problem or "invalid jobs.json"
                self.ids = [j for j in ids if isinstance(j, str) and j.isdigit()]
            self.intent = self._read("submitting.json", dict)
            self.refused = self._read("refused.json", dict)
            self.saved = self._read("ended.json", dict)
            for request in (self.intent, self.refused):
                if request and (type(request.get("slot")) is not int or not 0 <= request["slot"] < len(self.sizes)):
                    self.problem = "invalid submission record"
            if self.refused and (not isinstance(self.refused.get("reason"), str)
                                 or self.refused.get("slot") != len(self.ids)):
                self.problem = "invalid refusal or incomplete jobs.json"
            if self.intent and self.intent.get("slot") == len(self.ids):
                self.pending = slurm.job_name(batch, len(self.ids))
        try:
            for path, info in engine._registrations(batch):
                if path.name == "launcher":
                    continue
                if info.get("left") is True and (info.get("id") != path.name or not info.get("host")
                                                 or not isinstance(info.get("reason", ""), str)):
                    continue  # An unidentifiable exit proves nothing about this slot.
                slot = info.get("slot", 0)
                if type(slot) is not int or not 0 <= slot < (len(self.sizes or ()) or 1):
                    self.problem = "invalid worker slot"
                    slot = 0  # still check for a live local process before recovery
                self.workers[slot].append(info)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.problem = f"cannot read workers ({exc})"
        self.conflicts = {
            i: f"Pool {batch.name} has multiple workers registered for single-use Slurm slot {i + 1}. "
               "Resource limits may have been exceeded. Check the worker logs before using timings."
            for i in range(len(self.sizes or ()))
            if len(self.workers[i]) > 1
        }

    def _read(self, name, kind):
        try:
            value = json.loads((self.batch / name).read_text())
            if isinstance(value, kind):
                return value
        except FileNotFoundError:
            return kind()
        except (OSError, ValueError):
            pass
        self.problem = f"unreadable {name}"
        return kind()

    def _processes(self, i, collecting):
        """A process exit is final only when the slot cannot be reused."""
        here = present = gone = beating = False
        left = None
        for info in self.workers[i]:
            if info.get("left") is True:
                left = info.get("reason", "ended")
                continue
            if info.get("host") != platform.node():
                present = True
                if self.confirmed and engine.beating(self.batch, info):
                    beating = True
                    self.runner = f" A worker on {info['host']} reported within the last {engine.LEASE} s."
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
        if present or (self.owner is None and i in self.conflicts):
            left, gone = None, False
        return dict(here=here, present=present, beating=beating, left=left, gone=gone)

    def _job(self, i, job, scheduler):
        """A missing ID is a gap unless submission positively stopped before that slot."""
        live = {}
        if scheduler:
            if job:
                live = scheduler.live.get(job, {})
            else:
                # A known live job by name must also veto --confirm-ended.
                for match in scheduler.names.get(slurm.job_name(self.batch, i), ()):
                    live.update(scheduler.live.get(match, {}))
        self.jobs.update(live)
        queued = next(iter(live.values()), None)
        if job:
            state = scheduler.outcomes.get(job) if scheduler else None
            if state and state.partition(" ")[0] not in slurm.ENDED:
                self.jobs[job] = state
                return queued, None, None
            terminal = state or (self.saved.get(str(i)) if i not in self.conflicts else None)
            if isinstance(terminal, str) and terminal.partition(" ")[0] in slurm.ENDED:
                return queued, terminal, None
            return queued, None, None
        if self.submitting:
            return queued, None, "submitting"
        if self.refused and not self.problem and i >= self.refused["slot"]:
            reason = "refused " + self.refused.get("reason", "") if i == self.refused["slot"] else "not submitted"
            return queued, reason, None
        if self.pending:
            return queued, None, "unconfirmed" if i == len(self.ids) else "unknown job ID"
        self.problem = self.problem or "missing job ID in jobs.json"
        return queued, None, self.problem

    def resolve(self, scheduler=None, *, write=False, collecting=False):
        recover = scheduler and self.pending and write and not self.problem
        if scheduler and scheduler.error:
            self.problem = self.unchecked = scheduler.error
        if recover and (self.confirmed or not self.unchecked):
            job = scheduler.recover(self.batch, self.pending, confirm=self.confirmed)
            if job and job not in self.ids:
                self.ids.append(job)
                # A stale prefix must never overwrite IDs of later slots.
                if len(self.ids) == len(self.sizes):
                    engine.save(self.batch / "jobs.json", self.ids)
                self.pending = None
        self.slots = []
        remembered = {}
        # Even with an unreadable capacity file, check every visible ID and
        # process before allowing explicit recovery.
        count = max(1, len(self.ids), len(self.sizes or ()))
        if self.owner is not None:
            ended = (self.batch / "ended").exists()
            if self.owner and not ended:
                self.workers[0].append(self.owner)
        for i in range(count):
            job = self.ids[i] if i < len(self.ids) else None
            if self.owner is None:
                queued, terminal, unknown = self._job(i, job, scheduler)
            else:
                queued, terminal, unknown = None, "launcher ended" if ended else None, None
            processes = self._processes(i, collecting)
            decision = _decide(**processes, queued=queued, terminal=terminal, confirmed=self.confirmed,
                               unchecked=self.unchecked,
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
            why = f" {self.unchecked}, and sacct still lists {self.jobs}." if self.unchecked else ""
            raise Error(f"Batch {self.batch.name} still has active or unconfirmed jobs.{self.runner}{why}")
        if (write and not self.problem and self.sizes and remembered != self.saved and not self.unknown):
            engine.save(self.batch / "ended.json", remembered)
        return self

    @property
    def rows(self):
        return [dict(size, job=self.ids[i] if i < len(self.ids) else None,
                     lifetime=slot.lifetime, state=slot.state)
                for i, (size, slot) in enumerate(zip(self.sizes or (), self.slots))]

    @property
    def running(self):
        return self.submitting or any(slot.lifetime != "ended" for slot in self.slots)

    @property
    def unknown(self):
        issues = [f"slot {i + 1} (job {self.ids[i] if i < len(self.ids) else '?'}, {slot.state})"
                  for i, slot in enumerate(self.slots) if slot.lifetime == "unknown"]
        if not issues or self.submitting:
            return None
        check = "Check squeue and sacct for jobs still working" if self.owner is None else "Check the launcher and runner"
        return (f"Worker status unknown for pool {self.batch.name}: {', '.join(issues)}. "
                f"{check} and retry when files are visible. Only after verifying all work has stopped, "
                f"use praxic collect {self.batch.name} --confirm-ended")

    def require_known(self):
        if issue := self.unknown:
            raise Error(issue)


def poll(pools, *, collecting=False):
    """Check all selected jobs before importing or moving any batch."""
    scheduled = {p for p in pools if p.owner is None and not p.submitting
                 and (p.problem or p.refused.get("slot") != 0)}
    queue = slurm.Scheduler(j for p in scheduled for j in p.ids) if scheduled else None
    for pool in pools:
        pool.resolve(queue if pool in scheduled else None, write=pool in scheduled, collecting=collecting)
        if pool.problem and not pool.confirmed:
            raise Error(pool.unknown or pool.problem)
