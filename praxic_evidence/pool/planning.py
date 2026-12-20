"""Translate live allocations and their shared queue to the scheduling policy."""

from __future__ import annotations

import platform
import secrets
import time
from collections import Counter, defaultdict
from dataclasses import replace

from .. import flow_cache
from ..engines import scheduling
from . import allocations, locality, observers
from .budget import SECOND


class Hints:
    """One live reader's disposable estimates. Offline verification has no hints."""

    def __init__(self):
        self.observed_workers = {}
        self.observed_ready = {}
        self.held = None
        self.followers = {}
        self.waiting_probes = {}
        self.capacities = {}
        self.peaks = Counter()
        self.durations = defaultdict(list)
        self.overheads = Counter()

    def accepted(self, event, state):
        """Learn only from committed events, including those won by other workers."""
        self.held = None
        self.followers.clear()
        self.waiting_probes.clear()
        name = event.get("task")
        if name is not None and name not in state.ready:
            self.observed_ready.pop(name, None)
        if event["op"] != "finish":
            return
        result = event["result"]
        if not result or "execution" not in result:
            return
        kind = state.tasks[name].step["name"]
        claim = state.nodes[name]["attempts"][-1]
        peak = result["peak_mib"]
        if event["outcome"] == "oom":
            peak = max(peak, 2 * claim["memory"])
        self.peaks[kind] = max(self.peaks[kind], peak)
        if event["outcome"] == "succeeded":
            elapsed = result["execution"]["elapsed_ns"]
            self.durations[kind].append(elapsed)
            cls = state.workers[event["worker"]]["class"]
            overhead = result["end"] - claim["mono"] - elapsed
            self.overheads[cls] = max(overhead, self.overheads[cls] // 2)


def assign(state, name, wid, cpus, devices):
    """Pick a live placement. Replay accepts any safe assignment."""
    r = state.resources(name)
    if len(cpus) < r.cores or len(devices) < r.gpu:
        return None
    free = set(cpus)
    nodes = [[c for c in group if c in free] for group in allocations.domains(state.workers[wid])]
    take = scheduling.split([len(group) for group in nodes], r.cores, r.numa)
    if take is None:
        return None
    return sorted(c for group, n in zip(nodes, take) for c in group[:n]), devices[: r.gpu]


def memory(state, name):
    r = state.resources(name)
    if state.nodes[name]["status"] == "deciding":
        return r.memory
    learned = state.hints.peaks[state.tasks[name].step["name"]]
    if r not in state.hints.capacities:
        state.hints.capacities[r] = max(w.memory for w in state.classes.values() if r.fits(w))
    maximum = state.hints.capacities[r]
    if (wid := state.pinned(name)) is not None:
        maximum = min(maximum, state.workers[wid]["memory"])
    return min(maximum, max(r.memory, learned))


def available_ns(state, worker, elapsed):
    """Live allowance for wrapper costs, separate from the allocation deadline."""
    left = worker["duration_ns"] - max(0, elapsed)
    if elapsed < SECOND and worker["last_mono"] == worker["start_mono"]:
        return max(0, left)
    overhead = state.hints.overheads[worker["class"]]
    reserve = ((overhead + SECOND - 1) // SECOND) * SECOND
    return max(0, left - reserve)


def _slot(state, wid, index, now, mono, held=()):
    w = state.workers[wid]
    groups = allocations.domains(w)
    node = {cpu: i for i, group in enumerate(groups) for cpu in group}

    def per_node(cpus):
        counts = [0] * len(groups)
        for cpu in cpus:
            counts[node[cpu]] += 1
        return tuple(counts)

    # For peers, advance the last reported elapsed time on the reader's clock.
    # Such estimates influence priority only. Admission uses the owner's clock.
    if mono is None:
        marker, since = state.hints.observed_workers.get(wid, (None, None))
        if marker != w["last_mono"]:
            state.hints.observed_workers[wid] = w["last_mono"], now
            since = now
        mono = w["last_mono"] + int((now - since) * SECOND)
    elapsed = mono - w["start_mono"]
    active = []
    for name, a in state.running.items():
        if a["worker"] != wid:
            continue
        task = state.tasks[name]
        estimate = task.resources.seconds if a["action"] == "execute" else 1
        start = now - max(0, mono - a["mono"]) / SECOND
        active.append(
            scheduling.RunningTask(
                name,
                task.step["name"],
                start,
                estimate,
                start + estimate,
                len(a["cpus"]),
                a["memory"],
                len(a["devices"]),
                a["exclusive"],
                per_node(a["cpus"]),
            )
        )
    cpus, devices, memory = state.free(wid)
    total = (len(w["cpus"]), w["memory"], len(w["devices"]))
    remaining = available_ns(state, w, elapsed) / SECOND
    return scheduling.SlotView(
        index,
        w["class"],
        total,
        (len(cpus), memory, len(devices)),
        not active,
        remaining,
        tuple(active),
        tuple(len(group) for group in groups),
        per_node(cpus),
        wid in held,
    )


def snapshot(state, *, owner=None, pending=(), exclude=(), local=False, budget=None):
    """Idle workers pull from one queue. They never reserve work on a peer's behalf."""
    now = time.monotonic()
    live = state.live
    tokens = [k for k, w in live.items() if w["state"] == "active"]
    draining = tuple(w["class"] for w in live.values() if w["state"] == "draining")
    if budget is None:
        budget = state.budget.max_allocations - len(state.workers) - len(pending)
    mono = time.monotonic_ns() if owner else None
    held = locality.held(state)
    slots = {
        i: _slot(state, wid, i, now, mono if wid == owner else None, held)
        for i, wid in enumerate(tokens)
    }
    ready = {}
    graph, estimates = {}, {}
    for name, task in state.waiting.items():
        graph[name], estimates[name] = tuple(task.dependencies), task.resources.seconds
    for name in state.ready:
        if name in exclude or state.stopped or not state.affordable(name):
            continue
        task = state.tasks[name]
        row = state.nodes[name]
        deps = tuple(task.dependencies)
        r = state.resources(name)
        eligible = None
        if r.host is not None and not (local and r.host == platform.node()):
            eligible = frozenset(
                i for i, key in enumerate(tokens) if state.workers[key]["host"] == r.host
            )
        deciding = row["status"] == "deciding"
        # A decision is ordinary Python. Only the command follows its upstream allocation.
        if not deciding and (pin := state.pinned(name)) is not None:
            here = frozenset(i for i, key in enumerate(tokens) if key == pin)
            eligible = here if eligible is None else eligible & here
        ready[name] = scheduling.TaskView(
            name,
            "@expand" if deciding else task.step["name"],
            r.seconds,
            r.cores,
            memory(state, name),
            r.gpu,
            r.exclusive,
            deps,
            state.hints.observed_ready.setdefault(name, now),
            len(row["attempts"]),
            0 if deciding else row["min_runtime"],
            eligible,
            numa=r.numa,
            worker_class=r.worker_class,
            nodes=r.nodes,
        )
    # A new allocation needs positive startup time. Use the same admission
    # boundary as Resources.fits when choosing among fresh live workers.
    classes = {name: replace(w, walltime=w.walltime - 1) for name, w in state.classes.items()}
    durations = {k: tuple(x / SECOND for x in v) for k, v in state.hints.durations.items()}
    return tokens, scheduling.State(
        now,
        ready,
        slots,
        graph,
        estimates,
        state.manifest["allocation_limit"],
        len(live),
        tuple((name, now + classes[name].queue_delay) for name in pending),
        classes,
        durations,
        draining_allocations=draining,
        remaining_allocations=max(0, budget),
    )


def _policy(state, *, planning=True):
    return scheduling.Policy(starvation_wait=state.manifest["starvation_seconds"], plan=planning)


def plan(state, pending=(), *, local_classes=None, budget=None):
    tokens, view = snapshot(state, pending=pending, local=local_classes is not None, budget=budget)
    if local_classes is not None:
        view = replace(view, classes={k: v for k, v in view.classes.items() if k in local_classes})
    decision = scheduling.decide(
        view, _policy(state, planning=not (state.stopped or state.complete))
    )
    return {
        "launch": list(decision.launch),
        "retire": [tokens[i] for i in decision.retire],
        "drain": [tokens[i] for i in decision.drain],
        "starts": [[tokens[i], name] for i, name in decision.starts],
        "unplaced": list(decision.unschedulable),
        "remaining_allocations": view.remaining_allocations,
    }


def _followers(state, wid, cpus, devices):
    """Find every in-flight match in one pass for this worker's free resources.

    The argv check is only an index for content slots. A named slot can
    have a pending writer with entirely different command arguments.
    """
    if not state.producing:
        return set()
    if wid in state.hints.followers:
        return state.hints.followers[wid]
    commands = {tuple(state.tasks[p].step["argv"]) for p in state.producing.values()}
    skipped = set()
    for name in state.ready:
        task = state.tasks[name]
        r = task.resources
        if (
            state.nodes[name]["status"] == "deciding"
            or (
                tuple(task.step["argv"]) not in commands
                and "cache_name"
                not in state.policy.reuse.get(task.step["name"], state.policy.reuse.get("*", {}))
            )
            or r.worker_class not in (None, state.workers[wid]["class"])
            or r.nodes != state.classes[state.workers[wid]["class"]].nodes
            or state.pinned(name) not in (None, wid)
            or (assigned := assign(state, name, wid, cpus, devices)) is None
        ):
            continue
        req, policy, key = state.identify(name, wid, *assigned)
        if (
            policy["cache"] != "off"
            and not policy["missing"]
            and flow_cache.pool_slot(req, key) in state.producing
        ):
            skipped.add(name)
    state.hints.followers[wid] = skipped
    return skipped


def proposal(state, wid, *, pending=(), exclude=()):
    """Offer one operation against exactly the current journal head."""
    if not state.ready or state.stopped:
        return None
    cpus, devices, memory = state.free(wid)
    mixed = len(state.classes) > 1
    if (not cpus or not memory) and not mixed:
        return None
    skipped = _followers(state, wid, cpus, devices).union(exclude)
    while len(skipped) < len(state.ready):
        size = len(skipped)
        event = _select(state, wid, cpus, devices, mixed, pending, skipped)
        if len(skipped) == size:
            return event
    return None


def _select(state, wid, cpus, devices, mixed, pending, skipped):
    tokens, view = snapshot(state, owner=wid, exclude=skipped, pending=pending)
    owner = tokens.index(wid)
    decision = scheduling.decide(view, _policy(state, planning=mixed))
    if owner in decision.drain or owner in decision.retire:
        return {"op": "drain", "worker": wid, "at": time.time_ns(), "reason": "class turnover"}
    starts = [name for i, name in decision.starts if i == owner]
    # Equivalent idle workers may both offer to take a queued item.
    # Only the winner of the journal race can launch it.
    if not starts and view.slots[owner].idle:
        peers = {
            name
            for i, name in decision.starts
            if view.slots[i].worker_class == view.slots[owner].worker_class
        }
        if peers:
            alone = replace(view, slots={owner: view.slots[owner]})
            own = scheduling.decide(alone, _policy(state, planning=False))
            starts = [name for _, name in own.starts if name in peers]
    if not starts:
        return None
    name = starts[0]
    r = state.resources(name)
    assigned = assign(state, name, wid, cpus, devices)
    if assigned is None:
        skipped.add(name)
        return None
    observation = None
    task = state.tasks[name]
    if state.nodes[name]["status"] != "deciding" and (
        names := observers.selected(state.policy, task)
    ):
        key = observers.assignment(wid, name, *assigned)
        observation = state.hints.waiting_probes.get(key)
        if observation is None:
            observation = observers.collect(
                names, task, assigned[0], state.manifest["programs"], blobs=state.observation_blobs
            )
    event, req, _ = state.offer(
        name, wid, *assigned, memory=view.ready[name].memory, observation=observation
    )
    if event is None:
        # Exclusions for shared tickets are local to this pass. A match with
        # a producer in this journal is valid until an assignment can change.
        state.hints.followers[wid].add(name)
        skipped.add(name)
        return None
    mono = time.monotonic_ns()
    w = state.workers[wid]
    if available_ns(state, w, mono - w["start_mono"]) < r.seconds * SECOND:
        return None
    event.update(at=time.time_ns(), mono=mono)
    if event["op"] == "start":
        event["token"] = secrets.token_hex(16)
        claim = dict(event, **state.timeout_limits(event, req))
        event["timeout_ms"] = state.budget.propose_timeout(
            claim, state.tasks[name].resources, state.budget.parallelism(state, claim)
        )
    return event
