"""The execution engine shared by parallel local runs (`cores=N`) and pool workers (`pool.py`).

`EngineExecutor` wraps an `Executor` (normally `LocalExecutor`). A request that carries a
`TaskSlot` goes through:

1. **Admission** (2D: CPUs and memory). Waiting requests are served by EASY backfill: the first
   one (the head) starts as soon as it fits; while it waits it gets a reservation at the earliest
   time enough CPUs free up (from the estimated end times of running tasks), and later requests
   may start before it if they end before that time or use CPUs the reservation doesn't need.
   Without estimates, backfilling continues until the head has waited
   `max(backfill_age_s, 2 * its estimate)` and then stops (drain). Memory admission needs
   `W + sum(max(0, m_i - rss_i)) + m_new <= 0.80 L` (see `memory.py` for `W` and `L`), pauses at
   80 % and resumes below 72 % once 30 s have passed since the last preemption. Under a cgroup
   limit, a stage with no memory data yet starts with an exponential slow start (1, 2, 4, ...
   concurrent tasks every 2 s while `W < 0.5 L`, then +1).
2. **Placement**: best-fit CPUs inside one NUMA node (`topology.py`), pinned through a launcher
   shim (`python -I -S`: `setsid`, `oom_score_adj`, `sched_setaffinity`, then `exec`) with
   `OMP_PROC_BIND=close`, `OMP_PLACES=cores`.
3. **Monitoring**: a sampler thread (2 Hz, 10 Hz above 80 %) reads `W` and the RSS of every task
   (its session). Peaks are learned per stage (the last 32 `(input bytes, peak)` pairs: finished
   runs, siblings running for 2 s, and the cache's history of the stage). A new task takes the
   sibling closest in input size (the nearest one not larger than its own input, else the
   nearest overall): `m = 1.5 p_sib * min(max(1, b_in / b_sib), 4)`, capped at `0.75 L`, so a
   small sibling's fixed overhead can't extrapolate into an estimate that never fits.
4. **Emergency preemption** at >= 92 % on two samples (or >= 96 % on one): newest first,
   `SIGKILL` of whole sessions until `W - 0.80 L` is covered. Pass 1 skips tiny tasks, tasks with
   a `mem=` contract, escalated retries and the oldest task; pass 2 takes any task but the
   oldest. Preempted tasks requeue with backoff (30, 60, 120 s) keeping their seniority (so they
   become the protected oldest task eventually); a pass-2 kill of a task inside its `mem=`
   contract costs no strike and jumps the queue.
5. **Kernel OOM fallback**: `oom_score_adj` tiers (0 for the oldest and escalated tasks, 300 for
   `mem=` contracts, 500..1000 newest last) make the kernel pick like the engine would. A task
   killed by `SIGKILL` that the engine didn't send while `memory.events` `oom_kill` grew climbs
   the ladder: 1 learned peak (`max(m, 1.25 rss)`), 2 memory barrier (start only below 30 %,
   nothing else starts meanwhile), 3 whole worker, 4 failed (`kind=memory`).
"""

from __future__ import annotations

import dataclasses
import itertools
import os
import signal
import sys
import threading
import time
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from . import _launch_control
from .executor import ExecutionRequest, ExecutionResult, Executor, StageCancelled
from .memory import MiB, MemoryProbe
from .topology import CpuAllocator, CpuTopology, format_cpulist

__all__ = [
    "EngineExecutor",
    "EngineSettings",
    "MemoryFailure",
    "TaskHandedOff",
    "TaskReleased",
    "TaskSlot",
    "detect_gpus",
    "launcher_command",
]


def detect_gpus(environ: Mapping[str, str] | None = None) -> list[str]:
    """GPU ids this process may use: `CUDA_VISIBLE_DEVICES`, else `SLURM_STEP_GPUS` /
    `SLURM_JOB_GPUS`, else `SLURM_GPUS_ON_NODE` devices 0..n-1, else none."""
    env = os.environ if environ is None else environ
    for key in ("CUDA_VISIBLE_DEVICES", "SLURM_STEP_GPUS", "SLURM_JOB_GPUS"):
        raw = env.get(key)
        if raw is not None:
            ids = [x.strip() for x in raw.split(",") if x.strip() and x.strip() not in ("-1", "NoDevFiles")]
            return ids
    try:
        n = int(env.get("SLURM_GPUS_ON_NODE", "0"))
    except ValueError:
        n = 0
    return [str(i) for i in range(max(0, n))]

# setsid, oom_score_adj and CPU affinity, then exec: the launcher shim (no preexec_fn).
_SHIM = """\
import os, sys
adj, placement, limit = sys.argv[1:4]
command = sys.argv[4:]
if adj:
    try:
        os.setsid()
    except OSError:
        pass
    try:
        with open('/proc/self/oom_score_adj', 'w') as f:
            f.write(adj)
    except OSError:
        pass
if hasattr(os, 'sched_setaffinity'):
    if limit:
        allowed = os.sched_getaffinity(0)
        cpus = allowed.intersection(map(int, placement.split(','))) if placement else allowed
        os.sched_setaffinity(0, sorted(cpus)[:int(limit)])
    elif placement:
        try:
            os.sched_setaffinity(0, list(map(int, placement.split(','))))
        except OSError:
            pass
try:
    os.execvp(command[0], command)
except OSError as e:
    sys.stderr.write('praxic launcher: cannot execute %r: %s\\n' % (command[0], e))
    os._exit(127)
"""


def launcher_command(
    command: list[str], *, oom_score_adj: int | None, cpus: tuple[int, ...] | None,
    cpu_limit: int | None = None,
) -> list[str]:
    """Apply a placement, or cap the inherited mask for sequential and virtual slots.

    An explicit limit makes affinity errors fatal. Without an OOM tier, keep the
    original session so sequential stages still receive terminal signals.
    """
    cpu_arg = ",".join(str(c) for c in cpus) if cpus else ""
    adj = "" if oom_score_adj is None else str(int(oom_score_adj))
    limit = "" if cpu_limit is None else str(cpu_limit)
    return [sys.executable, "-I", "-S", "-c", _SHIM, adj, cpu_arg, limit, *command]


class TaskHandedOff(Exception):
    """A waiting task was handed to another pool worker (`TaskSlot.on_wait` returned True, or
    `TaskSlot.on_grant` returned False)."""


class TaskReleased(Exception):
    """A task was stopped because its worker is draining (walltime), not because it failed."""


class MemoryFailure(RuntimeError):
    """A task the kernel OOM-killed at every escalation level (`failed(kind=memory)`)."""

    kind = "memory"


@dataclass(frozen=True)
class TaskSlot:
    """What the engine needs to schedule one stage execution.

    `cpus`: cores held; `threads`: cores the task is pinned to (`cpus` if None); `exclusive`: hold
    every core; `isolate`: hold whole NUMA nodes / sockets / the node; `mem_bytes`: a declared
    `mem=` contract (never a default); `input_bytes`: summed input sizes (memory scaling);
    `seniority`: the first attempt's submission time, inherited by retries. `on_wait` runs while
    the task is queued (True: another worker took it); `on_grant` runs after cores are granted,
    before the process starts (False: another worker took it, so give the cores back)."""

    stage: str
    cpus: int = 1
    threads: int | None = None
    exclusive: bool = False
    isolate: str | None = None
    mem_bytes: int | None = None
    input_bytes: int = 0
    gpus: int = 0
    key: str | None = None
    seniority: float | None = None
    est_time_s: float | None = None
    on_wait: Callable[[], bool] | None = field(default=None, compare=False, repr=False)
    on_grant: Callable[[], bool] | None = field(default=None, compare=False, repr=False)
    on_event: Callable[[str, dict[str, Any]], None] | None = field(default=None, compare=False, repr=False)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


@dataclass(frozen=True)
class EngineSettings:
    admit_ratio: float = 0.80
    pause_ratio: float = 0.80
    resume_ratio: float = 0.72
    emergency_ratio: float = 0.92
    critical_ratio: float = 0.96
    barrier_ratio: float = 0.30
    slow_start_ratio: float = 0.50
    resume_cooldown_s: float = 30.0
    backoff_s: tuple[float, ...] = (30.0, 60.0, 120.0)
    sample_s: float = 0.5
    fast_sample_s: float = 0.1
    slow_start_s: float = 2.0
    sibling_min_runtime_s: float = 2.0
    margin: float = 1.5
    max_scale: float = 4.0  # most a learned peak is scaled up by a larger input
    learned_cap_ratio: float = 0.75  # learned estimates (not `mem=` contracts) stay below this * L
    peak_samples: int = 32  # (peak, input bytes) samples kept per stage
    tiny_bytes: int = 256 * MiB
    tiny_fraction: float = 0.02
    backfill_age_s: float = 600.0
    pin: bool = True
    preempt: bool | None = None  # None: only where the probe reads a cgroup limit
    slow_start: bool = True  # unknown stages start one at a time at first (under a cgroup limit)

    @classmethod
    def from_env(cls, **overrides: Any) -> EngineSettings:
        """Defaults, with `PRAXIC_ENGINE_<FIELD>` environment overrides (tests shorten timers)."""
        values: dict[str, Any] = {}
        for f in dataclasses.fields(cls):
            raw = os.environ.get(f"PRAXIC_ENGINE_{f.name.upper()}")
            if raw is None:
                continue
            if f.name == "backoff_s":
                values[f.name] = tuple(float(x) for x in raw.split(","))
            elif f.name in ("pin", "preempt", "slow_start"):
                values[f.name] = raw.strip().lower() in ("1", "true", "yes", "on")
            elif f.name in ("tiny_bytes", "peak_samples"):
                values[f.name] = int(raw)
            else:
                values[f.name] = _env_float(f"PRAXIC_ENGINE_{f.name.upper()}", getattr(cls, f.name))
        values.update(overrides)
        return cls(**values)


_seq = itertools.count()


@dataclass(eq=False)
class _Job:
    request: ExecutionRequest
    slot: TaskSlot
    submitted: float
    seniority: float
    seq: int = field(default_factory=lambda: next(_seq))
    level: int = 0
    attempt: int = 0
    strikes: int = 0
    boost: bool = False
    not_before: float = 0.0
    floor: int = 0  # memory floor from escalation / growth
    granted: bool = False
    held: tuple[int, ...] = ()
    pinned: tuple[int, ...] = ()
    gpu_ids: tuple[str, ...] = ()
    started: float = 0.0
    session: int | None = None
    rss: int = 0
    peak: int = 0
    estimate: int | None = None
    oom_before: int | None = None
    preempt_pass: int = 0
    within_contract: bool = False
    released: bool = False
    pinned_record: tuple[int, ...] = ()
    held_record: tuple[int, ...] = ()
    co_tenants: list[dict[str, Any]] = field(default_factory=list)


class EngineExecutor(Executor):
    """Schedules, places, launches and supervises stage executions (see the module docstring).

    Requests without a `slot` pass straight to the inner executor."""

    def __init__(
        self,
        inner: Executor,
        *,
        topology: CpuTopology | None = None,
        cores: int | None = None,
        probe: MemoryProbe | None = None,
        settings: EngineSettings | None = None,
        history: Callable[[str], list[dict[str, Any]]] | None = None,
        gpus: int | list[str] = 0,
    ) -> None:
        self.inner = inner
        self.settings = settings if settings is not None else EngineSettings.from_env()
        self.topology = topology if topology is not None else CpuTopology.detect(limit=cores)
        self.allocator = CpuAllocator(self.topology)
        self.probe = probe if probe is not None else MemoryProbe.detect()
        self.history = history
        gpu_ids = [str(i) for i in range(gpus)] if isinstance(gpus, int) else [str(g) for g in gpus]
        self.gpu_ids = gpu_ids
        self.gpu_free: list[str] = list(gpu_ids)
        self.gpus_total = len(gpu_ids)
        self._cond = threading.Condition()
        self._queue: list[_Job] = []
        self._running: list[_Job] = []
        self._preempted: set[int] = set()
        self._released_sessions: set[int] = set()
        self._peaks: dict[str, deque[tuple[int, int]]] = {}  # stage -> last [(peak bytes, input bytes)]
        self._durations: dict[str, list[float]] = {}
        self._history_loaded: set[str] = set()
        self._slow_start: dict[str, tuple[int, float]] = {}  # stage -> (k, last bump)
        self._working_set: int | None = None
        self.peak_working_set: int | None = None
        self._ratio = 0.0
        self._prev_ratio = 0.0
        self._paused = False
        self._last_preempt = -1e18
        self._admitting = True
        self._shutdown = False
        self._monitor: threading.Thread | None = None
        self._cancelled_tokens: list[threading.Event] = []
        self.warnings: list[str] = []
        self.events: list[tuple[str, dict[str, Any]]] = []  # preemptions / OOMs, for reports and tests
        self._glue_cpu: tuple[float, float] | None = None
        self._glue_warned = False

    # ------------------------------------------------------------------ public helpers

    @property
    def cores(self) -> int:
        return self.topology.size

    @property
    def can_preempt(self) -> bool:
        if self.settings.preempt is not None:
            return self.settings.preempt and self.probe.limit is not None
        return self.probe.can_preempt

    def capacity(self) -> dict[str, Any]:
        """Free CPUs, memory headroom (bytes, None when unknown), GPUs and queue length."""
        with self._cond:
            mem_free = None
            if self.probe.limit is not None and self._working_set is not None:
                # Never advertise a negative headroom: a full worker has none, not "minus 70 GiB".
                mem_free = max(0, int(self.settings.admit_ratio * self.probe.limit - self._working_set - self._reserve()))
            return {
                "cpus": self.cores,
                "cpus_free": self.allocator.free_count if self._admitting else 0,
                "mem_free": mem_free,
                "gpus": self.gpus_total,
                "gpus_free": len(self.gpu_free),
                "queued": len(self._queue),
                "running": len(self._running),
                "paused": self._paused,
            }

    def can_start_now(self, slot: TaskSlot, *, ignore_queue: bool = False) -> bool:
        """Whether a new task with `slot` would be admitted at once (nothing queued ahead, unless
        `ignore_queue`: a reserved task that jumps the queue with an old seniority)."""
        with self._cond:
            if not self._admitting or (self._queue and not ignore_queue):
                return False
            probe = _Job(ExecutionRequest(stage_name=slot.stage, command=[]), slot, time.monotonic(), time.monotonic())
            probe.estimate = self._estimate(probe)
            return self._fits(probe)

    def estimates(self, slot: TaskSlot) -> tuple[int | None, float | None]:
        """`(memory bytes, duration s)` the engine would assume for a new task with `slot`."""
        with self._cond:
            now = time.monotonic()
            job = _Job(ExecutionRequest(stage_name=slot.stage, command=[]), slot, now, now)
            return self._estimate(job), self._duration(job)

    def time_left_estimate(self, slot: TaskSlot, elapsed: float) -> float | None:
        """Estimated seconds a running task with `slot` still needs (None without data)."""
        _, duration = self.estimates(slot)
        return None if duration is None else max(0.0, duration - elapsed)

    def fits_worker(self, slot: TaskSlot) -> bool:
        """Whether this worker could ever run `slot` (GPUs and a `mem=` contract)."""
        try:
            self.check_fits(slot)
        except ValueError:
            return False
        return True

    def check_fits(self, slot: TaskSlot) -> None:
        """Refuse a task this worker can never run: more GPUs than it has, or a `mem=` contract
        above its memory limit (it would wait forever)."""
        if slot.gpus > self.gpus_total:
            raise ValueError(
                f"Stage '{slot.stage}' asks for {slot.gpus} GPU(s) but this worker has {self.gpus_total}; "
                "run it on a GPU worker class (--workers N@PARTITION:gpus=G)"
            )
        raw = self.probe.raw_limit
        if slot.mem_bytes is not None and raw is not None and self.probe.source != "none" and slot.mem_bytes > raw:
            raise ValueError(
                f"Stage '{slot.stage}' asks for mem={slot.mem_bytes // MiB}M but this worker's memory limit "
                f"is {raw // MiB}M; give the workers more memory or lower its mem"
            )

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "running": [(j.slot.stage, j.pinned, j.rss) for j in self._running],
                "queued": [j.slot.stage for j in self._queue],
                "paused": self._paused,
                "ratio": self._ratio,
            }

    def stop_admitting(self) -> None:
        """Walltime drain: queued tasks raise `TaskReleased`; running ones keep going."""
        with self._cond:
            self._admitting = False
            self._cond.notify_all()

    def release_running(self, keep: Callable[[TaskSlot, float], bool]) -> int:
        """Kill (and release, no strike) running tasks for which `keep(slot, elapsed_s)` is False."""
        now = time.monotonic()
        victims = []
        with self._cond:
            for job in self._running:
                if job.session is not None and not keep(job.slot, now - job.started):
                    job.released = True
                    self._released_sessions.add(job.session)
                    victims.append(job.session)
        for sid in victims:
            _killpg(sid)
        return len(victims)

    def shutdown(self) -> None:
        with self._cond:
            self._shutdown = True
            self._cond.notify_all()
        if self._monitor is not None:
            self._monitor.join(timeout=2.0)

    def cancel(self, token: threading.Event) -> None:
        with self._cond:
            self._cancelled_tokens.append(token)
            self._cond.notify_all()
        self.inner.cancel(token)

    # ------------------------------------------------------------------ estimates

    def _load_history(self, stage: str) -> None:
        if stage in self._history_loaded or self.history is None:
            return
        self._history_loaded.add(stage)
        try:
            rows = self.history(stage)
        except Exception:  # noqa: BLE001 - history is advisory
            return
        for row in rows:
            rss_kb = row.get("rss_kb")
            if isinstance(rss_kb, (int, float)) and rss_kb > 0:
                self._add_peak(stage, int(rss_kb) * 1024, int(row.get("in_bytes") or 0))
            wall = row.get("wall_s")
            if isinstance(wall, (int, float)) and wall >= 0:
                self._durations.setdefault(stage, []).append(float(wall))

    def _add_peak(self, stage: str, peak: int, input_bytes: int) -> None:
        samples = self._peaks.get(stage)
        if samples is None:
            samples = self._peaks[stage] = deque(maxlen=max(1, int(self.settings.peak_samples)))
        samples.append((peak, input_bytes))

    def _stage_data(self, stage: str, now: float) -> list[tuple[int, int]]:
        data = list(self._peaks.get(stage, ()))
        for j in self._running:
            if j.slot.stage == stage and j.peak > 0 and now - j.started >= self.settings.sibling_min_runtime_s:
                data.append((j.peak, j.slot.input_bytes))
        return data

    def _estimate(self, job: _Job) -> int | None:
        """Memory estimate (bytes) of `job`, or None while its stage has no data."""
        self._load_history(job.slot.stage)
        data = self._stage_data(job.slot.stage, time.monotonic())
        est = self._learned_peak(data, job.slot.input_bytes) if data else None
        if job.slot.mem_bytes is not None:
            est = max(est or 0, job.slot.mem_bytes)
        if job.floor:
            est = max(est or 0, job.floor)
        return est

    def _learned_peak(self, data: Iterable[tuple[int, int]], b_in: int) -> int:
        """`margin * p_sib * scale` from the `(peak, input bytes)` sample closest to `b_in`: the
        nearest one with `b_sib <= b_in` (the largest peak on ties), else the nearest overall;
        `scale = min(max(1, b_in / b_sib), max_scale)`. Without input sizes it takes the largest
        peak, unscaled. Capped at `learned_cap_ratio * L`: a heuristic extrapolation (a small
        sibling's peak is mostly fixed interpreter overhead) must never keep a task out of an idle
        worker or drive the advertised headroom negative. `mem=` contracts and the escalation
        floor are applied on top by `_estimate`, uncapped."""
        samples = list(data)
        sized = [(b, p) for p, b in samples if b > 0]
        if b_in > 0 and sized:
            below = [(b, p) for b, p in sized if b <= b_in]
            if below:
                b, p = max(below)
            else:
                _, _, b, p = min((b - b_in, -p, b, p) for b, p in sized)
        else:
            p, b = max(samples)
        scale = min(max(1.0, b_in / b), self.settings.max_scale) if b > 0 else 1.0
        est = int(self.settings.margin * p * scale)
        limit = self.probe.limit
        if limit is not None:
            est = min(est, int(self.settings.learned_cap_ratio * limit))
        return est

    def _duration(self, job: _Job) -> float | None:
        if job.slot.est_time_s is not None:
            return job.slot.est_time_s
        self._load_history(job.slot.stage)
        values = self._durations.get(job.slot.stage)
        if not values:
            return None
        ordered = sorted(values)
        return ordered[len(ordered) // 2]

    # ------------------------------------------------------------------ admission

    def _reserve(self) -> int:
        return sum(max(0, (j.estimate or 0) - j.rss) for j in self._running)

    def _barrier_running(self) -> bool:
        return any(j.level >= 2 for j in self._running)

    def _exclusive_of(self, job: _Job) -> bool:
        return job.slot.exclusive or job.level >= 3

    def _cpu_fit(self, job: _Job) -> bool:
        if job.level >= 3:
            return not self._running and self.allocator.free_count == self.cores
        if job.slot.gpus > len(self.gpu_free):
            return False
        return self.allocator.can_allocate(job.slot.cpus, exclusive=job.slot.exclusive, isolate=job.slot.isolate)

    def _mem_fit(self, job: _Job) -> bool:
        limit = self.probe.limit
        if limit is None or self._working_set is None:
            return True
        if not self._running:
            return True  # progress: a lone task always starts
        if self._paused or self._barrier_running():
            return False
        if job.level >= 2:
            return self._working_set < self.settings.barrier_ratio * limit
        need = job.estimate or 0
        return self._working_set + self._reserve() + need <= self.settings.admit_ratio * limit

    def _slow_start_ok(self, job: _Job) -> bool:
        # Only under a real cgroup limit (a Slurm job): there an unknown stage that turns out
        # huge would get the whole job killed; on a laptop admission by `W` is enough.
        if (not self.settings.slow_start or self.probe.source != "cgroup" or self.probe.limit is None
                or job.estimate is not None):
            return True
        k, _ = self._slow_start.setdefault(job.slot.stage, (1, time.monotonic()))
        running = sum(1 for j in self._running if j.slot.stage == job.slot.stage)
        return running < k

    def _fits(self, job: _Job) -> bool:
        return self._cpu_fit(job) and self._mem_fit(job) and self._slow_start_ok(job)

    def _reservation(self, head: _Job, now: float) -> tuple[float | None, int]:
        """EASY reservation of the blocked head: (shadow time or None, extra CPUs)."""
        need = self.cores if self._exclusive_of(head) else min(head.slot.cpus, self.cores)
        free = self.allocator.free_count
        if free >= need:
            return now, free - need
        ends: list[tuple[float, int]] = []
        for j in self._running:
            dur = self._duration(j)
            if dur is None:
                return None, 0
            ends.append((j.started + dur, len(j.held)))
        for end, n in sorted(ends):
            free += n
            if free >= need:
                return max(end, now), free - need
        return None, 0

    def _schedule(self) -> None:
        """Grant queued jobs in EASY order (caller holds the lock)."""
        if not self._admitting:
            return
        now = time.monotonic()
        eligible = sorted(
            (j for j in self._queue if not j.granted and j.not_before <= now),
            key=lambda j: (not j.boost, j.seniority, j.seq),
        )
        head: _Job | None = None
        shadow: float | None = None
        extra = 0
        for job in eligible:
            if job.estimate is None:
                job.estimate = self._estimate(job)
            ok = self._fits(job)
            if head is None:
                if ok:
                    self._grant(job, now)
                    continue
                head = job
                shadow, extra = self._reservation(job, now)
                continue
            if not ok or head.level >= 2:
                continue
            dur = self._duration(job)
            if shadow is not None and dur is not None and now + dur <= shadow:
                self._grant(job, now)
            elif shadow is not None and job.slot.cpus <= extra and not self._exclusive_of(job):
                extra -= job.slot.cpus
                self._grant(job, now)
            elif shadow is None or dur is None:
                head_dur = self._duration(head) or 0.0
                if now - head.submitted < max(self.settings.backfill_age_s, 2 * head_dur):
                    self._grant(job, now)

    def _grant(self, job: _Job, now: float) -> None:
        if job.level >= 3:
            got = self.allocator.allocate(job.slot.cpus, exclusive=True)
        else:
            got = self.allocator.allocate(job.slot.cpus, exclusive=job.slot.exclusive, isolate=job.slot.isolate)
        if got is None:
            return
        job.held, job.pinned = got
        if job.slot.gpus:
            job.gpu_ids = tuple(self.gpu_free[: job.slot.gpus])
            del self.gpu_free[: job.slot.gpus]
        job.granted = True
        job.started = now
        job.co_tenants = [{"stage": j.slot.stage, "cpus": format_cpulist(j.pinned)} for j in self._running]
        self._queue.remove(job)
        self._running.append(job)
        self._cond.notify_all()

    def _token_cancelled(self, token: threading.Event | None) -> bool:
        return token is not None and (token.is_set() or any(t is token for t in self._cancelled_tokens))

    def _admit(self, job: _Job) -> None:
        token = job.request.cancel_token
        last_offer = 0.0
        with self._cond:
            self._ensure_monitor()
            self._queue.append(job)
            try:
                while True:
                    if self._token_cancelled(token):
                        raise StageCancelled(f"Stage '{job.slot.stage}' not started: the run was cancelled")
                    if not self._admitting:
                        raise TaskReleased(f"Stage '{job.slot.stage}' released: the worker is draining")
                    self._schedule()
                    if job.granted:
                        return
                    hook = job.slot.on_wait
                    if hook is not None and time.monotonic() - last_offer >= 0.2:
                        last_offer = time.monotonic()
                        self._cond.release()
                        try:
                            handed = hook()
                        finally:
                            self._cond.acquire()
                        if job.granted:
                            return
                        if handed:
                            raise TaskHandedOff(job.slot.key or job.slot.stage)
                    self._cond.wait(0.2)
            finally:
                if not job.granted and job in self._queue:
                    self._queue.remove(job)
                    self._cond.notify_all()

    def _finish(self, job: _Job) -> None:
        with self._cond:
            if job in self._running:
                self._running.remove(job)
            self.allocator.release(job.held)
            self.gpu_free.extend(job.gpu_ids)
            self.gpu_free.sort(key=self.gpu_ids.index)
            job.granted = False
            job.held = job.pinned = job.gpu_ids = ()
            if job.session is not None:
                self._preempted.discard(job.session)
                self._released_sessions.discard(job.session)
            self._cond.notify_all()
        self._rerank()

    # ------------------------------------------------------------------ oom_score_adj tiers

    def _tier(self, job: _Job, oldest: _Job | None, rank: int, total: int) -> int:
        if job is oldest or job.level >= 1:
            return 0
        if job.slot.mem_bytes is not None:
            return 300
        if total <= 1:
            return 1000
        return 500 + int(round(500 * rank / (total - 1)))

    def _tiers(self) -> dict[int, int]:
        """session -> oom_score_adj for the running tasks (caller holds the lock)."""
        running = [j for j in self._running if j.session is not None]
        if not running:
            return {}
        by_age = sorted(running, key=lambda j: (j.seniority, j.seq))
        oldest = by_age[0]
        pass1 = [j for j in by_age if j is not oldest and j.level < 1 and j.slot.mem_bytes is None]
        out: dict[int, int] = {}
        for j in running:
            rank = pass1.index(j) if j in pass1 else 0
            out[j.session] = self._tier(j, oldest, rank, len(pass1))  # type: ignore[index]
        return out

    def _tier_for_new(self, job: _Job) -> int:
        with self._cond:
            others = [j for j in self._running if j is not job and j.session is not None]
            if not others or all(job.seniority < j.seniority for j in others) or job.level >= 1:
                return 0
            return 300 if job.slot.mem_bytes is not None else 1000

    def _rerank(self) -> None:
        if not sys.platform.startswith("linux"):
            return
        with self._cond:
            tiers = self._tiers()
        if not tiers:
            return
        pids = self.probe.session_pids(set(tiers))
        for sid, adj in tiers.items():
            for pid in pids.get(sid, ()):
                try:
                    with open(f"/proc/{pid}/oom_score_adj", "w") as fp:
                        fp.write(str(adj))
                except OSError:
                    pass

    # ------------------------------------------------------------------ monitor

    def _ensure_monitor(self) -> None:
        if self._monitor is None or not self._monitor.is_alive():
            self._monitor = threading.Thread(target=self._monitor_loop, name="praxic-engine-monitor", daemon=True)
            self._monitor.start()

    def _monitor_loop(self) -> None:
        while True:
            with self._cond:
                if self._shutdown:
                    return
                sessions = {j.session for j in self._running if j.session is not None}
            ws = self.probe.working_set() if self.probe.limit is not None else None
            rss = self.probe.session_rss(sessions) if sessions else {}
            fast = False
            victims: list[int] = []
            with self._cond:
                now = time.monotonic()
                for job in self._running:
                    if job.session in rss:
                        job.rss = rss[job.session]
                        job.peak = max(job.peak, job.rss)
                limit = self.probe.limit
                if ws is not None and limit:
                    self._working_set = ws
                    self.peak_working_set = ws if self.peak_working_set is None else max(self.peak_working_set, ws)
                    self._prev_ratio, self._ratio = self._ratio, ws / limit
                    s = self.settings
                    if self._ratio >= s.pause_ratio:
                        self._paused = True
                    elif self._paused and self._ratio < s.resume_ratio and now - self._last_preempt >= s.resume_cooldown_s:
                        self._paused = False
                    fast = self._ratio >= s.pause_ratio
                    emergency = self._ratio >= s.critical_ratio or (
                        self._ratio >= s.emergency_ratio and self._prev_ratio >= s.emergency_ratio
                    )
                    if emergency and self.can_preempt:
                        victims = self._choose_victims(ws - s.admit_ratio * limit, now)
                    for stage, (k, last) in list(self._slow_start.items()):
                        if now - last >= s.slow_start_s:
                            k = k * 2 if self._ratio < s.slow_start_ratio else k + 1
                            self._slow_start[stage] = (k, now)
                self._check_glue(now)
                self._cond.notify_all()
            for sid in victims:
                _killpg(sid)
            if victims:
                self._rerank()
            with self._cond:
                if self._shutdown:
                    return
                self._cond.wait(self.settings.fast_sample_s if fast else self.settings.sample_s)

    def _check_glue(self, now: float) -> None:
        """Warn once if the worker's own Python glue keeps more than one core busy."""
        t = os.times()
        cpu = t.user + t.system
        if self._glue_cpu is None:
            self._glue_cpu = (now, cpu)
            return
        t0, c0 = self._glue_cpu
        if now - t0 >= 30.0:
            if (cpu - c0) / (now - t0) > 1.0 and not self._glue_warned:
                self._glue_warned = True
                msg = "the runner's own Python code kept more than one core busy for 30 s; its stages compete with it"
                self.warnings.append(msg)
                warnings.warn(msg, RuntimeWarning, stacklevel=1)
            self._glue_cpu = (now, cpu)

    def _choose_victims(self, deficit: float, now: float) -> list[int]:
        """Two-pass newest-first preemption (caller holds the lock); returns sessions to kill."""
        running = sorted(
            (j for j in self._running if j.session is not None and j.session not in self._preempted),
            key=lambda j: (j.seniority, j.seq),
        )
        if len(running) <= 1 or deficit <= 0:
            return []
        limit = self.probe.limit or 0
        tiny = max(self.settings.tiny_bytes, self.settings.tiny_fraction * limit)
        candidates = list(reversed(running[1:]))  # newest first; the oldest is never preempted
        chosen: list[tuple[_Job, int]] = []
        covered = 0
        for job in candidates:
            if covered >= deficit:
                break
            if job.rss < tiny or job.slot.mem_bytes is not None or job.level >= 1:
                continue
            chosen.append((job, 1))
            covered += job.rss
        if covered < deficit:
            for job in candidates:
                if covered >= deficit:
                    break
                if any(job is c for c, _ in chosen):
                    continue
                chosen.append((job, 2))
                covered += job.rss
        sessions = []
        for job, pass_no in chosen:
            assert job.session is not None
            self._preempted.add(job.session)  # recorded before the signal is sent
            job.preempt_pass = pass_no
            job.within_contract = pass_no == 2 and job.slot.mem_bytes is not None and job.rss <= job.slot.mem_bytes
            if job.estimate is not None and job.rss > job.estimate:
                job.floor = max(job.floor, job.rss)  # it grew past its estimate
            sessions.append(job.session)
        if sessions:
            self._last_preempt = now
            self._paused = True
        return sessions

    # ------------------------------------------------------------------ execution

    def _emit(self, job: _Job, event: str, **data: Any) -> None:
        payload = {"stage": job.slot.stage, "key": job.slot.key, "attempt": job.attempt, **data}
        self.events.append((event, payload))
        if job.slot.on_event is not None:
            try:
                job.slot.on_event(event, payload)
            except Exception:  # noqa: BLE001 - logging must not fail a task
                pass

    def run(self, request: ExecutionRequest) -> ExecutionResult:
        slot = getattr(request, "slot", None)
        if slot is None:
            return self.inner.run(request)
        self.check_fits(slot)
        now = time.monotonic()
        job = _Job(request, slot, submitted=now, seniority=slot.seniority if slot.seniority is not None else now)
        while True:
            if job.attempt and _launch_control.active is not None:
                raise RuntimeError(f"Stage {slot.stage!r} was interrupted by memory pressure, retries disabled")
            job.attempt += 1
            job.estimate = None
            job.preempt_pass = 0
            job.within_contract = False
            self._admit(job)
            if slot.on_grant is not None:
                try:
                    committed = slot.on_grant()
                except BaseException:
                    self._finish(job)
                    raise
                if not committed:
                    self._finish(job)
                    raise TaskHandedOff(slot.key or slot.stage)
            result: ExecutionResult | None = None
            try:
                result = self._launch(job)
            finally:
                killed_by_us = job.session is not None and job.session in self._preempted
                released = job.released
                oom_before = job.oom_before
                session = job.session
                self._finish(job)
            assert result is not None
            if released:
                self._emit(job, "task_released")
                raise TaskReleased(f"Stage '{slot.stage}' released: the worker is draining")
            if killed_by_us and result.exit_code != 0:
                if job.within_contract:
                    job.boost = True
                    job.not_before = time.monotonic()
                else:
                    job.strikes += 1
                    backoff = self.settings.backoff_s[min(job.strikes, len(self.settings.backoff_s)) - 1]
                    job.not_before = time.monotonic() + backoff
                self._emit(job, "task_preempted", rss=job.rss, pass_=job.preempt_pass, strikes=job.strikes)
                job.rss = 0
                continue
            if result.exit_code == -signal.SIGKILL and not self._token_cancelled(request.cancel_token) and not self._shutdown:
                after = self.probe.oom_kills()
                if after is not None and oom_before is not None and after > oom_before:
                    job.level += 1
                    rss_kill = max(job.peak, (result.max_rss_kb or 0) * 1024)
                    job.floor = max(job.floor, job.estimate or 0, int(1.25 * rss_kill))
                    self._emit(job, "task_oom", level=job.level, rss=rss_kill, session=session)
                    if job.level >= 4:
                        raise MemoryFailure(
                            f"Stage '{slot.stage}' failed (kind=memory): killed by the kernel OOM killer at every "
                            "escalation level (learned peak, memory barrier, whole worker)"
                        )
                    backoff = self.settings.backoff_s[min(job.level, len(self.settings.backoff_s)) - 1]
                    job.not_before = time.monotonic() + backoff
                    job.peak = 0
                    continue
            self._learn(job, result)
            return self._with_placement(job, result)

    def _learn(self, job: _Job, result: ExecutionResult) -> None:
        peak = max(job.peak, (result.max_rss_kb or 0) * 1024)
        with self._cond:
            if result.exit_code == 0 and peak > 0:
                self._add_peak(job.slot.stage, peak, job.slot.input_bytes)
                self._slow_start.pop(job.slot.stage, None)
            if result.exit_code == 0:
                self._durations.setdefault(job.slot.stage, []).append(result.wall_time_s)
        job.peak = peak

    def _with_placement(self, job: _Job, result: ExecutionResult) -> ExecutionResult:
        topo = self.topology
        pinned = job.pinned_record
        placement: dict[str, Any] = {
            "cpus": format_cpulist(pinned) if topo.pinnable else None,
            "held": len(job.held_record),
            "pinned": bool(topo.pinnable and self.settings.pin and pinned),
            "numa_nodes": sorted({topo.node_of(c) for c in pinned}) if topo.pinnable else [],
            "sockets": sorted({topo.socket_of(c) for c in pinned}) if topo.pinnable else [],
            "exclusive": job.slot.exclusive or job.level >= 3,
            "isolate": job.slot.isolate,
            "co_tenants": job.co_tenants,
            "attempts": job.attempt,
            "escalation_level": job.level,
            "memory_estimate_bytes": job.estimate,
            "peak_rss_bytes": job.peak or None,
            "memory_source": self.probe.source,
        }
        env = dict(result.environment)
        env["placement"] = placement
        return dataclasses.replace(result, environment=env)

    def _launch(self, job: _Job) -> ExecutionResult:
        request = job.request
        env = dict(request.env or {})
        pinned = job.pinned if (self.topology.pinnable and self.settings.pin) else ()
        if pinned:
            env.setdefault("OMP_PROC_BIND", "close")
            env.setdefault("OMP_PLACES", "cores")
        if job.gpu_ids:
            env["CUDA_VISIBLE_DEVICES"] = ",".join(str(g) for g in job.gpu_ids)
        job.pinned_record = job.pinned
        job.held_record = job.held
        job.oom_before = self.probe.oom_kills()
        adj = self._tier_for_new(job)
        started = threading.Event()

        def on_start(pid: int) -> None:
            with self._cond:
                job.session = pid
            started.set()
            self._emit(job, "task_started", pid=pid, cpus=format_cpulist(job.pinned) if job.pinned else None)
            prev = request.on_start
            if prev is not None:
                prev(pid)

        launched = dataclasses.replace(
            request,
            command=launcher_command(
                list(request.command), oom_score_adj=adj, cpus=pinned or None,
                cpu_limit=request.cpu_limit,
            ),
            env=env,
            cancel_token=request.cancel_token if request.cancel_token is not None else threading.Event(),
            on_start=on_start,
        )
        result = self.inner.run(launched)
        self._rerank()
        return result


def _killpg(session: int) -> None:
    try:
        os.killpg(session, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
