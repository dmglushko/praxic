"""Supply disjoint local allocations as work becomes ready.

Only the launcher owns subprocess handles. All choices of tasks, including
dynamic decisions and recovery, use the same workers as a Slurm deployment.
"""

from __future__ import annotations

import os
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
    payload.environment(len(cpus), devices)
    bound = payload.memory_limit_mib()
    if memory is not None:
        require(type(memory) is int and memory > 0, "Invalid local memory limit")
        bound = memory if bound is None else min(memory, bound)
    return cpus, devices, bound


def _fits(wc, cpus, devices, memory):
    return (
        wc.cores <= len(cpus) and wc.gpu <= len(devices) and (memory is None or wc.memory <= memory)
    )


def _reserve(classes, limits, allocations, wanted, *, explicit):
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
        require(name in classes, f"Unknown class {name}")
        wc = classes[name]
        if not _fits(wc, available, free, ram):
            require(not explicit, "Local allocations exceed available CPUs, memory or GPUs")
            continue
        mask = sorted(available)[: wc.cores]
        available.difference_update(mask)
        if ram is not None:
            ram -= wc.memory
        launches.append((wc, mask, free[: wc.gpu]))
        free = free[wc.gpu :]
    return launches


def run(pool, workers, cpus, devices, memory):
    limits = _limits(pool, cpus, devices, memory)
    cap = pool.manifest["allocation_limit"]
    if workers is not None:
        workers = list(workers)
        require(0 < len(workers) <= cap, "Invalid worker count")
    journal = pool.journal()
    state = journal.refresh(check=True)
    runtime.recover(pool, journal)
    if state.complete:
        return pool.status()
    require(not state.live, "Workers are still active", "pool_busy")
    queued, budget = slurm.pending(pool, state.workers)
    require(not queued, "Outstanding Slurm jobs still hold allocations", "pool_busy")
    if not budget:
        return pool.status()

    eligible = {name for name, wc in state.classes.items() if _fits(wc, *limits)}
    require(eligible, "No planned worker fits local resources")
    allocations = {}
    seen = {}
    sweep = 0
    before = set(state.workers)
    try:
        while True:
            journal.refresh()
            now = time.monotonic()
            exited = [proc for proc in allocations if proc.poll() is not None]
            if exited or now >= sweep:
                runtime.recover(pool, journal, seen=seen)
                sweep = now + min(0.5, state.manifest["lease_seconds"] / 3)
            joined = {w["pid"]: w for key, w in state.workers.items() if key not in before}
            for proc in exited:
                info = joined.get(proc.pid)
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
                if joined.get(proc.pid, {}).get("state") == "lost":
                    runtime._stop(proc)
            if not state.complete and budget and len(allocations) < cap:
                pending = [
                    wc.name for proc, (wc, _, _) in allocations.items() if proc.pid not in joined
                ]
                if workers is None:
                    wanted = planning.plan(state, pending, local_classes=eligible)["launch"]
                else:
                    wanted = workers
                count = min(budget, cap - len(allocations))
                launches = _reserve(
                    state.classes, limits, allocations, wanted[:count], explicit=workers is not None
                )
                workers = None
                for wc, mask, visible in launches:
                    proc = pool.start_worker(wc.name, cpus=mask, devices=visible)
                    allocations[proc] = wc, mask, visible
                    budget -= 1
            if not allocations:
                return pool.status()
            time.sleep(0.03)
    finally:
        for proc in allocations:
            runtime._stop(proc)
