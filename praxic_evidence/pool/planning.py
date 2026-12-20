"""Translate live allocations and their shared queue to the scheduling policy."""

from __future__ import annotations

import platform
import secrets
import time
from dataclasses import replace

from ..engines import scheduling
from .state import SECOND


def _slot(state, wid, index, now, mono):
    w = state.workers[wid]
    active = []
    for name, a in state.running.items():
        if a["worker"] != wid:
            continue
        task = state.tasks[name]
        estimate = task.resources.seconds if a["action"] == "execute" else 1
        start = a["at"] / SECOND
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
            )
        )
    cpus, devices, memory = state.free(wid)
    total = (len(w["cpus"]), w["memory"], len(w["devices"]))
    # Only the owning worker can use its monotonic clock for the admission check.
    elapsed = mono - w["start_mono"] if mono else int(now * SECOND) - w["started_ns"]
    remaining = state.available_ns(w, elapsed) / SECOND
    return scheduling.SlotView(
        index,
        w["class"],
        total,
        (len(cpus), memory, len(devices)),
        not active,
        remaining,
        tuple(active),
    )


def snapshot(state, *, owner=None, pending=(), exclude=(), local=False):
    """Idle workers pull from one queue. They never reserve work on a peer's behalf."""
    now = time.time()
    tokens = [k for k, w in state.live.items() if w["state"] == "active"]
    mono = time.monotonic_ns() if owner else None
    slots = {
        i: _slot(state, wid, i, now, mono if wid == owner else None) for i, wid in enumerate(tokens)
    }
    ready = {}
    graph, estimates = {}, {}
    for name, task in state.waiting.items():
        graph[name], estimates[name] = tuple(task.dependencies), task.resources.seconds
    for name in state.ready:
        if name in exclude or state.stopped:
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
        ready[name] = scheduling.TaskView(
            name,
            "@expand" if deciding else task.step["name"],
            r.seconds,
            r.cores,
            state.memory(name),
            r.gpu,
            r.exclusive,
            deps,
            (row["released_ns"] or int(now * SECOND)) / SECOND,
            len(row["attempts"]),
            0 if deciding else row["min_runtime"],
            eligible,
        )
    # A new allocation needs positive startup time. Use the same admission
    # boundary as Resources.fits when choosing among fresh live workers.
    classes = {name: replace(w, walltime=w.walltime - 1) for name, w in state.classes.items()}
    durations = {k: tuple(x / SECOND for x in v) for k, v in state.durations.items()}
    return tokens, scheduling.State(
        now,
        ready,
        slots,
        graph,
        estimates,
        state.manifest["allocation_limit"],
        len(state.live),
        tuple((name, now + classes[name].queue_delay) for name in pending),
        classes,
        durations,
    )


def _policy(state, *, planning=True):
    return scheduling.Policy(starvation_wait=state.manifest["starvation_seconds"], plan=planning)


def plan(state, pending=(), *, local_classes=None):
    tokens, view = snapshot(state, pending=pending, local=local_classes is not None)
    if local_classes is not None:
        view = replace(view, classes={k: v for k, v in view.classes.items() if k in local_classes})
    decision = scheduling.decide(view, _policy(state))
    budget = state.manifest["max_allocations"] - len(state.workers) - len(pending)
    return {
        "launch": list(decision.launch[: max(0, budget)]) if not state.complete else [],
        "retire": [tokens[i] for i in decision.retire],
        "drain": [tokens[i] for i in decision.drain],
        "starts": [[tokens[i], name] for i, name in decision.starts],
        "unplaced": list(decision.unschedulable),
        "remaining_allocations": max(0, budget),
    }


def _followers(state, wid, cpus, devices):
    """Find every in-flight match in one pass for this worker's free resources.

    The argv check is only an index. A task may wait only after comparing
    its complete identity on this particular CPU and device assignment.
    """
    if not state.producing:
        return set()
    if wid in state.followers:
        return state.followers[wid]
    commands = {tuple(state.tasks[p].step["argv"]) for p in state.producing.values()}
    skipped = set()
    for name in state.ready:
        task = state.tasks[name]
        r = task.resources
        if (
            state.nodes[name]["status"] == "deciding"
            or tuple(task.step["argv"]) not in commands
            or r.cores > len(cpus)
            or r.gpu > len(devices)
        ):
            continue
        _, policy, key = state.identify(name, wid, cpus[: r.cores], devices[: r.gpu])
        if policy["cache"] != "off" and not policy["missing"] and key in state.producing:
            skipped.add(name)
    state.followers[wid] = skipped
    return skipped


def proposal(state, wid, *, pending=()):
    """Offer one operation against exactly the current journal head."""
    if not state.ready or state.stopped:
        return None
    cpus, devices, memory = state.free(wid)
    mixed = len(state.classes) > 1
    if (not cpus or not memory) and not mixed:
        return None
    skipped = _followers(state, wid, cpus, devices)
    if len(skipped) == len(state.ready):
        return None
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
    event, _, _ = state.offer(name, wid, cpus, devices)
    if event["op"] == "start":
        event["token"] = secrets.token_hex(16)
    mono = time.monotonic_ns()
    w = state.workers[wid]
    if state.available_ns(w, mono - w["start_mono"]) < r.seconds * SECOND:
        return None
    return dict(event, at=time.time_ns(), mono=mono)
