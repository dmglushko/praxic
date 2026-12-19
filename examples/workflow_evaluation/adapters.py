"""Translate common workloads to each runner. No grading here."""

import json
import os
import subprocess
import sys
from pathlib import Path

from .suite import RunnerAdapter


def command(name, parents, seed, delay, output, *, fail=False):
    args = [
        sys.executable,
        "-B",
        "work.py",
        "--name",
        name,
        "--seed",
        seed,
        "--delay",
        str(delay),
        "--out",
        output,
        *(arg for parent in parents for arg in ("--parent", parent)),
    ]
    if fail:
        args.append("--fail")
    return args


def bare(root, graph, jobs, seeds, delay, run):
    for name, parents in graph.items():
        subprocess.run(command(name, parents, seeds[name], delay, name), cwd=root, check=True)
    return {name: ((root / name).read_bytes(), True) for name in graph}


def scheduler(root, graph, jobs, seeds, delay, run):
    from praxic_evidence.engines import Node, Plan, local

    nodes = tuple(
        Node(name, tuple(command(name, parents, seeds[name], delay, name)), parents)
        for name, parents in graph.items()
    )
    timing, failed = local.execute(Plan(root, jobs, nodes))
    if failed:
        raise RuntimeError(failed)
    return {name: ((root / name).read_bytes(), True) for name in timing}


def praxic(root, graph, jobs, seeds, delay, run):
    from praxic_evidence.capture import read_artifact
    from praxic_evidence.dispatch import Stage, inspect_run, prepare
    from praxic_evidence.policy import Policy
    from praxic_evidence.store import Store

    store = Store(root)
    if run == "cold":
        store.init()
    stages = [
        Stage(
            name,
            {
                "name": name,
                "argv": command(name, parents, seeds[name], delay, "out"),
                "code": ["work.py"],
                "outputs": ["out"],
                "inputs": {p: {"step": p, "output": "out"} for p in parents},
            },
        )
        for name, parents in graph.items()
    ]
    policy = Policy() if run == "fresh" else Policy(reuse={"*": {"mode": "content"}})
    submission = prepare(store, "evaluation", run, stages, cwd=root, policy=policy, jobs=jobs)
    saved = inspect_run(store, submission.run()["id"])
    return {
        name: (read_artifact(store, store.get(row["outputs"]["out"])), row["fresh"])
        for name, row in saved["nodes"].items()
    }


def poisson(root, graph, jobs, seeds, delay, run):
    from poisson_runner import Cache, Stage, run_experiment

    work = Stage.from_cli(
        "work",
        binary=root / "work.py",
        input_flags={"parents": "--parent"},
        setting_flags={"name": "--name", "seed": "--seed", "delay": "--delay"},
        output_specs={"out": ".bin"},
    )

    def pipeline(ctx):
        outputs = {}
        for name, parents in graph.items():
            outputs[name] = ctx.run_stage(
                work,
                settings={"name": name, "seed": seeds[name], "delay": delay},
                inputs={"parents": [outputs[p] for p in parents]} if parents else {},
            )
        return outputs

    report = run_experiment(
        pipeline,
        cores=jobs,
        lazy=jobs > 1,
        cache=Cache(root / "cache"),
        cache_mode="refresh" if run == "fresh" else "use",
    )
    (branch,) = report.branches
    if branch.error:
        raise RuntimeError(branch.error)
    return {
        stage.settings["name"]: (stage.outputs["out"].path.read_bytes(), stage.executed)
        for stage in branch.stages
    }


class PraxicAdapter(RunnerAdapter):
    """Current Praxic local runner and adaptive controller."""

    name = "praxic"

    def run_static(self, root, graph, jobs, seeds, delay, run):
        return praxic(root, graph, jobs, seeds, delay, run)

    def run_dynamic(self, root, probes, jobs, delay):
        raise NotImplementedError("Praxic has no parallel dynamic worker pool yet")

    def run_adaptive(self, root, target_mod, max_steps, delay, seed):
        from praxic_evidence import workflow
        from praxic_evidence.capture import read_artifact
        from praxic_evidence.store import Store

        store = Store(root)
        store.init()
        flow = workflow.Workflow(
            store, "evaluation", "adaptive", cwd=root, max_steps=max_steps, wall_seconds=60
        )
        outputs = {}
        prev_artifact = None
        for i in range(max_steps):
            name = f"step{i}"
            parents = ("prev",) if prev_artifact is not None else ()
            step = flow.step(
                name,
                command(name, parents, seed, delay, "out"),
                code=["work.py"],
                outputs=["out"],
                inputs={"prev": prev_artifact} if prev_artifact is not None else {},
            )
            if step["status"] != "succeeded":
                raise RuntimeError(f"{name}: {step['status']}")
            artifact = step["outputs"]["out"]
            data = read_artifact(store, store.get(artifact))
            outputs[name] = data
            prev_artifact = artifact
            if data[0] % target_mod == 0:
                break

        def status_fn():
            return workflow.status(store, "evaluation", "adaptive")

        return outputs, status_fn

    def run_dedup(self, root, branches, jobs, delay):
        raise NotImplementedError("Praxic has no concurrent in-flight stage deduplication yet")

    def run_resources(self, root, specs, allowed_cpus, delay):
        raise NotImplementedError("Praxic has no dynamic resource-aware/exclusive scheduler yet")

    def run_failures(self, root, mode, delay):
        if mode != "fail_fast":
            raise NotImplementedError("Praxic local scheduler stops on first failure")
        from praxic_evidence.capture import read_artifact
        from praxic_evidence.dispatch import Stage, prepare
        from praxic_evidence.graph import View
        from praxic_evidence.policy import Policy
        from praxic_evidence.store import Error, Store

        store = Store(root)
        store.init()
        stages = [
            Stage(
                "bad_root",
                {
                    "name": "bad_root",
                    "argv": command("bad_root", (), "0", 0, "out", fail=True),
                    "code": ["work.py"],
                    "outputs": ["out"],
                },
            ),
            Stage(
                "bad_child",
                {
                    "name": "bad_child",
                    "argv": command("bad_child", ("bad_root",), "0", 0, "out"),
                    "code": ["work.py"],
                    "outputs": ["out"],
                    "inputs": {"bad_root": {"step": "bad_root", "output": "out"}},
                },
            ),
            Stage(
                "good_root",
                {
                    "name": "good_root",
                    "argv": command("good_root", (), "0", delay, "out"),
                    "code": ["work.py"],
                    "outputs": ["out"],
                },
            ),
            Stage(
                "good_child",
                {
                    "name": "good_child",
                    "argv": command("good_child", ("good_root",), "0", 0, "out"),
                    "code": ["work.py"],
                    "outputs": ["out"],
                    "inputs": {"good_root": {"step": "good_root", "output": "out"}},
                },
            ),
        ]
        submission = prepare(store, "evaluation", "fail_fast", stages, cwd=root, policy=Policy(), jobs=2)
        try:
            submission.run()
        except Error as exc:
            if exc.code != "manager_failed":
                raise
        else:
            raise RuntimeError("expected manager_failed for failing stage")

        view = View(store)
        outputs = {}
        failed = set()
        for step in view.by_kind["step_result"]:
            req = store.get(step["request"])
            name = req["step"]
            if "out" in step.get("outputs", {}):
                outputs[name] = read_artifact(store, store.get(step["outputs"]["out"]))
        for exe in view.by_kind["execution"]:
            if exe["status"] != "succeeded":
                req = store.get(exe["request"])
                failed.add(req["step"])
        return outputs, failed

    def run_takeover(self, root, delay, kill_hook):
        raise NotImplementedError("Praxic local workflow requires explicit retry after unknown_outcome")


class PoissonAdapter(RunnerAdapter):
    """Optional Poisson capability reference adapter."""

    name = "poisson"

    def run_static(self, root, graph, jobs, seeds, delay, run):
        return poisson(root, graph, jobs, seeds, delay, run)

    def run_dynamic(self, root, probes, jobs, delay):
        import poisson_runner

        cpus = sorted(os.sched_getaffinity(0))
        if len(cpus) < jobs:
            raise ValueError(f"need {jobs} allowed CPUs for pool run, host has {len(cpus)}")
        env = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(Path(poisson_runner.__file__).parents[1]),
            "POISSON_CACHE_DIR": str(root / "cache"),
            "POISSON_POOL_NODE_LOCAL": "",
            "POISSON_POOL_POLL_S": "0.05",
            "POISSON_POOL_CAPACITY_S": "0.1",
            "TRIAL_PROBES": str(probes),
            "TRIAL_DELAY": str(delay),
        }
        worker_script = Path(__file__).with_name("pool.py").resolve()
        cmd = [sys.executable, "-B", str(worker_script)]

        def run(*args):
            subprocess.run(
                [*cmd, *args], cwd=root, env=env, stdout=subprocess.DEVNULL, check=True, timeout=120
            )

        run("--pool-plan", "trial", "--workers", str(jobs))
        workers = []
        try:
            for cpu in cpus[:jobs]:
                workers.append(
                    subprocess.Popen(
                        [*cmd, "--pool-worker", "trial"],
                        cwd=root,
                        env={**env, "TRIAL_CPU": str(cpu)},
                        stdout=subprocess.DEVNULL,
                    )
                )
            for worker in workers:
                if worker.wait(timeout=120):
                    raise RuntimeError(f"worker {worker.pid} failed")
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait()

        def collect_fn():
            run("--pool-collect", "trial", "--out", "results")
            report = json.loads((root / "results/report.json").read_bytes())
            return {
                f"task{row['choices']['case']}_{row['choices']['child']}": bytes.fromhex(
                    row["outputs"]["value"]
                )
                for row in report["branches"]
            }

        return None, collect_fn

    def run_adaptive(self, root, target_mod, max_steps, delay, seed):
        from poisson_runner import Cache, Stage, run_experiment

        work = Stage.from_cli(
            "work",
            binary=root / "work.py",
            input_flags={"prev": "--parent"},
            setting_flags={"name": "--name", "seed": "--seed", "delay": "--delay"},
            output_specs={"out": ".bin"},
        )
        outputs = {}

        def pipeline(ctx):
            prev = None
            for i in range(max_steps):
                name = f"step{i}"
                res = ctx.run_stage(
                    work,
                    settings={"name": name, "seed": seed, "delay": delay},
                    inputs={"prev": prev} if prev is not None else {},
                )
                data = res.path.read_bytes()
                outputs[name] = data
                prev = res
                if data[0] % target_mod == 0:
                    break
            return {"steps": len(outputs)}

        report = run_experiment(pipeline, cores=1, lazy=False, cache=Cache(root / "cache"))
        (branch,) = report.branches
        if branch.error:
            raise RuntimeError(branch.error)
        return outputs, lambda: report.to_dict() if hasattr(report, "to_dict") else len(report.branches)

    def run_dedup(self, root, branches, jobs, delay):
        from poisson_runner import Cache, Stage, compare, run_experiment

        work = Stage.from_cli(
            "work",
            binary=root / "work.py",
            input_flags={"source": "--parent"},
            setting_flags={"name": "--name", "seed": "--seed", "delay": "--delay"},
            output_specs={"out": ".bin"},
        )

        def pipeline(ctx):
            i = compare("branch", list(range(branches)))
            shared = ctx.run_stage(work, settings={"name": "shared", "seed": "0", "delay": delay})
            out = ctx.run_stage(
                work,
                inputs={"source": shared},
                settings={"name": f"branch{i}", "seed": "0", "delay": delay},
            )
            return {"name": f"branch{i}", "value": out.path.read_bytes().hex()}

        report = run_experiment(pipeline, cores=jobs, lazy=True, cache=Cache(root / "cache"))
        outputs = {}
        for branch in report.branches:
            if branch.error:
                raise RuntimeError(branch.error)
            outputs[branch.outputs["name"]] = bytes.fromhex(branch.outputs["value"])
        return outputs

    def run_resources(self, root, specs, allowed_cpus, delay):
        from poisson_runner import Cache, Stage, run_experiment

        stages = {
            name: Stage.from_cli(
                name,
                binary=root / "work.py",
                input_flags={"parents": "--parent"},
                setting_flags={"name": "--name", "seed": "--seed", "delay": "--delay"},
                output_specs={"out": ".bin"},
            )
            for name in specs
        }
        stage_resources = {name: {"cpus": spec["cores"]} for name, spec in specs.items()}
        exclusive = {name for name, spec in specs.items() if spec.get("exclusive")}

        def pipeline(ctx):
            produced = {}
            for name, spec in specs.items():
                parents = spec.get("parents", ())
                produced[name] = ctx.run_stage(
                    stages[name],
                    settings={"name": name, "seed": "0", "delay": delay},
                    inputs={"parents": [produced[p] for p in parents]} if parents else {},
                )
            return produced

        previous_affinity = os.sched_getaffinity(0)
        os.sched_setaffinity(0, set(allowed_cpus))
        try:
            report = run_experiment(
                pipeline,
                cores=len(allowed_cpus),
                stage_resources=stage_resources,
                exclusive_stages=exclusive,
                lazy=True,
                cache=Cache(root / "cache"),
            )
        finally:
            os.sched_setaffinity(0, previous_affinity)
        (branch,) = report.branches
        if branch.error:
            raise RuntimeError(branch.error)
        return {
            stage.settings["name"]: stage.outputs["out"].path.read_bytes()
            for stage in branch.stages
        }

    def run_failures(self, root, mode, delay):
        from poisson_runner import Cache, Stage, compare, run_experiment

        ok_work = Stage.from_cli(
            "work",
            binary=root / "work.py",
            input_flags={"source": "--parent"},
            setting_flags={"name": "--name", "seed": "--seed", "delay": "--delay"},
            output_specs={"out": ".bin"},
        )
        fail_work = Stage.from_cli(
            "fail_work",
            binary=root / "work.py",
            extra_args=["--fail"],
            setting_flags={"name": "--name", "seed": "--seed", "delay": "--delay"},
            output_specs={"out": ".bin"},
        )

        def pipeline(ctx):
            which = compare("branch", ["bad", "good"])
            if which == "bad":
                bad = ctx.run_stage(
                    fail_work, settings={"name": "bad_root", "seed": "0", "delay": 0}
                )
                child = ctx.run_stage(
                    ok_work,
                    inputs={"source": bad},
                    settings={"name": "bad_child", "seed": "0", "delay": 0},
                )
                return {"child": child.path.read_bytes().hex()}
            good = ctx.run_stage(
                ok_work, settings={"name": "good_root", "seed": "0", "delay": delay}
            )
            child = ctx.run_stage(
                ok_work,
                inputs={"source": good},
                settings={"name": "good_child", "seed": "0", "delay": 0},
            )
            return {
                "good_root": good.path.read_bytes().hex(),
                "good_child": child.path.read_bytes().hex(),
            }

        try:
            report = run_experiment(
                pipeline,
                cores=2,
                lazy=True,
                continue_on_error=(mode == "continue"),
                cache=Cache(root / "cache"),
            )
        except RuntimeError:
            if mode == "fail_fast":
                return {}, {"bad_root"}
            raise
        outputs = {}
        failed = set()
        for branch in report.branches:
            if branch.error:
                failed.add("bad_root")
            elif branch.outputs:
                for key, val in branch.outputs.items():
                    outputs[key] = bytes.fromhex(val)
        return outputs, failed

    def run_takeover(self, root, delay, kill_hook):
        raise NotImplementedError("Poisson live SIGKILL takeover adapter not wired yet")
