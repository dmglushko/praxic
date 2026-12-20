"""The immutable part of a pool and the computation identity of each request."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import cached_property
from pathlib import Path

from .. import capture, dispatch, flow_cache, flow_spec, worker
from ..engines import valid_id
from ..engines.scheduling import WorkerClass
from ..policy import Policy
from ..records import nonempty, require, typed
from ..store import canonical

MIB = 1024**2


@dataclass(frozen=True)
class Resources:
    """Per-command reservation. Memory is in MiB, seconds estimates elapsed time."""

    cores: int = 1
    memory: int = 64
    gpu: int = 0
    exclusive: bool = False
    seconds: int = 1
    host: str | None = None

    def fits(self, wc):
        return (
            self.cores <= wc.cores
            and self.memory <= wc.memory
            and self.gpu <= wc.gpu
            # A real worker spends part of its walltime starting up.
            and self.seconds < wc.walltime
        )


@dataclass(frozen=True)
class Task:
    """A distinct logical request, optionally releasing new tasks from its outputs."""

    id: str
    step: dict
    resources: Resources = Resources()
    repeatable: bool = False
    expand: bool = False

    @classmethod
    def load(cls, row):
        return cls(**{**row, "resources": Resources(**row.get("resources", {}))})

    @cached_property
    def dependencies(self):
        return dispatch.Stage(self.id, self.step).dependencies


def _positive(value):
    return type(value) is int and value > 0


def _capacity(obj):
    return _positive(obj.cores) and _positive(obj.memory) and type(obj.gpu) is int and obj.gpu >= 0


def check_config(plan):
    require(plan["version"] == 1, "Unknown pool format")
    require(nonempty(plan["study"]) and nonempty(plan["run_id"]), "Supply study and run ID")
    require(plan["failure_mode"] in ("fail_fast", "continue_on_error"), "Invalid failure mode")
    for key in (
        "allocation_limit",
        "max_allocations",
        "max_attempts",
        "max_tasks",
        "lease_seconds",
    ):
        require(_positive(plan[key]), f"Expected positive {key}")
    require(type(plan["idle_seconds"]) is int and plan["idle_seconds"] >= 0, "Invalid idle timeout")
    require(_positive(plan["starvation_seconds"]), "Invalid starvation timeout")
    require(plan["classes"], "Supply worker classes")
    for name, row in plan["classes"].items():
        wc = WorkerClass(**row)
        require(
            nonempty(name)
            and wc.name == name
            and _capacity(wc)
            and _positive(wc.walltime)
            and type(wc.queue_delay) is int
            and wc.queue_delay >= 0,
            f"Invalid worker class {name}",
        )
    require(
        plan["partitions"].keys() <= plan["classes"].keys()
        and all(nonempty(v) for v in plan["partitions"].values()),
        "Invalid worker partitions",
    )
    require(
        plan.get("slurm_memory", "per_node") in ("per_node", "per_cpu"), "Invalid Slurm memory mode"
    )
    policy = Policy(**plan["policy"])
    require(
        policy.placement.keys() <= {"cpus", "slurm"},
        "Use pool resources for per-task placement",
    )
    require(
        not set(policy.record) & {"hwloc", "spack"},
        "Pool policy supports allocation observations, CPU affinity and CUDA inventory",
    )
    return policy


def check_task(task, previous, policy, classes, *, expandable):
    """Both the initial graph and each discovered addition must be topologically ordered."""
    require(isinstance(task, Task) and isinstance(task.step, dict), "Expected a Task")
    require(valid_id(task.id) and task.id not in previous, f"Invalid or duplicate task {task.id}")
    require(type(task.repeatable) is bool and type(task.expand) is bool, "Invalid task flags")
    require(not task.expand or expandable, "An expandable task needs a decision program")
    r = task.resources
    require(
        isinstance(r, Resources)
        and _capacity(r)
        and _positive(r.seconds)
        and type(r.exclusive) is bool
        and (r.host is None or nonempty(r.host)),
        f"Invalid resources at {task.id}",
    )
    require(any(r.fits(c) for c in classes), f"Impossible task {task.id}: fits no worker class")
    step = task.step
    require(
        not {"cache", "cache_name", "observed", "refresh_reason"}.intersection(step),
        "Use the policy to control reuse and observation",
    )
    require(nonempty(step.get("name")), "A task needs a step name")
    rule = policy.reuse.get(step["name"], policy.reuse.get("*", {}))
    mode = "off" if rule.get("mode", "fresh") == "fresh" else "use"
    flow_spec.validate({**step, "cache": mode}, previous)


def freeze(view, cwd, tasks, *, expand, sources=(), runtimes=()):
    """Pin each distinct file and executable once, including material for future branches."""
    store = view.store
    files, programs, artifacts, about = {}, {}, {}, set()
    for task in tasks:
        step = task.step
        about.update(step.get("about", []))
        for key in step.get("inputs", {}).values():
            if isinstance(key, str) and key not in artifacts:
                row = typed(view, key, "artifact")
                data = capture.read_artifact(view, row)
                require(len(data) <= capture.MAX_FILE_BYTES, "Upstream file too large")
                artifacts[key] = row["blob"]
    for key in about:
        require(view.get(key)["kind"] in flow_spec.EXPLANATIONS, "Invalid decision reference")
    worker.check_paths(list(sources), [], [])
    paths = dict.fromkeys(sources)
    for task in tasks:
        for field in ("code", "files"):
            paths.update(dict.fromkeys(task.step.get(field, [])))
    for path in paths:
        source = cwd / path
        require(source.resolve(strict=True) == source, f"Symlink in {path}", "unsafe_path")
        files[path] = store.put_blob(capture._read_file(source, capture.MAX_FILE_BYTES))
    for path in dict.fromkeys([*runtimes, *(t.step["argv"][0] for t in tasks)]):
        require(Path(path).is_absolute(), "Supply an absolute runtime path")
        target, sha = capture._executable(path)
        programs[path] = {"executable": path, "executable_digest": sha, "executable_target": target}
    decision = None if expand is None else store.put_blob(capture._read_file(expand, MIB))
    return {
        "cwd": str(cwd),
        "files": files,
        "programs": programs,
        "artifacts": artifacts,
        "about": sorted(about),
        "expand": decision,
    }


def check_materials(plan, task):
    step = task.step
    require(step["argv"][0] in plan["programs"], f"Undeclared executable at {task.id}")
    paths = [*step.get("code", []), *step.get("files", [])]
    require(set(paths) <= plan["files"].keys(), f"Undeclared source file at {task.id}")
    for source in step.get("inputs", {}).values():
        if isinstance(source, str):
            require(source in plan["artifacts"], f"Undeclared artifact at {task.id}")
    require(set(step.get("about", [])) <= set(plan["about"]), "Undeclared explanation")


def request(plan, policy, task, nodes, observed, devices, *, cuda_order=None):
    """Resolve bytes without a database. The importer adds actual upstream artifact links."""
    from ..engines.payload import command_environment

    step = task.step
    decision = policy.decision(step["name"], observed, record_miss=True)
    inputs = [{"path": p, "blob": plan["files"][p]} for p in step.get("files", [])]
    for path, ref in sorted(step.get("inputs", {}).items()):
        if isinstance(ref, str):
            inputs.append({"path": path, "blob": plan["artifacts"][ref], "artifact": ref})
        else:
            sha = nodes[ref["step"]]["outputs"][ref["output"]]
            inputs.append({"path": path, "blob": sha})
    parents = {key: nodes[key] for key in task.dependencies}
    conditions = dispatch._conditions(step, decision, parents)
    # A host restriction can stand for machine-local (unstaged) dependencies.
    # A CPU or GPU assignment is observable by the command through its environment.
    if task.resources.host is not None:
        conditions["host"] = task.resources.host
    fields = {
        **plan["programs"][step["argv"][0]],
        "argv": step["argv"],
        "cwd": plan["cwd"],
        "code": [{"path": p, "blob": plan["files"][p]} for p in step.get("code", [])],
        "inputs": inputs,
        "conditions": conditions,
        "environment": command_environment(task.resources.cores, devices, cuda_order=cuda_order),
        "timeout_ms": 1000 * step.get("timeout", flow_spec.DEFAULT_SECONDS),
        "output_limit": capture.MAX_OUTPUT_BYTES,
        "outputs": sorted(step.get("outputs", [])),
        "cache": decision["cache"],
        "step": step["name"],
        "observed": observed,
        "about": step.get("about", []),
        "reason": step.get("reason"),
    }
    return fields, decision, flow_cache.key(fields)


def config(
    study,
    run_id,
    classes,
    allocation_limit,
    *,
    max_allocations,
    failure_mode,
    max_tasks,
    max_attempts,
    policy,
    partitions,
    slurm_memory,
    lease_seconds,
    idle_seconds,
    starvation_seconds,
):
    classes = list(classes)
    require(all(isinstance(c, WorkerClass) for c in classes), "Expected worker classes")
    require(len({c.name for c in classes}) == len(classes), "Duplicate worker class")
    plan = {
        "version": 1,
        "study": study,
        "run_id": run_id,
        "classes": {c.name: asdict(c) for c in classes},
        "allocation_limit": allocation_limit,
        "max_allocations": allocation_limit * 3 if max_allocations is None else max_allocations,
        "failure_mode": failure_mode,
        "max_tasks": max_tasks,
        "max_attempts": max_attempts,
        "policy": asdict(policy),
        "partitions": partitions or {},
        "slurm_memory": slurm_memory,
        "lease_seconds": lease_seconds,
        "idle_seconds": idle_seconds,
        "starvation_seconds": starvation_seconds,
    }
    check_config(plan)
    canonical(plan)
    return plan
