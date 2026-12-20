"""The immutable part of a pool and the computation identity of each request."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from functools import cached_property
from pathlib import Path

from .. import capture, dispatch, flow_cache, flow_spec, worker
from ..engines import payload, valid_id
from ..engines.scheduling import WorkerClass, numa_capacity
from ..policy import Policy
from ..records import nonempty, require, typed
from ..store import canonical
from . import ranks, slurm

MIB = 1024**2
VERSION = 3


def execution_settings():
    """Freeze mutable runner defaults once so replay never consults today's policy."""
    return {
        "thread_variables": list(payload.THREAD_VARIABLES),
        "stream_limit": capture.MAX_STREAM_BYTES,
        "grace_ns": capture.GRACE_NS,
        "default_timeout": flow_spec.DEFAULT_SECONDS,
        "default_expand_memory": 64,
    }


@dataclass(frozen=True)
class Resources:
    """Per-command reservation. Memory is in MiB, seconds estimates elapsed time."""

    cores: int = 1
    memory: int = 64
    gpu: int = 0
    exclusive: bool = False
    seconds: int = 1
    host: str | None = None
    nodes: int = 1
    numa: bool = False
    worker_class: str | None = None
    local_to: str | None = None

    def fits(self, wc):
        return (
            self.nodes == wc.nodes
            and self.worker_class in (None, wc.name)
            and (not self.numa or self.cores <= numa_capacity(wc))
            and self.cores <= wc.cores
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
    probes: dict | None = None
    expand_timeout: int = 30
    expand_memory: int | None = None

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
    require(plan["version"] in (2, VERSION), "Unknown pool format")
    settings = plan["execution"]
    variables = settings["thread_variables"]
    require(
        isinstance(variables, list)
        and all(isinstance(v, str) and re.fullmatch("[A-Z][A-Z_0-9]*", v) for v in variables)
        and len(set(variables)) == len(variables)
        and not set(variables).intersection(
            {*payload.NATIVE_ENVIRONMENT, "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER"}
        )
        and all(
            _positive(settings[k])
            for k in ("stream_limit", "grace_ns", "default_timeout", "default_expand_memory")
        ),
        "Invalid pool execution settings",
    )
    slots = plan["cache_slots"]
    require(
        slots is None
        or (
            isinstance(slots, list)
            and all(nonempty(k) for k in slots)
            and len(set(slots)) == len(slots)
        ),
        "Expected distinct cache slot keys",
    )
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
    for key in ("max_compute_seconds", "max_storage_bytes"):
        require(plan.get(key) is None or _positive(plan[key]), f"Expected positive {key}")
    if plan.get("sharing") is not None:
        require(
            nonempty(plan["sharing"]) and Path(plan["sharing"]).is_absolute(),
            "Supply an absolute shared computation directory",
        )
    require(type(plan["idle_seconds"]) is int and plan["idle_seconds"] >= 0, "Invalid idle timeout")
    require(_positive(plan["starvation_seconds"]), "Invalid starvation timeout")
    require(plan["classes"], "Supply worker classes")
    for name, row in plan["classes"].items():
        wc = WorkerClass(**row)
        require(
            wc.python is None
            or (
                nonempty(wc.python)
                and Path(wc.python).is_absolute()
                and Path(wc.python).name
                and not any(c in wc.python for c in "\0\r\n")
            ),
            f"Supply an absolute Python path for worker class {name}",
        )
        require(
            nonempty(name)
            and wc.name == name
            and _capacity(wc)
            and _positive(wc.nodes)
            and (wc.max_concurrent is None or _positive(wc.max_concurrent))
            and _positive(wc.walltime)
            and (wc.numa_cores is None or (_positive(wc.numa_cores) and wc.numa_cores <= wc.cores))
            and type(wc.queue_delay) is int
            and wc.queue_delay >= 0,
            f"Invalid worker class {name}",
        )
        slurm.check_class(wc)
        require(wc.nodes == 1 or not wc.gpu, f"Multi-node worker class {name} must be CPU-only")
    require(
        plan["partitions"].keys() <= plan["classes"].keys()
        and all(nonempty(v) for v in plan["partitions"].values()),
        "Invalid worker partitions",
    )
    require(
        plan.get("slurm_memory", "per_node") in ("per_node", "per_cpu"), "Invalid Slurm memory mode"
    )
    ranks.check_mpi(plan.get("slurm_mpi"))
    policy = Policy(**plan["policy"])
    require(
        policy.placement.keys() <= {"cpus", "slurm"},
        "Use pool resources for per-task placement",
    )
    return policy


def check_task(task, previous, policy, classes, *, expandable):
    """Both the initial graph and each discovered addition must be topologically ordered."""
    require(isinstance(task, Task) and isinstance(task.step, dict), "Expected a Task")
    require(valid_id(task.id) and task.id not in previous, f"Invalid or duplicate task {task.id}")
    require(type(task.repeatable) is bool and type(task.expand) is bool, "Invalid task flags")
    require(not task.expand or expandable, "An expandable task needs a decision program")
    require(
        _positive(task.expand_timeout)
        and (task.expand_memory is None or _positive(task.expand_memory)),
        f"Invalid expansion resources at {task.id}",
    )
    dispatch.validate_probes(task.probes)
    r = task.resources
    require(
        isinstance(r, Resources)
        and _capacity(r)
        and _positive(r.nodes)
        and _positive(r.seconds)
        and type(r.exclusive) is bool
        and (r.host is None or nonempty(r.host))
        and type(r.numa) is bool
        and (r.worker_class is None or nonempty(r.worker_class))
        and (r.local_to is None or nonempty(r.local_to)),
        f"Invalid resources at {task.id}",
    )
    # srun places remote ranks itself. Only CPU counts and memory reach every node.
    require(
        r.nodes == 1 or not (r.gpu or r.host or r.numa),
        f"Multi-node task {task.id} cannot request GPUs, a host or NUMA placement",
    )
    require(any(r.fits(c) for c in classes), f"Impossible task {task.id}: fits no worker class")
    if task.expand and task.expand_memory is not None:
        require(
            any(c.nodes == r.nodes and c.memory >= task.expand_memory for c in classes),
            f"Impossible expansion {task.id}: fits no worker class",
        )
    step = task.step
    require(
        not {"cache", "cache_name", "observed", "refresh_reason"}.intersection(step),
        "Use the policy to control reuse and observation",
    )
    require(nonempty(step.get("name")), "A task needs a step name")
    rule = policy.reuse.get(step["name"], policy.reuse.get("*", {}))
    mode = "off" if rule.get("mode", "fresh") == "fresh" else "use"
    flow_spec.validate({**step, "cache": mode}, previous)
    # Locality follows a consumed output, so the upstream has finished before release.
    require(
        r.local_to is None or r.local_to in task.dependencies,
        f"Task {task.id} must read an output of its local_to task",
    )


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
                capture.verify_artifact(view, row)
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
        files[path] = capture.snapshot_file(store, source)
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


def request(plan, policy, task, nodes, observed, devices, *, cuda_order=None, launcher=None):
    """Resolve bytes without a database. The importer adds actual upstream artifact links.

    A multi-node request keeps the command's own executable and argv. Its
    rank layout is a condition. The worker's pinned srun is recorded beside
    the identity, like the Python that runs a single-node payload.
    """
    settings = plan["execution"]
    step = task.step
    decision = policy.decision(step["name"], observed, record_miss=True)
    inputs = [{"path": p, "blob": plan["files"][p]} for p in step.get("files", [])]
    for path, ref in sorted(step.get("inputs", {}).items()):
        if isinstance(ref, str):
            inputs.append({"path": path, "blob": plan["artifacts"][ref], "artifact": ref})
        else:
            sha = nodes[ref["step"]]["outputs"][ref["output"]]
            inputs.append({"path": path, "blob": sha})
    # Named hits can deliberately differ from the request. A downstream
    # identity follows the computation that actually produced its inputs.
    parents = {
        key: {"key": nodes[key].get("producer_key", nodes[key]["key"])} for key in task.dependencies
    }
    conditions = dispatch._conditions(step, decision, parents)
    # A host restriction can stand for machine-local (unstaged) dependencies.
    # A CPU or GPU assignment is observable by the command through its environment.
    if task.resources.host is not None:
        conditions["host"] = task.resources.host
    # Locality can stand for the same unstaged state, left by one exact upstream computation.
    if task.resources.local_to is not None:
        conditions["local_to"] = parents[task.resources.local_to]["key"]
    spread = {}
    if task.resources.nodes > 1:
        require(launcher is not None, "A multi-node request needs a worker's srun", "corrupt")
        conditions["launch"] = ranks.launch(
            task.resources.nodes, task.resources.cores, plan.get("slurm_mpi")
        )
        spread["launcher"] = launcher
    fields = {
        **plan["programs"][step["argv"][0]],
        "argv": step["argv"],
        "cwd": plan["cwd"],
        "code": [{"path": p, "blob": plan["files"][p]} for p in step.get("code", [])],
        "inputs": inputs,
        "conditions": conditions,
        "environment": payload.command_environment(
            task.resources.cores,
            devices,
            cuda_order=cuda_order,
            thread_variables=settings["thread_variables"],
        ),
        "timeout_ms": 1000 * step.get("timeout", settings["default_timeout"]),
        "output_limit": None,
        "stream_limit": settings["stream_limit"],
        "outputs": sorted(step.get("outputs", [])),
        "cache": decision["cache"],
        **{
            k: decision[k]
            for k in ("cache_name", "refresh_reason")
            if decision["cache"] != "off" and k in decision
        },
        "step": step["name"],
        "observed": observed,
        "about": step.get("about", []),
        "reason": step.get("reason"),
        **spread,
    }
    return fields, decision, flow_cache.key(fields)


def config(
    study,
    run_id,
    classes,
    allocation_limit,
    *,
    max_allocations,
    max_compute_seconds=None,
    max_storage_bytes=None,
    sharing=None,
    cache_slots=None,
    failure_mode,
    max_tasks,
    max_attempts,
    policy,
    partitions,
    slurm_memory,
    lease_seconds,
    idle_seconds,
    starvation_seconds,
    slurm_mpi=None,
    execution=None,
):
    classes = list(classes)
    if sharing is not None:
        require(
            isinstance(sharing, (str, Path)) and nonempty(str(sharing)),
            "Supply a shared computation directory",
        )
    require(all(isinstance(c, WorkerClass) for c in classes), "Expected worker classes")
    require(len({c.name for c in classes}) == len(classes), "Duplicate worker class")
    plan = {
        "version": VERSION,
        "execution": execution_settings() if execution is None else execution,
        "cache_slots": cache_slots,
        "study": study,
        "run_id": run_id,
        "classes": {c.name: asdict(c) for c in classes},
        "allocation_limit": allocation_limit,
        "max_allocations": allocation_limit * 3 if max_allocations is None else max_allocations,
        "max_compute_seconds": max_compute_seconds,
        "max_storage_bytes": max_storage_bytes,
        "sharing": str(Path(sharing).resolve()) if sharing is not None else None,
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
    if slurm_mpi is not None:
        plan["slurm_mpi"] = slurm_mpi
    check_config(plan)
    canonical(plan)
    return plan
