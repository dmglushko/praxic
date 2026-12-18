"""Run up to plan.jobs local nodes at once, each after its dependencies.

A free slot can take a node once all of its parents have exited 0. After
observing a failure the scheduler stops starting nodes and drains active work.
engine.json appears only after every node succeeded, and never replaces one.
"""

import heapq
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from . import read_plan

REPORT = "engine.json"


def _stop_group(*_):
    # Only the supervised session leader installs these handlers. Workers
    # launch in their own sessions and can finish recording their results.
    os.killpg(os.getpid(), signal.SIGKILL)


def _watch_dispatcher(parent):
    # A fork can keep the dispatcher's pipe open after its death. Prefer the
    # kernel's process handle, with the pipe on stdin for older kernels.
    try:
        owner = os.pidfd_open(parent)
    except (AttributeError, OSError):
        owner = 0
    # Check after opening so a recycled PID cannot keep this attempt alive.
    if os.getppid() == parent:
        select.select([owner], [], [])
    _stop_group()


def _launch(node, run_dir):
    start = time.monotonic_ns()
    status = subprocess.run(
        node.argv, cwd=run_dir, stdin=subprocess.DEVNULL, check=False
    ).returncode
    return status, start, time.monotonic_ns() - start


def execute(plan):
    """Run the graph and return ({id: (start_ns, elapsed_ns)}, [failure, ...])."""
    index = {node.id: i for i, node in enumerate(plan.nodes)}
    missing = {node.id: len(node.deps) for node in plan.nodes}
    children = {node.id: [] for node in plan.nodes}
    for node in plan.nodes:
        for dep in node.deps:
            children[dep].append(node.id)
    # The plan is in dependency order, so taking the earliest ready node keeps
    # jobs=1 identical to the serial order.
    ready = [index[k] for k, n in missing.items() if not n]
    heapq.heapify(ready)
    timing, failed, running = {}, [], {}
    with ThreadPoolExecutor(max_workers=plan.jobs) as pool:
        while running or (ready and not failed):
            while ready and not failed and len(running) < plan.jobs:
                node = plan.nodes[heapq.heappop(ready)]
                running[pool.submit(_launch, node, plan.run_dir)] = node
            done, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in done:
                node = running.pop(future)
                try:
                    status, start, elapsed = future.result()
                except (OSError, subprocess.SubprocessError) as exc:
                    failed.append(f"{node.id} ({exc})")
                    continue
                if status:
                    how = f"signal {-status}" if status < 0 else f"exit {status}"
                    failed.append(f"{node.id} ({how})")
                    continue
                timing[node.id] = (start, elapsed)
                for child in children[node.id]:
                    missing[child] -= 1
                    if not missing[child]:
                        heapq.heappush(ready, index[child])
    return timing, failed


def publish(run_dir, report):
    """Write the report beside its final name, then link it there without replacing anything."""
    fd, temp = tempfile.mkstemp(prefix=".engine.", suffix=".tmp", dir=run_dir)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write((json.dumps(report) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, run_dir / REPORT)
    finally:
        os.unlink(temp)


def main(path):
    plan = read_plan(path)
    if os.path.lexists(plan.run_dir / REPORT):
        sys.exit(f"{plan.run_dir / REPORT} already exists: use a fresh run directory")
    timing, failed = execute(plan)
    if failed:
        sys.exit("Failed nodes: " + ", ".join(failed))
    nodes = {
        node.id: {
            "started_monotonic_ns": timing[node.id][0],
            "elapsed_ns": timing[node.id][1],
            "parents": list(node.deps),
        }
        for node in plan.nodes
    }
    report = {"engine": "local", "version": "2", "jobs": plan.jobs, "nodes": nodes}
    publish(plan.run_dir, report)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--supervised":
        if os.getsid(0) != os.getpid():
            sys.exit("A supervised scheduler needs a private session")
        parent = int(sys.argv[2])
        if os.getppid() != parent:
            sys.exit("The submitting process is gone")
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(signum, _stop_group)
        threading.Thread(target=_watch_dispatcher, args=(parent,), daemon=True).start()
    elif len(sys.argv) != 2:
        sys.exit("Expected a single plan path")
    main(sys.argv[-1])
