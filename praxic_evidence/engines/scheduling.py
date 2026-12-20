"""Pure placement and worker planning for real and simulated allocations.

Each decision uses one snapshot. The caller owns admission, retirement and
the atomic claim of each task. All estimates are in seconds on the caller's
clock and resources are (cores, memory, GPUs).

The policy promotes the oldest starved task per compatible worker, then
favors constrained requests and long dependency paths. A request that must
wait can reserve a future start. Other work can finish before that start or
fit beside it. Overrun history informs admission near a walltime boundary.

The planner distributes a finite allocation budget by class demand and
worker-seconds of work. Pending jobs hold slots. A busy worker marked for
draining continues to count against the cap until it actually retires.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

Resources = tuple[float, float, float]
"""Cores, memory and GPUs."""


@dataclass(frozen=True)
class WorkerClass:
    """A kind of worker the pool can request."""

    name: str
    cores: float
    memory: float
    gpu: float = 0
    walltime: float = 120
    queue_delay: float = 0
    numa_cores: float | None = None
    """CPUs every allocation of this class guarantees on one NUMA node.
    ``None`` promises only a single CPU, enough for a one-core NUMA task."""
    max_concurrent: int | None = None
    nodes: int = 1
    python: str | None = None
    """Interpreter path on this class's hosts, independent of the submitter."""
    # Slurm request options. Other suppliers ignore them.
    account: str | None = None
    qos: str | None = None
    gpu_type: str | None = None
    gpus_per_task: bool = False
    constraint: str | None = None
    exclusive_node: bool = False
    installed: bool = False
    """Use Praxic installed in the class Python environment on Slurm nodes."""


@dataclass(frozen=True)
class TaskView:
    """A task whose inputs are ready.

    ``estimate`` is the caller's runtime estimate. ``released_at`` is when it
    became ready, for waits and starvation. ``attempts`` counts earlier lost or
    evicted runs and ``min_runtime`` the longest of them that walltime cut
    short. ``eligible`` restricts the task to these worker ids, for example
    workers holding its inputs. ``None`` allows any worker. ``worker_class``
    restricts it to live and new workers of one class. ``numa`` requires all
    of its cores on one NUMA node of the worker.
    """

    id: str
    kind: str
    estimate: float
    cores: float
    memory: float
    gpu: float
    exclusive: bool
    parents: tuple[str, ...]
    released_at: float
    attempts: int = 0
    min_runtime: float = 0.0
    eligible: frozenset[int] | None = None
    numa: bool = False
    worker_class: str | None = None
    nodes: int = 1
    """Nodes per worker. Only workers of classes with exactly this many run it."""


@dataclass(frozen=True)
class RunningTask:
    """A task running on a worker, as the controller last saw it."""

    id: str
    kind: str
    started_at: float
    estimate: float
    estimated_end: float
    cores: float
    memory: float
    gpu: float
    exclusive: bool
    domains: tuple[float, ...] = ()
    """Cores it holds on each NUMA node of its worker, when known."""


@dataclass(frozen=True)
class SlotView:
    """A live worker.

    ``free`` is what a new task may use now (all zero while an exclusive task
    runs). ``idle`` means nothing runs there. ``remaining`` is its walltime left.
    ``domains`` and ``free_domains`` give total and free cores per NUMA node.
    Empty tuples describe one node. ``pinned`` marks a worker that unfinished
    work must run on, so planning neither retires it nor gives its seat away.
    """

    id: int
    worker_class: str
    total: Resources
    free: Resources
    idle: bool
    remaining: float
    running: tuple[RunningTask, ...] = ()
    domains: tuple[float, ...] = ()
    free_domains: tuple[float, ...] = ()
    pinned: bool = False


@dataclass(frozen=True)
class State:
    """One snapshot for ``decide``.

    ``ready`` maps task ids to tasks that may start now. ``slots`` maps worker
    ids to live workers. ``graph`` maps every known unfinished task, ready or
    waiting, to its parents. Finished parents may appear only as parent ids.
    Omit dynamic tasks until they are known. ``known_estimates`` gives estimates
    for graph tasks. ``allocation_limit`` caps live plus pending workers and may
    change between calls. ``pending_allocations`` lists ``(class, expected
    start)`` for requested workers. ``observed_durations`` maps a task kind to
    completed run times. ``draining_allocations`` gives the classes of active
    allocations no longer accepting tasks, which are absent from ``slots``.
    ``remaining_allocations`` is the lifetime budget left for new requests,
    after counting pending workers.
    """

    now: float
    ready: dict[str, TaskView]
    slots: dict[int, SlotView]
    graph: dict[str, tuple[str, ...]]
    known_estimates: dict[str, float]
    allocation_limit: int
    active_allocations: int
    pending_allocations: tuple[tuple[str, float], ...] = ()
    classes: dict[str, WorkerClass] = field(default_factory=dict)
    observed_durations: dict[str, tuple[float, ...]] = field(default_factory=dict)
    draining_allocations: tuple[str, ...] = ()
    remaining_allocations: int | None = None


@dataclass(frozen=True)
class Decision:
    """``starts`` holds ``(worker id, task id)`` pairs, ``launch`` class names
    to request and ``retire`` idle worker ids to stop. ``unschedulable`` lists
    ready tasks that fit no live worker or class. A worker in ``drain`` should
    finish its current work and then give up its slot."""

    starts: tuple[tuple[int, str], ...] = ()
    launch: tuple[str, ...] = ()
    retire: tuple[int, ...] = ()
    unschedulable: tuple[str, ...] = ()
    drain: tuple[int, ...] = ()


@dataclass(frozen=True)
class Policy:
    """Tuning knobs. The defaults suit tasks of seconds to hours."""

    starvation_wait: float = 60.0
    retry_growth: float = 1.5
    useful_seconds: float = 1.0
    max_reservations: int | None = None
    plan: bool | None = None
    keep_idle_for_dynamic: bool = True
    default_estimate: float = 1.0
    overdue_seconds: float = 1.0


DEFAULT_POLICY = Policy()


def decide(state: State, policy: Policy = DEFAULT_POLICY) -> Decision:
    """Choose starts, worker requests and retirements for one snapshot."""
    view = _View(state, policy)
    planning = policy.plan if policy.plan is not None else bool(state.classes)
    launch: list[str] = []
    retire: list[int] = []
    drain: set[int] = set()
    if planning:
        launch, retire, drain = _plan(view)
    blocked = set(retire) | drain
    starts = _place(view, {i: s for i, s in state.slots.items() if i not in blocked})
    return Decision(
        starts=tuple(starts),
        launch=tuple(launch),
        retire=tuple(retire),
        unschedulable=tuple(sorted(view.unschedulable())),
        drain=tuple(sorted(drain)),
    )


def fits_class(task: TaskView, worker_class: WorkerClass, estimate: float | None = None) -> bool:
    """Whether a fresh worker of this class can run the task within its walltime."""
    need = task.estimate if estimate is None else estimate
    return (
        task.worker_class in (None, worker_class.name)
        and task.nodes == worker_class.nodes
        and _covers(_class_total(worker_class), _need(task))
        and (not task.numa or task.cores <= numa_capacity(worker_class))
        and need <= worker_class.walltime
    )


def numa_capacity(worker_class: WorkerClass) -> float:
    """The largest single-node CPU request a class promises to satisfy."""
    if worker_class.numa_cores is None:
        return min(1, worker_class.cores)
    return worker_class.numa_cores


def split(free, need, single):
    """Cores to take from each NUMA node, or ``None`` if they do not fit.

    Prefer the fullest node that holds the whole request, which keeps large
    nodes free for single-node work. Otherwise take from the nodes with the
    most free cores first, unless the request must stay on one node. Real CPU assignment and
    simulated placement use this same rule.
    """
    order = sorted(range(len(free)), key=lambda i: (free[i], i))
    take = [0] * len(free)
    for i in order:
        if free[i] >= need:
            take[i] = need
            return take
    if single:
        return None
    left = need
    for i in reversed(order):
        part = min(free[i], left)
        take[i] = part
        left -= part
        if left <= 0:
            return take
    return None


def _domains(slot: SlotView) -> list[float]:
    return list(slot.domains) if slot.domains else [slot.total[0]]


def _free_domains(slot: SlotView) -> list[float]:
    return list(slot.free_domains) if slot.free_domains else [slot.free[0]]


def _numa_fits(task, domains) -> bool:
    return not task.numa or max(domains, default=0) >= task.cores


def _need(task) -> Resources:
    return (task.cores, task.memory, task.gpu)


def _class_total(worker_class: WorkerClass) -> Resources:
    return (worker_class.cores, worker_class.memory, worker_class.gpu)


def _covers(have, need) -> bool:
    return need[0] <= have[0] and need[1] <= have[1] and need[2] <= have[2]


def _concurrency(task, total: Resources) -> int:
    """How many copies of a task fit side by side on one worker."""
    if task.exclusive:
        return 1
    copies = [math.floor(h / n) for n, h in zip(_need(task), total) if n > 0]
    return max(1, min(copies, default=1))


class _View:
    """Derived facts about one snapshot."""

    def __init__(self, state: State, policy: Policy):
        self.state = state
        self.policy = policy
        self.now = state.now
        visible = defaultdict(float)
        for task in state.ready.values():
            visible[task.kind] = max(visible[task.kind], task.estimate)
        for slot in state.slots.values():
            for run in slot.running:
                visible[run.kind] = max(visible[run.kind], run.estimate)
        # A kind is underestimated when every completed run outlasted every estimate.
        self.learned = {
            kind: max(runs)
            for kind, runs in state.observed_durations.items()
            if runs and kind in visible and min(runs) > visible[kind]
        }
        self.eff = {key: self._effective(task) for key, task in state.ready.items()}
        self.level = self._bottom_levels()

    def _effective(self, task: TaskView) -> float:
        learned = self.learned.get(task.kind, 0.0)
        if not task.min_runtime and learned <= task.estimate:
            return task.estimate
        # History guides placement. A slower peer or an unrelated class with
        # a long walltime must not rule out every fresh worker for this task.
        fresh = max(
            (c.walltime for c in self.state.classes.values() if fits_class(task, c)),
            default=None,
        )
        if fresh is not None:
            learned = min(learned, fresh)
        retry = task.min_runtime * self.policy.retry_growth
        if task.min_runtime and fresh is None:
            fresh = max(
                (s.remaining for s in self.state.slots.values() if self.holds(task, s)),
                default=math.inf,
            )
        if fresh is not None:
            retry = min(retry, fresh)
        return max(task.estimate, task.min_runtime, learned, retry)

    def running_end(self, run: RunningTask) -> float:
        end = run.estimated_end
        if run.kind in self.learned:
            end = max(end, run.started_at + self.learned[run.kind])
        return max(end, self.now + self.policy.overdue_seconds) if end <= self.now else end

    def _bottom_levels(self) -> dict[str, float]:
        state = self.state
        if not state.graph:
            # Ready tasks cannot have outstanding dependencies on each other.
            return self.eff
        parents = {key: tuple(task.parents) for key, task in state.ready.items()}
        parents.update(state.graph)
        children = defaultdict(list)
        for node, ups in parents.items():
            for parent in ups:
                if parent in parents:
                    children[parent].append(node)
        waiting = {node: len(children[node]) for node in parents}
        stack = [node for node, count in waiting.items() if count == 0]
        level = {}
        while stack:
            node = stack.pop()
            own = self.eff.get(node)
            if own is None:
                own = state.known_estimates.get(node, self.policy.default_estimate)
            level[node] = own + max((level[c] for c in children[node]), default=0.0)
            for parent in parents[node]:
                if parent in waiting:
                    waiting[parent] -= 1
                    if waiting[parent] == 0:
                        stack.append(parent)
        for node in parents:  # Nodes on a cycle keep their own estimate.
            level.setdefault(node, self.eff.get(node, state.known_estimates.get(node, 0.0)))
        return level

    def allowed(self, task: TaskView, slot: SlotView) -> bool:
        return (task.eligible is None or slot.id in task.eligible) and task.worker_class in (
            None,
            slot.worker_class,
        )

    def holds(self, task: TaskView, slot: SlotView) -> bool:
        """Whether the worker's whole capacity and NUMA layout admit the task."""
        known = self.state.classes.get(slot.worker_class)
        return (
            self.allowed(task, slot)
            and task.nodes == (known.nodes if known else 1)
            and _covers(slot.total, _need(task))
            and _numa_fits(task, _domains(slot))
        )

    def could_fit(self, task: TaskView, slot: SlotView) -> bool:
        """Whether the worker can ever run the task, ignoring current use."""
        return self.eff[task.id] <= slot.remaining and self.holds(task, slot)

    def fits_now(self, task: TaskView, slot: SlotView) -> bool:
        return (
            _covers(slot.free, _need(task))
            and (slot.idle or not task.exclusive)
            and _numa_fits(task, _free_domains(slot))
            and self.could_fit(task, slot)
        )

    def unschedulable(self) -> list[str]:
        classes = self.state.classes.values()
        result = []
        for key, task in self.state.ready.items():
            if any(self.could_fit(task, s) for s in self.state.slots.values()):
                continue
            if task.eligible is None and any(fits_class(task, c, self.eff[key]) for c in classes):
                continue
            result.append(key)
        return result


@dataclass
class _Hold:
    shadow: float
    task: TaskView


@dataclass
class _Slot:
    view: SlotView
    free: list[float]
    idle: bool
    releases: list[tuple[float, Resources, list[float]]]
    domains: list[float]
    hold: _Hold | None = None

    def preserves_hold(self, task, end, taken):
        """Long backfills must leave a feasible placement at the reserved time."""
        if self.hold is None or end <= self.hold.shadow:
            return True
        waiting = self.hold.task
        if waiting.exclusive or task.exclusive:
            return False
        free, _, domains = self.free_at(self.hold.shadow)
        after = [f - n for f, n in zip(free, _need(task))]
        remaining = [d - t for d, t in zip(domains, taken)]
        return _covers(after, _need(waiting)) and _numa_fits(waiting, remaining)

    def free_at(self, when: float) -> tuple[list[float], bool, list[float]]:
        """Free resources and cores per NUMA node at a future time, from estimated finishes."""
        free = list(self.free)
        domains = list(self.domains)
        idle = True
        for end, need, cores in self.releases:
            if end <= when:
                free = [f + n for f, n in zip(free, need)]
                domains = [d + c for d, c in zip(domains, cores)]
            else:
                idle = False
        totals = _domains(self.view)
        return (
            [min(f, t) for f, t in zip(free, self.view.total)],
            idle,
            [min(d, t) for d, t in zip(domains, totals)],
        )


def _order(view: _View, slots: dict[int, SlotView]) -> list[str]:
    now = view.now
    live = list(slots.values())
    feasible: dict[tuple, int] = {}
    promoted = set()
    waiting = sorted(
        (task.released_at, task.id)
        for task in view.state.ready.values()
        if now - task.released_at >= view.policy.starvation_wait
    )
    available = dict(slots)
    for _, name in waiting:
        if not available:
            break
        task = view.state.ready[name]
        for sid, slot in available.items():
            if view.could_fit(task, slot):
                promoted.add(name)
                del available[sid]
                break

    def key(item):
        name, task = item
        if name in promoted:
            return (0, task.released_at, name)
        shape = (_need(task), task.eligible, task.worker_class, task.numa, task.nodes)
        if shape not in feasible:
            feasible[shape] = sum(1 for s in live if view.holds(task, s))
        constrained = 0 < feasible[shape] < len(live)
        return (1, not constrained, -view.level.get(name, 0.0), task.released_at, name)

    return [name for name, _ in sorted(view.state.ready.items(), key=key)]


def _place(view: _View, slots: dict[int, SlotView]) -> list[tuple[int, str]]:
    now = view.now
    work = {}
    for sid, slot in slots.items():
        totals = _domains(slot)
        releases = []
        for run in slot.running:
            if run.exclusive:
                cores = totals
            elif not slot.domains:
                cores = [run.cores]
            elif len(run.domains) == len(totals):
                cores = list(run.domains)
            else:
                cores = [0.0] * len(totals)  # Unknown layout: assume nothing returns.
            releases.append(
                (view.running_end(run), slot.total if run.exclusive else _need(run), cores)
            )
        work[sid] = _Slot(slot, list(slot.free), slot.idle, releases, _free_domains(slot))
    limit = view.policy.max_reservations
    limit = len(work) if limit is None else limit
    holds = 0
    starts = []
    # Placement only tightens: a task fails wherever an equal-shaped shorter one failed.
    no_start: dict[tuple, float] = {}
    no_hold: dict[tuple, float] = {}
    for name in _order(view, slots):
        task = view.state.ready[name]
        need = _need(task)
        estimate = view.eff[name]
        shape = (need, task.exclusive, task.eligible, task.worker_class, task.numa, task.nodes)
        if estimate >= no_start.get(shape, math.inf) and (
            holds >= limit or estimate >= no_hold.get(shape, math.inf)
        ):
            continue
        end = now + estimate
        options = []
        for sid, slot in work.items():
            if not _covers(slot.free, need) or (task.exclusive and not slot.idle):
                continue
            if not view.could_fit(task, slot.view):
                continue
            taken = split(slot.domains, task.cores, task.numa)
            if taken is None or not slot.preserves_hold(task, end, taken):
                continue
            total = slot.view.total
            fit = (total[2] - task.gpu, total[1], slot.free[0] - task.cores, slot.view.remaining)
            options.append((fit, sid, taken))
        if options:
            _, sid, taken = min(options)
            slot = work[sid]
            consumed = slot.view.total if task.exclusive else need
            slot.free = (
                [0.0, 0.0, 0.0] if task.exclusive else [f - n for f, n in zip(slot.free, need)]
            )
            if task.exclusive:
                taken = _domains(slot.view)
                slot.domains = [0.0] * len(taken)
            else:
                slot.domains = [d - t for d, t in zip(slot.domains, taken)]
            slot.idle = False
            slot.releases.append((end, consumed, taken))
            starts.append((sid, name))
            continue
        no_start[shape] = min(estimate, no_start.get(shape, math.inf))
        if holds >= limit:
            continue
        best = None
        for sid, slot in work.items():
            if slot.hold or not view.holds(task, slot.view):
                continue
            for when in sorted({now, *(e for e, _, _ in slot.releases if e > now)}):
                if estimate > slot.view.remaining - (when - now):
                    break
                free, idle, domains = slot.free_at(when)
                if (
                    _covers(free, need)
                    and (idle or not task.exclusive)
                    and split(domains, task.cores, task.numa) is not None
                ):
                    if best is None or (when, sid) < best:
                        best = (when, sid)
                    break
        if best is not None:
            when, sid = best
            work[sid].hold = _Hold(when, task)
            holds += 1
        else:
            no_hold[shape] = min(estimate, no_hold.get(shape, math.inf))
    return starts


def _plan(view: _View) -> tuple[list[str], list[int], set[int]]:
    state, policy, now = view.state, view.policy, view.now
    classes = state.classes
    slots = state.slots
    cap = state.allocation_limit
    live = max(state.active_allocations, len(slots) + len(state.draining_allocations))
    live += len(state.pending_allocations)
    budget = state.remaining_allocations

    def cost(c: WorkerClass):
        return (c.gpu, c.memory, c.cores, c.queue_delay, c.name)

    def delay(name: str) -> float:
        return classes[name].queue_delay if name in classes else 0.0

    def expiring(slot: SlotView) -> bool:
        return slot.remaining < delay(slot.worker_class) + policy.useful_seconds

    # Pending and useful workers satisfy demand. Draining and expiring
    # workers still occupy their class seats until they actually leave.
    have = Counter(name for name, _ in state.pending_allocations)
    unavailable = Counter(state.draining_allocations)
    for slot in slots.values():
        counts = unavailable if expiring(slot) else have
        counts[slot.worker_class] += 1
    capacity = {
        c.name: max(0, c.max_concurrent - unavailable[c.name])
        for c in classes.values()
        if c.max_concurrent is not None
    }

    # Demand per cheapest class, in worker-seconds and simultaneous workers.
    load: dict[str, float] = defaultdict(float)
    width: dict[str, float] = defaultdict(float)
    oldest: dict[str, float] = {}
    queued: dict[str, list[float]] = defaultdict(list)
    unserved: set[str] = set()
    pending_classes = [classes[name] for name, _ in state.pending_allocations if name in classes]
    for key, task in state.ready.items():
        if task.eligible is not None:
            continue
        estimate = view.eff[key]
        options = [
            c
            for c in classes.values()
            if capacity.get(c.name) != 0 and fits_class(task, c, estimate)
        ]
        if not options:
            continue
        best = min(options, key=cost)
        copies = _concurrency(task, _class_total(best))
        load[best.name] += estimate / copies
        width[best.name] += 1 / copies
        queued[best.name].append(estimate)
        oldest[best.name] = max(oldest.get(best.name, 0.0), now - task.released_at)
        servable = any(view.could_fit(task, s) for s in slots.values()) or any(
            fits_class(task, c, estimate) for c in pending_classes
        )
        if not servable:
            unserved.add(best.name)
    for slot in slots.values():
        if slot.worker_class not in classes:
            continue
        for run in slot.running:
            copies = _concurrency(run, slot.total)
            load[slot.worker_class] += (view.running_end(run) - now) / copies
            width[slot.worker_class] += 1 / copies

    target = {}
    for name, work in load.items():
        if work <= 0 or capacity.get(name) == 0:
            continue
        typical = sum(queued[name]) / len(queued[name]) if queued[name] else 0.0
        by_work = math.ceil(work / (delay(name) + max(policy.useful_seconds, typical)))
        target[name] = max(1, min(math.ceil(width[name] - 1e-9), by_work))
        if name in capacity:
            target[name] = min(target[name], capacity[name])

    # Seats under the cap: one per class with demand, then largest work per worker.
    def seat_key(name):
        starving = name in unserved and oldest.get(name, 0.0) >= policy.starvation_wait
        return (not starving, have[name] == 0, -oldest.get(name, 0.0), name)

    seats: Counter[str] = Counter()
    seat_limit = cap if budget is None else min(cap, have.total() + budget)
    for name in sorted(target, key=seat_key):
        if seats.total() < seat_limit:
            seats[name] = 1
    while seats.total() < seat_limit:
        options = [n for n in target if seats[n] < target[n]]
        if not options:
            break
        best = max(options, key=lambda n: (load[n] / (seats[n] + 1), n))
        seats[best] += 1

    usable_now = {
        sid: any(view.fits_now(t, s) for t in state.ready.values()) for sid, s in slots.items()
    }
    count = Counter(have)
    retire: list[int] = []
    drain: set[int] = set()
    launch: list[str] = []

    def release(slot: SlotView) -> None:
        if not expiring(slot):
            count[slot.worker_class] -= 1

    def served(slot: SlotView) -> bool:
        """Whether a worker has run long enough to give up its seat to another class."""
        if slot.worker_class not in classes:
            return True
        age = classes[slot.worker_class].walltime - slot.remaining
        return age >= policy.starvation_wait

    def last_end(slot: SlotView) -> float:
        return max((view.running_end(run) for run in slot.running), default=now)

    # A lowered cap retires idle workers first, then drains those finishing soonest.
    excess = live - cap
    if excess > 0:
        idle = sorted(
            (s for s in slots.values() if s.idle),
            key=lambda s: (s.pinned, usable_now[s.id], s.remaining, s.id),
        )
        retire = [s.id for s in idle[:excess]]
        busy = sorted(
            (s for s in slots.values() if not s.idle),
            key=lambda s: (s.pinned, last_end(s), s.id),
        )
        drain = {s.id for s in busy[: excess - len(retire)]}
        return launch, retire, drain

    free = cap - live
    for name in [n for n in sorted(target, key=seat_key) for _ in range(seats[n] - count[n])]:
        if budget is not None and len(launch) + len(drain) >= budget:
            break
        if free > 0:
            launch.append(name)
            count[name] += 1
            free -= 1
            continue
        # Free a seat: any deficit may take an idle worker with nothing to run, but only
        # a class no live or pending worker can serve may retire usable or drain busy ones.
        spare = [
            s
            for s in slots.values()
            if s.id not in retire
            and s.id not in drain
            and not s.pinned
            and (expiring(s) or count[s.worker_class] > seats[s.worker_class])
            and (served(s) or (s.idle and not usable_now[s.id]))
        ]
        urgent = name in unserved
        idle = sorted(
            (s for s in spare if s.idle and (urgent or not usable_now[s.id])),
            key=lambda s: (usable_now[s.id], not expiring(s), s.remaining, s.id),
        )
        if idle:
            retire.append(idle[0].id)
            release(idle[0])
            launch.append(name)
            count[name] += 1
            continue
        busy = sorted((s for s in spare if not s.idle), key=lambda s: (last_end(s), s.id))
        if busy and urgent:
            drain.add(busy[0].id)
            release(busy[0])

    # Retire idle workers that no ready or known waiting task can use.
    shortest_waiting = min(
        (
            state.known_estimates.get(n, policy.default_estimate)
            for n in state.graph
            if n not in state.ready
        ),
        default=math.inf,
    )
    anything_running = any(s.running for s in slots.values())
    for slot in slots.values():
        if not slot.idle or slot.pinned or slot.id in retire or usable_now[slot.id]:
            continue
        if shortest_waiting <= slot.remaining:
            continue
        if policy.keep_idle_for_dynamic and anything_running and not expiring(slot):
            continue
        retire.append(slot.id)
    return launch, retire, drain
