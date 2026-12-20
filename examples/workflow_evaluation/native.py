"""Translate the common live workloads to Praxic's native allocation pool."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from praxic_evidence.capture import read_artifact
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Resources, Task, WorkerClass, prepare
from praxic_evidence.store import Store

from .adapters import command
from .suite import RunnerAdapter, failure_graph

_EXPAND = Path(__file__).with_name("native_branches.py")


def _step(name, parents, delay, *, seed="0", fail=False):
    return {
        "name": name,
        "argv": command(name, parents, seed, delay, "out", fail=fail),
        "code": ["work.py"],
        "outputs": ["out"],
        "inputs": {p: {"step": p, "output": "out"} for p in parents},
    }


def _run(root, run, tasks, *, jobs=1, cores=1, cpus=None, failure_gate=None, **options):
    store = Store(root)
    store.init()
    workers = min(jobs, len(os.sched_getaffinity(0)) // cores)
    pool = prepare(
        store,
        "evaluation",
        run,
        tasks,
        cwd=root,
        directory=root / run,
        classes=[WorkerClass("cpu", cores, 128 * cores, walltime=3600)],
        allocation_limit=jobs,
        **options,
    )
    if failure_gate is None:
        pool.run_local(workers=["cpu"] * workers, cpus=cpus)
    else:
        # Keep the independent root busy until the pool has recorded the failure.
        # A payload exiting and its worker committing the result are separate events.
        journal = pool.journal()
        with ThreadPoolExecutor(max_workers=1) as executor:
            run_local = executor.submit(pool.run_local, workers=["cpu"] * workers, cpus=cpus)
            while not run_local.done():
                if "bad_root" in journal.refresh().failures:
                    failure_gate.touch()
                    break
                time.sleep(0.01)
            run_local.result()
    report = pool.publish(store)
    if "failure_mode" not in options and report["status"] != "succeeded":
        raise RuntimeError(f"Native {run} failed: {pool.status()}")
    nodes = report["nodes"]
    outputs = {
        name: read_artifact(store, store.get(row["outputs"]["out"]))
        for name, row in nodes.items()
        if row["status"] == "succeeded"
    }
    return pool, nodes, outputs


class NativeAdapter(RunnerAdapter):
    name = "native"

    def run_static(self, root, graph, jobs, seeds, delay, run):
        tasks = [
            Task(name, _step(name, parents, delay, seed=seeds[name]))
            for name, parents in graph.items()
        ]
        policy = Policy() if run == "fresh" else Policy(reuse={"*": {"mode": "content"}})
        _, nodes, outputs = _run(root, run, tasks, jobs=jobs, policy=policy)
        return {name: (data, nodes[name]["fresh"]) for name, data in outputs.items()}

    def run_dynamic(self, root, probes, jobs, delay):
        tasks = [Task("mesh", _step("mesh", (), delay))]
        for i in range(probes):
            name = f"probe{i}"
            tasks.append(Task(name, _step(name, ("mesh",), delay), expand=True))
        pool, _, outputs = _run(root, "dynamic", tasks, jobs=jobs, expand=_EXPAND)

        def collect():
            report = pool.collect()
            return {
                name: pool.blob(row["outputs"]["out"])
                for name, row in report["tasks"].items()
                if name.startswith("task")
            }

        return {k: v for k, v in outputs.items() if k.startswith("task")}, collect

    def run_adaptive(self, root, target_mod, max_steps, delay, seed):
        step = _step("step0", (), delay, seed=seed)
        step["conditions"] = {"target_mod": target_mod, "max_steps": max_steps}
        start = Task("step0", step, expand=True)
        pool, _, outputs = _run(root, "adaptive", [start], expand=_EXPAND, max_tasks=max_steps)
        return outputs, pool.status

    def run_dedup(self, root, branches, jobs, delay):
        # Each independent branch submits its own ready request for the same computation.
        tasks = []
        for i in range(branches):
            source, name = f"source{i}", f"branch{i}"
            tasks.append(Task(source, _step("shared", (), delay)))
            tasks.append(Task(name, _step(name, (source,), delay)))
        policy = Policy(reuse={"shared": {"mode": "content"}})
        _, _, outputs = _run(root, "dedup", tasks, jobs=jobs, policy=policy)
        return {k: v for k, v in outputs.items() if k.startswith("branch")}

    def run_resources(self, root, specs, allowed_cpus, delay):
        tasks = [
            Task(
                name,
                _step(name, spec.get("parents", ()), delay),
                resources=Resources(cores=spec["cores"], exclusive=spec.get("exclusive", False)),
            )
            for name, spec in specs.items()
        ]
        _, _, outputs = _run(root, "resources", tasks, cores=len(allowed_cpus), cpus=allowed_cpus)
        return outputs

    def run_failures(self, root, mode, delay):
        tasks = [
            Task(
                name,
                _step(name, parents, delay if name == "good_root" else 0, fail=name == "bad_root"),
            )
            for name, parents in failure_graph().items()
        ]
        failure_mode = "continue_on_error" if mode == "continue" else mode
        gate = None
        if mode == "fail_fast" and len(os.sched_getaffinity(0)) >= 2:
            gate = root / "failure-recorded"
            good = next(t for t in tasks if t.id == "good_root")
            good.step["argv"].extend(["--wait-for", str(gate)])
        _, nodes, outputs = _run(
            root, mode, tasks, jobs=2, failure_mode=failure_mode, failure_gate=gate
        )
        return outputs, {name for name, row in nodes.items() if row["status"] == "failed"}

    def run_takeover(self, root, delay, kill_hook):
        pid_file = root / "target.pid"
        step = _step("target", (), max(delay, 250))
        step["argv"].extend(["--pid-file", str(pid_file)])
        task = Task("target", step, repeatable=True)
        thread, done, result = kill_hook(pid_file)
        try:
            pool, nodes, outputs = _run(root, "takeover", [task], max_attempts=2)
        finally:
            thread.join(timeout=5)
        if not done.is_set() or result["killed_pid"] is None:
            raise RuntimeError("The takeover probe did not kill a payload")
        return outputs["target"], len(nodes["target"]["attempts"]), pool.status
