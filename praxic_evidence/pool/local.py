"""Supply disjoint local allocations as work becomes ready.

Only the launcher owns subprocess handles. All choices of tasks, including
dynamic decisions and recovery, use the same workers as a Slurm deployment.
"""

from __future__ import annotations

import os
import secrets
import time

from ..engines import payload
from ..records import require
from . import planning, runtime, slurm


def _limits(pool, cpus, devices, memory):
    allowed = os.sched_getaffinity(0)
    if mask := pool.manifest["policy"]["placement"].get("cpus"):
        allowed &= set(mask)
    cpus = sorted(allowed if cpus is None else cpus)
    require(
        all(type(c) is int for c in cpus) and len(set(cpus)) == len(cpus) and set(cpus) <= allowed,
        "Invalid local CPU mask",
    )
    if devices is None:
        devices = payload.inherited_devices(os.environ.get("CUDA_VISIBLE_DEVICES"))
    payload.environment(
        len(cpus), devices, thread_variables=pool.manifest["execution"]["thread_variables"]
    )
    bound = payload.memory_limit_mib()
    if memory is not None:
        require(type(memory) is int and memory > 0, "Invalid local memory limit")
        bound = memory if bound is None else min(memory, bound)
    return cpus, devices, bound


def _mask(wc, cpus, nodes):
    """CPUs for one worker on as few NUMA nodes as possible, keeping its class promise."""
    mask = runtime.pick_cpus(cpus, wc.cores, nodes) if len(cpus) >= wc.cores else None
    if (
        mask
        and wc.numa_cores is not None
        and max(len(g) for _, g in runtime.numa_layout(mask, nodes)) < wc.numa_cores
    ):
        return None
    return mask


def _fits(wc, cpus, devices, memory, nodes=None):
    return (
        _mask(wc, cpus, nodes or {}) is not None
        and wc.gpu <= len(devices)
        and (memory is None or wc.memory <= memory)
    )


def _reserve(classes, limits, allocations, wanted, *, explicit, count=None, nodes=None):
    """Check a full local launch batch before the first subprocess starts."""
    cpus, devices, ram = limits
    available, free = set(cpus), list(devices)
    for wc, mask, visible in allocations.values():
        available.difference_update(mask)
        free = [d for d in free if d not in visible]
        if ram is not None:
            ram -= wc.memory
    launches = []
    for name in wanted:
        if len(launches) == count:
            break
        require(name in classes, f"Unknown class {name}")
        wc = classes[name]
        require(wc.nodes == 1, f"Worker class {name} spans nodes. Submit it to Slurm.")
        if wc.max_concurrent is not None:
            used = sum(c.name == name for c, _, _ in (*allocations.values(), *launches))
            if used >= wc.max_concurrent:
                require(not explicit, f"Worker class {name} exceeds its concurrent limit")
                continue
        if not _fits(wc, available, free, ram, nodes):
            require(not explicit, "Local allocations exceed available CPUs, memory or GPUs")
            continue
        mask = _mask(wc, available, nodes or {})
        available.difference_update(mask)
        if ram is not None:
            ram -= wc.memory
        launches.append((wc, mask, free[: wc.gpu]))
        free = free[wc.gpu :]
    return launches


def run(pool, workers, cpus, devices, memory, *, timeout=None):
    require(timeout is None or (type(timeout) is int and timeout > 0), "Invalid local timeout")
    deadline = None if timeout is None else time.monotonic() + timeout
    limits = _limits(pool, cpus, devices, memory)
    cap = pool.manifest["allocation_limit"]
    if workers is not None:
        workers = list(workers)
        require(0 < len(workers) <= cap, "Invalid worker count")
    journal = pool.journal()
    state = journal.refresh(check=True)
    runtime.recover(pool, journal)
    if state.complete or state.stopped:
        return pool.status(_journal=journal)
    require(not state.live, "Workers are still active", "pool_busy")
    queued, budget = slurm.pending(pool, state.workers, state.budget.max_allocations)
    require(not queued, "Outstanding Slurm jobs still hold allocations", "pool_busy")
    if not budget:
        return pool.status(_journal=journal)

    nodes = runtime.host_numa()
    layout = [[n, nodes[n]] for n in sorted(nodes)] or None
    # A multi-node class needs a Slurm job, never a local process.
    eligible = {
        name for name, wc in state.classes.items() if wc.nodes == 1 and _fits(wc, *limits, nodes)
    }
    require(eligible, "No planned worker fits local resources")
    allocations = {}
    seen = {}
    sweep = 0
    planned_head = None
    # Bind each Popen handle to its journal token before the child joins.
    # A PID can be reused while a previous worker's loss is still visible.
    owners = {}
    try:
        while True:
            journal.refresh()
            now = time.monotonic()
            require(
                deadline is None or now < deadline or state.complete,
                f"Local pool exceeded {timeout} seconds. Inspect {pool.directory} before resuming.",
                "manager_timeout",
            )
            exited = [proc for proc in allocations if proc.poll() is not None]
            if exited or now >= sweep:
                runtime.recover(pool, journal, seen=seen)
                planned_head = None  # exits free resources, time changes admission
                sweep = now + min(0.5, state.manifest["lease_seconds"] / 3)
            for proc in exited:
                info = state.workers.get(owners.pop(proc))
                # A crash in worker initialization or scheduling should not
                # spend the rest of the study's allocation budget in a loop.
                require(
                    proc.returncode == 0
                    or (
                        proc.returncode < 0
                        and info
                        and (info["completed"] or info["failed_attempts"])
                    ),
                    f"Worker exited with status {proc.returncode}",
                    "worker_error",
                )
                del allocations[proc]
            for proc in allocations:
                if state.workers.get(owners[proc], {}).get("state") == "lost":
                    runtime._stop(proc)
            # Check subprocesses frequently. Rebuild the graph only for new
            # demand, changed capacity or the periodic walltime check.
            if (
                not (state.complete or state.stopped)
                and budget
                and len(allocations) < cap
                and (workers is not None or (state.ready and planned_head != journal.head))
            ):
                planned_head = journal.head
                pending = [
                    wc.name
                    for proc, (wc, _, _) in allocations.items()
                    if state.workers.get(owners[proc], {}).get("state")
                    not in ("active", "draining")
                ]
                if workers is None:
                    wanted = planning.plan(state, pending, local_classes=eligible, budget=budget)[
                        "launch"
                    ]
                else:
                    wanted = workers
                count = min(budget, cap - len(allocations))
                launches = _reserve(
                    state.classes,
                    limits,
                    allocations,
                    wanted,
                    explicit=workers is not None,
                    count=count,
                    nodes=nodes,
                )
                workers = None
                for wc, mask, visible in launches:
                    journal.refresh()
                    if state.complete or state.stopped:
                        break
                    # A pinned worker must not wait for a class that cannot
                    # coexist with it under this launcher's local limits.
                    peers = [
                        name
                        for name in eligible
                        if _fits(
                            state.classes[name],
                            set(limits[0]) - set(mask),
                            set(limits[1]) - set(visible),
                            None if limits[2] is None else limits[2] - wc.memory,
                            nodes,
                        )
                    ]
                    token = secrets.token_hex(16)
                    proc = pool.start_worker(
                        wc.name,
                        cpus=mask,
                        devices=visible,
                        numa=layout,
                        _local_classes=peers,
                        _worker_id=token,
                    )
                    owners[proc] = token
                    allocations[proc] = wc, mask, visible
                    budget -= 1
            if not allocations:
                journal.refresh(check=True)
                return pool.status(_journal=journal)
            time.sleep(0.03)
    finally:
        for proc in allocations:
            runtime._stop(proc)
