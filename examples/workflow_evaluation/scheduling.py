"""Deterministic policy experiments. One tick is one simulated second."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field, fields

from praxic_evidence.engines import scheduling as native_scheduling


@dataclass(frozen=True)
class Task:
    kind: str
    seconds: int
    cores: int = 1
    memory: int = 1
    gpu: int = 0
    exclusive: bool = False
    parents: tuple[str, ...] = ()
    release: int = 0
    estimate: int | None = None
    dynamic: bool = False

    @property
    def estimated_seconds(self) -> int:
        return self.seconds if self.estimate is None else self.estimate


@dataclass(frozen=True)
class Allocation:
    start: int
    stop: int
    cores: int
    memory: int
    gpu: int = 0
    loss: int | None = None  # hidden from the policy
    worker_class: str = "default"


@dataclass(frozen=True)
class WorkerClass:
    name: str
    cores: int
    memory: int
    gpu: int = 0
    walltime: int = 120
    queue_delay: int = 0


@dataclass(frozen=True)
class TaskView:
    id: str
    kind: str
    estimate: int
    cores: int
    memory: int
    gpu: int
    exclusive: bool
    parents: tuple[str, ...]
    released_at: int
    attempts: int = 0
    min_runtime: int = 0


@dataclass(frozen=True)
class RunningTask:
    id: str
    kind: str
    started_at: int
    estimate: int
    estimated_end: int
    cores: int
    memory: int
    gpu: int
    exclusive: bool


@dataclass(frozen=True)
class SlotView:
    id: int
    worker_class: str
    total: tuple[int, int, int]
    free: tuple[int, int, int]
    idle: bool
    remaining: int
    running: tuple[RunningTask, ...]


@dataclass(frozen=True)
class State:
    now: int
    ready: dict[str, TaskView]
    slots: dict[int, SlotView]
    graph: dict[str, tuple[str, ...]]
    known_estimates: dict[str, int]
    allocation_limit: int
    active_allocations: int
    pending_allocations: tuple[tuple[str, int], ...] = ()
    classes: dict[str, WorkerClass] = field(default_factory=dict)
    observed_durations: dict[str, tuple[int, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class Decision:
    starts: tuple[tuple[int, str], ...] = ()
    launch: tuple[str, ...] = ()
    retire: tuple[int, ...] = ()


def scenarios():
    """Workloads known to the evaluator. Policies see only released work and static DAGs."""
    packing = {}
    for count, task in [
        (100, Task("small", 1)),
        (20, Task("medium", 5, 4, 4)),
        (5, Task("large", 20, 12, 24)),
        (10, Task("memory", 8, 2, 40)),
        (2, Task("exclusive", 10, 16, 16, exclusive=True)),
    ]:
        for i in range(count):
            packing[f"{task.kind}{i}"] = task
    yield "packing", packing, [Allocation(0, 1000, 16, 64)]

    stream = {"occupied": Task("initial", 5), "big": Task("large", 8, 4, release=1)}
    for i in range(120):
        stream[f"s{i}"] = Task("stream", 2, release=1 + i // 2)
    yield "starvation", stream, [Allocation(0, 200, 4, 16)]

    critical = {f"s{i}": Task("short", 1) for i in range(1000)}
    for i in range(40):
        critical[f"c{i}"] = Task("chain", 4, parents=(f"c{i - 1}",) if i else ())
    yield "critical", critical, [Allocation(0, 500, 8, 16)]

    # Two independent two-second tasks and a four-second chain on two cores.
    # A perfect schedule runs the chain alongside both independent tasks.
    tiny = {
        "a": Task("short", 2),
        "b": Task("short", 2),
        "c": Task("chain", 2),
        "d": Task("chain", 2, parents=("c",)),
    }
    yield "tiny", tiny, [Allocation(0, 12, 2, 4)]

    # Underestimated tasks can overrun remaining walltime on staggered allocations.
    # An early "heavy" task reveals actual duration; later ones test draining and adaptation.
    overrun = {
        "heavy_seed": Task("heavy", seconds=26, estimate=8, cores=2, memory=4, release=0),
    }
    for i in range(12):
        overrun[f"short{i}"] = Task("short", 6, cores=1, memory=2, release=(i // 3) * 5)
    for i in range(6):
        overrun[f"heavy{i}"] = Task(
            "heavy",
            seconds=26,
            estimate=8,
            cores=2,
            memory=4,
            release=27 + i,
        )
    overrun_workers = [
        Allocation(gen * 20, gen * 20 + 40, 4, 16)
        for gen in range(10)
    ]
    yield "overrun", overrun, overrun_workers

    pool = {"mesh": Task("input", 1)}
    for i in range(128):
        key = f"probe{i}"
        pool[key] = Task("probe", 1 + i % 4, parents=("mesh",))
        # The probe reveals the fan-out dynamically; children stay hidden until probe finishes.
        for j in range(15 + i % 3):
            kind = (i + j) % 10
            pool[f"{key}_{j}"] = Task(
                "gpu" if kind == 0 else "highmem" if kind == 1 else "cpu",
                1 + (i * 3 + j) % 5,
                1 + j % 2,
                48 if kind == 1 else 2,
                int(kind == 0),
                parents=(key,),
                dynamic=True,
            )
    workers = []
    for generation in range(8):
        for slot in range(8):
            start = generation * 120 + slot
            workers.append(
                Allocation(
                    start,
                    start + 120,
                    4,
                    64 if slot == 6 else 16,
                    int(slot in (4, 5)),
                    19 if start == 0 else None,
                    "highmem" if slot == 6 else "gpu" if slot in (4, 5) else "cpu",
                )
            )
    yield "pool", pool, workers


def planning_scenario():
    """Workload with heterogeneous resource classes where the policy plans allocations."""
    tasks = {"mesh": Task("input", 2)}
    for i in range(24):
        probe = f"probe{i}"
        tasks[probe] = Task("probe", 2 + i % 3, parents=("mesh",))
        for j in range(6 + i % 3):
            kind = (i + j) % 6
            tasks[f"{probe}_{j}"] = Task(
                "gpu" if kind == 0 else "highmem" if kind == 1 else "cpu",
                3 + (i + j) % 4,
                cores=2 if kind == 2 else 1,
                memory=48 if kind == 1 else 4,
                gpu=1 if kind == 0 else 0,
                parents=(probe,),
                dynamic=True,
            )
    classes = {
        "cpu": WorkerClass("cpu", cores=4, memory=16, gpu=0, walltime=60, queue_delay=2),
        "highmem": WorkerClass("highmem", cores=4, memory=64, gpu=0, walltime=60, queue_delay=4),
        "gpu": WorkerClass("gpu", cores=4, memory=16, gpu=1, walltime=60, queue_delay=5),
    }
    return tasks, classes


def fits(task, free, idle, remaining):
    estimate = task.estimate if isinstance(task, TaskView) else task.estimated_seconds
    return (
        task.cores <= free[0]
        and task.memory <= free[1]
        and task.gpu <= free[2]
        and (idle or not task.exclusive)
        and estimate <= remaining
    )


def class_fits(task, worker_class: WorkerClass) -> bool:
    estimate = task.estimate if isinstance(task, TaskView) else task.estimated_seconds
    return (
        task.cores <= worker_class.cores
        and task.memory <= worker_class.memory
        and task.gpu <= worker_class.gpu
        and estimate <= worker_class.walltime
    )


def subtract(free, task):
    if task.exclusive:
        return (0, 0, 0)
    return free[0] - task.cores, free[1] - task.memory, free[2] - task.gpu


def _place_ordered(ordered_keys, state: State, *, min_runtime_factor: float = 0.0):
    used = set()
    starts = []
    for worker, slot in state.slots.items():
        free = slot.free
        idle = slot.idle
        remaining = slot.remaining
        for key in ordered_keys:
            if key in used:
                continue
            task = state.ready[key]
            needed_time = max(task.estimate, int(task.min_runtime * min_runtime_factor) + 1)
            if min_runtime_factor > 0 and task.min_runtime > 0 and needed_time > remaining:
                continue
            if not fits(task, free, idle, remaining):
                continue
            starts.append((worker, key))
            used.add(key)
            free = subtract(free, task)
            idle = False
            if task.exclusive or not free[0]:
                break
    return starts


def first_fit(state: State):
    """Deliberately simple control. This is neither Praxic nor Poisson."""
    return _place_ordered(list(state.ready), state)


def critical_path(state: State):
    """Prioritize tasks with the longest remaining known dependency chain."""
    children = defaultdict(list)
    for node, parents in state.graph.items():
        for parent in parents:
            children[parent].append(node)
    memo = {}

    def bottom_level(node):
        if node not in memo:
            est = state.known_estimates.get(node, 1)
            memo[node] = est + max((bottom_level(c) for c in children[node]), default=0)
        return memo[node]

    ordered = sorted(state.ready, key=lambda k: (-bottom_level(k), state.ready[k].released_at, k))
    return _place_ordered(ordered, state)


def _shadow_time(slot: SlotView, task: TaskView, now: int) -> int | None:
    """Earliest time a running allocation is estimated to fit `task`."""
    if task.cores > slot.total[0] or task.memory > slot.total[1] or task.gpu > slot.total[2]:
        return None
    if fits(task, slot.free, slot.idle, slot.remaining):
        return now
    free_c, free_m, free_g = slot.free
    active_count = len(slot.running)
    if any(r.exclusive for r in slot.running):
        free_c, free_m, free_g = 0, 0, 0
    for running in sorted(slot.running, key=lambda r: r.estimated_end):
        active_count -= 1
        if running.exclusive:
            free_c, free_m, free_g = slot.total
        else:
            free_c += running.cores
            free_m += running.memory
            free_g += running.gpu
        remaining_at = slot.remaining - (running.estimated_end - now)
        if fits(task, (free_c, free_m, free_g), active_count == 0, remaining_at):
            return running.estimated_end
    return None


def easy_backfill(state: State):
    """FIFO with EASY backfilling using running tasks' estimated finish times."""
    queue = sorted(state.ready, key=lambda k: (state.ready[k].released_at, k))
    free_by_slot = {i: s.free for i, s in state.slots.items()}
    idle_by_slot = {i: s.idle for i, s in state.slots.items()}
    reserved = {}  # slot_id -> (shadow_time, extra_free_at_shadow)
    starts = []
    used = set()

    for key in queue:
        task = state.ready[key]
        placed = False
        for worker, slot in state.slots.items():
            if worker in reserved:
                continue
            if fits(task, free_by_slot[worker], idle_by_slot[worker], slot.remaining):
                starts.append((worker, key))
                used.add(key)
                free_by_slot[worker] = subtract(free_by_slot[worker], task)
                idle_by_slot[worker] = False
                placed = True
                break
        if placed:
            continue
        # Reserve the earliest-available slot for this head-of-line blocked job.
        best = None
        for worker, slot in state.slots.items():
            if worker in reserved:
                continue
            when = _shadow_time(slot, task, state.now)
            if when is not None and (best is None or when < best[0]):
                best = (when, worker)
        if best is not None:
            shadow, worker = best
            slot = state.slots[worker]
            extra = (
                (0, 0, 0)
                if task.exclusive
                else (
                    slot.total[0] - task.cores,
                    slot.total[1] - task.memory,
                    slot.total[2] - task.gpu,
                )
            )
            reserved[worker] = (shadow, extra)
            break  # Classic EASY: reserve for the first blocked job, backfill the rest.

    for key in queue:
        if key in used:
            continue
        task = state.ready[key]
        for worker, slot in state.slots.items():
            if not fits(task, free_by_slot[worker], idle_by_slot[worker], slot.remaining):
                continue
            if worker in reserved:
                shadow, extra = reserved[worker]
                if state.now + task.estimate > shadow and (
                    task.exclusive
                    or any(
                        need > avail
                        for need, avail in zip((task.cores, task.memory, task.gpu), extra)
                    )
                ):
                    continue
            starts.append((worker, key))
            used.add(key)
            free_by_slot[worker] = subtract(free_by_slot[worker], task)
            idle_by_slot[worker] = False
            break
    return starts


def adaptive_overrun(state: State):
    """Learn stage durations from completed and evicted runs to avoid walltime eviction."""
    learned = {k: max(v) for k, v in state.observed_durations.items() if v}
    ordered = sorted(
        state.ready,
        key=lambda k: (-max(state.ready[k].estimate, learned.get(state.ready[k].kind, 0)), k),
    )
    used = set()
    starts = []
    for worker, slot in state.slots.items():
        free = slot.free
        idle = slot.idle
        remaining = slot.remaining
        for key in ordered:
            if key in used:
                continue
            task = state.ready[key]
            expected = max(
                task.estimate,
                learned.get(task.kind, 0),
                int(task.min_runtime * 1.5) + 1 if task.min_runtime else 0,
            )
            if expected > remaining or not fits(task, free, idle, remaining):
                continue
            starts.append((worker, key))
            used.add(key)
            free = subtract(free, task)
            idle = False
            if task.exclusive or not free[0]:
                break
    return starts


def demand_planner(state: State) -> Decision:
    """Simple pool-planning control: match worker classes to ready demand under the cap."""
    starts = tuple(first_fit(state))
    started_keys = {k for _, k in starts}
    unplaced = [t for k, t in state.ready.items() if k not in started_keys]

    retire = []
    launch = []
    if unplaced:
        active_or_pending = state.active_allocations + len(state.pending_allocations)
        # Retire idle allocations that cannot run any unplaced task if we are at the cap.
        if active_or_pending >= state.allocation_limit:
            started_slots = {w for w, _ in starts}
            for worker, slot in state.slots.items():
                if not slot.idle or worker in started_slots:
                    continue
                if not any(fits(t, slot.free, True, slot.remaining) for t in unplaced):
                    retire.append(worker)
                    active_or_pending -= 1
                    if active_or_pending < state.allocation_limit:
                        break
        # Pick classes that fit unplaced tasks, preferring specialized classes first.
        pending_classes = Counter(cls for cls, _ in state.pending_allocations)
        active_classes = Counter(slot.worker_class for slot in state.slots.values())
        needed = []
        for task in unplaced:
            candidates = [c for c in state.classes.values() if class_fits(task, c)]
            if not candidates:
                continue
            # Prefer the narrowest class (fewest GPUs, smallest memory) that fits.
            best = min(candidates, key=lambda c: (c.gpu, c.memory, c.cores, c.name))
            needed.append(best.name)
        for cls_name, count in Counter(needed).most_common():
            if active_or_pending >= state.allocation_limit:
                break
            if pending_classes[cls_name] >= count:
                continue
            # Avoid flooding all slots with one class when other classes are also needed.
            want = min(count - pending_classes[cls_name], state.allocation_limit - active_or_pending)
            if active_classes[cls_name] + pending_classes[cls_name] >= 4:
                want = min(want, 1)
            for _ in range(max(0, want)):
                launch.append(cls_name)
                pending_classes[cls_name] += 1
                active_or_pending += 1
    return Decision(starts=starts, launch=tuple(launch), retire=tuple(retire))


def _copy(cls, obj, **changes):
    return cls(**({f.name: getattr(obj, f.name) for f in fields(obj)} | changes))


def native(state: State) -> Decision:
    """Praxic's reusable scheduler, praxic_evidence.engines.scheduling, on this harness."""
    core = native_scheduling
    snapshot = _copy(
        core.State,
        state,
        ready={k: _copy(core.TaskView, t) for k, t in state.ready.items()},
        slots={
            i: _copy(core.SlotView, s, running=tuple(_copy(core.RunningTask, r) for r in s.running))
            for i, s in state.slots.items()
        },
        classes={k: _copy(core.WorkerClass, c) for k, c in state.classes.items()},
    )
    decision = core.decide(snapshot)
    return Decision(decision.starts, decision.launch, decision.retire)


POLICIES = {
    "first_fit": first_fit,
    "easy_backfill": easy_backfill,
    "critical_path": critical_path,
    "adaptive_overrun": adaptive_overrun,
    "native": native,
}
PLANNERS = {"demand_planner": demand_planner, "native": native}


def _normalize_decision(raw) -> Decision:
    if isinstance(raw, Decision):
        return raw
    return Decision(starts=tuple(raw))


def _run_simulation(
    tasks: dict[str, Task],
    workers: list[Allocation],
    decide,
    *,
    limit: int,
    classes: dict[str, WorkerClass] | None = None,
    horizon: int | None = None,
    max_allocations: int | None = None,
    allow_planning: bool = False,
):
    if classes:
        for key, task in tasks.items():
            if not any(class_fits(task, c) for c in classes.values()):
                raise ValueError(f"impossible task {key}: fits no worker class")
    pending = dict(tasks)
    ready: dict[str, Task] = {}
    released: dict[str, int] = {}
    attempts = Counter()
    min_runtime = Counter()
    observed_durations: dict[str, list[int]] = defaultdict(list)
    done: set[str] = set()
    running: dict[int, dict[str, tuple[int, int]]] = defaultdict(dict)  # wid -> {tid: (start, end)}
    starts = Counter()
    waits = defaultdict(list)
    completed = Counter()
    retired: set[int] = set()
    queued_allocs: list[tuple[str, int]] = []  # (class_name, start_tick)
    allocated = busy = lost = peak = evictions = 0
    memory_capacity = memory_used = backfill_ticks = 0
    end_tick = horizon if horizon is not None else max((w.stop for w in workers), default=0)

    for now in range(end_tick + 1):
        # Promote queued allocations whose queue delay has elapsed.
        still_queued = []
        for cls_name, ready_at in queued_allocs:
            if ready_at <= now:
                wc = classes[cls_name]
                workers.append(
                    Allocation(now, now + wc.walltime, wc.cores, wc.memory, wc.gpu, None, cls_name)
                )
            else:
                still_queued.append((cls_name, ready_at))
        queued_allocs = still_queued

        slots: dict[int, SlotView] = {}
        for i, w in enumerate(workers):
            if i in retired or now < w.start or now > (w.stop if w.loss is None else w.loss):
                continue
            active = running[i]
            for key, (started_at, end) in list(active.items()):
                if end == now:
                    done.add(key)
                    completed[i] += 1
                    observed_durations[tasks[key].kind].append(now - started_at)
                    del active[key]
                elif now == w.loss:
                    task = tasks[key]
                    ran = now - started_at
                    lost += task.cores * ran
                    attempts[key] += 1
                    pending[key] = task
                    del active[key]
                elif now == w.stop:
                    task = tasks[key]
                    ran = now - started_at
                    lost += task.cores * ran
                    evictions += 1
                    attempts[key] += 1
                    min_runtime[key] = max(min_runtime[key], ran)
                    pending[key] = task
                    del active[key]
            if now == w.loss or now == w.stop:
                continue
            free = (w.cores, w.memory, w.gpu)
            running_views = []
            for key, (started_at, _) in active.items():
                task = tasks[key]
                free = subtract(free, task)
                est = task.estimated_seconds
                running_views.append(
                    RunningTask(
                        id=key,
                        kind=task.kind,
                        started_at=started_at,
                        estimate=est,
                        estimated_end=max(now + 1, started_at + est),
                        cores=task.cores,
                        memory=task.memory,
                        gpu=task.gpu,
                        exclusive=task.exclusive,
                    )
                )
            slots[i] = SlotView(
                id=i,
                worker_class=w.worker_class,
                total=(w.cores, w.memory, w.gpu),
                free=free,
                idle=not active,
                remaining=w.stop - now,
                running=tuple(running_views),
            )

        if len(done) == len(tasks):
            break

        total_live = len(slots) + len(queued_allocs)
        peak = max(peak, total_live)
        if peak > limit:
            raise ValueError(f"allocation limit exceeded at {now}")

        for key, task in list(pending.items()):
            if now >= task.release and all(p in done for p in task.parents):
                ready[key] = pending.pop(key)
                released[key] = now

        ready_views = {
            key: TaskView(
                id=key,
                kind=task.kind,
                estimate=task.estimated_seconds,
                cores=task.cores,
                memory=task.memory,
                gpu=task.gpu,
                exclusive=task.exclusive,
                parents=task.parents,
                released_at=released[key],
                attempts=attempts[key],
                min_runtime=min_runtime[key],
            )
            for key, task in ready.items()
        }
        # Expose the known static DAG and already-revealed tasks, never future dynamic tasks.
        known_graph = {}
        known_estimates = {}
        for key, task in ready.items():
            known_graph[key] = task.parents
            known_estimates[key] = task.estimated_seconds
        for key, task in pending.items():
            if not task.dynamic or all(p in done for p in task.parents):
                known_graph[key] = task.parents
                known_estimates[key] = task.estimated_seconds

        state = State(
            now=now,
            ready=ready_views,
            slots=dict(slots),
            graph=known_graph,
            known_estimates=known_estimates,
            allocation_limit=limit,
            active_allocations=len(slots),
            pending_allocations=tuple(queued_allocs),
            classes=dict(classes or {}),
            observed_durations={k: tuple(v) for k, v in observed_durations.items()},
        )
        decision = _normalize_decision(decide(state))

        if (decision.launch or decision.retire) and not allow_planning:
            raise ValueError("pool planning actions are not enabled in fixed-worker simulation")

        for wid in decision.retire:
            if wid not in slots:
                raise ValueError(f"cannot retire unavailable allocation {wid} at {now}")
            if not slots[wid].idle:
                raise ValueError(f"cannot retire busy allocation {wid} at {now}")
            retired.add(wid)
            del slots[wid]

        for cls_name in decision.launch:
            if not classes or cls_name not in classes:
                raise ValueError(f"unknown worker class {cls_name!r} at {now}")
            if len(slots) + len(queued_allocs) + 1 > limit:
                raise ValueError(f"allocation limit exceeded by launch at {now}")
            if max_allocations is not None and len(workers) + len(queued_allocs) + 1 > max_allocations:
                raise ValueError(f"allocation budget exceeded at {now}")
            wc = classes[cls_name]
            if wc.queue_delay == 0:
                wid = len(workers)
                workers.append(
                    Allocation(now, now + wc.walltime, wc.cores, wc.memory, wc.gpu, None, cls_name)
                )
                slots[wid] = SlotView(
                    id=wid,
                    worker_class=cls_name,
                    total=(wc.cores, wc.memory, wc.gpu),
                    free=(wc.cores, wc.memory, wc.gpu),
                    idle=True,
                    remaining=wc.walltime,
                    running=(),
                )
            else:
                queued_allocs.append((cls_name, now + wc.queue_delay))
        peak = max(peak, len(slots) + len(queued_allocs))

        for i, key in decision.starts:
            if key not in ready or i not in slots:
                raise ValueError(f"duplicate or unavailable assignment {i}, {key} at {now}")
            task = ready.pop(key)
            slot = slots[i]
            if not fits(task, slot.free, slot.idle, slot.remaining):
                raise ValueError(f"resource or walltime violation for {key} at {now}")
            new_free = subtract(slot.free, task)
            new_run = RunningTask(
                id=key,
                kind=task.kind,
                started_at=now,
                estimate=task.estimated_seconds,
                estimated_end=max(now + 1, now + task.estimated_seconds),
                cores=task.cores,
                memory=task.memory,
                gpu=task.gpu,
                exclusive=task.exclusive,
            )
            slots[i] = SlotView(
                id=i,
                worker_class=slot.worker_class,
                total=slot.total,
                free=new_free,
                idle=False,
                remaining=slot.remaining,
                running=(*slot.running, new_run),
            )
            running[i][key] = (now, now + task.seconds)
            starts[key] += 1
            waits[task.kind].append(now - released[key])

        allocated += sum(workers[i].cores for i in slots)
        memory_capacity += sum(workers[i].memory for i in slots)
        busy += sum(tasks[k].cores for i in slots for k in running[i])
        memory_used += sum(tasks[k].memory for i in slots for k in running[i])
        if any(
            slot.free[0] and any(fits(task, slot.free, slot.idle, slot.remaining) for task in ready.values())
            for slot in slots.values()
        ):
            backfill_ticks += 1
    else:
        raise ValueError(f"incomplete workload: {len(tasks) - len(done)} unfinished")

    started_workers = [(i, w) for i, w in enumerate(workers) if w.start < now]
    per_alloc = [completed[i] for i, _ in started_workers]
    by_class = Counter(w.worker_class for _, w in started_workers)
    return {
        "seconds": now,
        "completed": len(done),
        "extra_attempts": starts.total() - len(done),
        "walltime_evictions": evictions,
        "lost_core_seconds": lost,
        "idle_core_seconds": allocated - busy,
        "peak_allocations": peak,
        "core_utilization": busy / allocated if allocated else 0.0,
        "memory_utilization": memory_used / memory_capacity if memory_capacity else 0.0,
        "seconds_with_unused_fit": backfill_ticks,
        "max_wait": {k: max(v) for k, v in waits.items()},
        "completions_per_allocation": per_alloc,
        "zero_work_allocations": sum(1 for c in per_alloc if c == 0),
        "allocations_by_class": dict(by_class),
        "retired_allocations": len(retired),
    }


def simulate(tasks, workers, decide=first_fit, limit=8):
    """Check proposed starts on a fixed worker supply before advancing the clock."""
    return _run_simulation(tasks, list(workers), decide, limit=limit, allow_planning=False)


def simulate_pool(
    tasks,
    classes: dict[str, WorkerClass],
    decide=demand_planner,
    *,
    limit: int = 8,
    horizon: int = 2000,
    max_allocations: int = 64,
):
    """Check both placement and pool planning under an allocation cap."""
    return _run_simulation(
        tasks,
        [],
        decide,
        limit=limit,
        classes=classes,
        horizon=horizon,
        max_allocations=max_allocations,
        allow_planning=True,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run every simulated workload with one policy.")
    parser.add_argument("policy", nargs="?", default="first_fit", choices=sorted(POLICIES))
    parser.add_argument(
        "--planner",
        choices=sorted(PLANNERS),
        help="pool planner for the planning workload (default: native with native)",
    )
    parser.add_argument("--limit", type=int, default=8, help="allocation cap for planning")
    args = parser.parse_args(argv)
    planner = args.planner or ("native" if args.policy == "native" else "demand_planner")
    decide = POLICIES[args.policy]
    report = {name: simulate(tasks, workers, decide) for name, tasks, workers in scenarios()}
    plan_tasks, plan_classes = planning_scenario()
    report["planning"] = simulate_pool(
        plan_tasks, plan_classes, PLANNERS[planner], limit=args.limit
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
