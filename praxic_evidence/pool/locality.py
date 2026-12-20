"""Live allocation retention for decisions and same-worker dependencies.

These predictions keep a worker available while a parent or cache lookup
is outstanding. A committed claim is checked against the actual producer
in State, independently of any prediction made here.
"""

from collections import defaultdict
from itertools import chain

from .. import flow_cache


def _possible_owners(state, name):
    """A ready alias may still need the allocation that supplied its cache entry."""
    task = state.tasks[name]
    rule = state.policy.reuse.get(task.step["name"], state.policy.reuse.get("*", {}))
    if rule.get("mode") not in ("content", "named", "read_only"):
        return
    if "cache_name" in rule:
        cached = state.bindings.get(flow_cache.pool_slot(rule, None))
        if cached and (origin := cached["source"].get("task")) is not None:
            yield state._producer_worker(origin)
        return
    for key in state.content_slots.get(tuple(task.step["argv"]), ()):
        origin = state.bindings[key]["source"]["task"]
        if state.tasks[origin].resources.nodes != task.resources.nodes:
            continue
        attempt = state.nodes[origin]["attempts"][-1]
        wid = attempt["worker"]
        if state.workers[wid]["state"] != "active":
            continue
        # Test a possible hit using the producer's observations without
        # probing a different worker. The actual lookup still runs there.
        _, policy, candidate = state.identify(
            name,
            wid,
            attempt["cpus"],
            attempt["devices"],
            observed=attempt["request"]["observed"],
        )
        if not policy["missing"] and candidate == key:
            yield wid


def held(state):
    """Compute retention reasons once per journal prefix, only for live planning."""
    if state.hints.held is not None:
        return state.hints.held
    state.hints.held = result = defaultdict(list)
    # A decision may run on a different worker and return local children.
    # Keep the actual producer until the new dependencies are known.
    for name in state.expanding:
        if (wid := state._producer_worker(name)) is not None:
            result[wid].append(name)
    if not state.local:
        return result
    # Follow the affected edges only. A retry removes its task from failures.
    dead = set(state.failures)
    pending = list(dead)
    while pending:
        parent = pending.pop()
        for child in chain(state.consumers.get(parent, ()), state.waiters.get(parent, ())):
            if child not in dead:
                dead.add(child)
                pending.append(child)
    for upstream, consumers in state.local.items():
        status = state.nodes[upstream]["status"]
        if status == "succeeded":
            owners = [state._producer_worker(upstream)]
        elif status == "ready":
            owners = _possible_owners(state, upstream)
        else:
            continue
        for wid in owners:
            if wid is None:
                continue
            for name in consumers:
                status = state.nodes[name]["status"]
                if status in ("waiting", "ready", "blocked") and name not in dead:
                    result[wid].append(name)
    return result
