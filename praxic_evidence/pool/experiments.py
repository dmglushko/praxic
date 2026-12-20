"""Saved native experiments. Only submission picks a queue and snapshots cache entries."""

from dataclasses import asdict
from pathlib import Path

from .. import experiments, worker
from ..engines.scheduling import WorkerClass
from ..graph import View
from ..policy import Policy
from ..records import nonempty, require, typed
from ..store import Error, canonical, digest
from . import Pool, Task, _freeze, _submit, spec
from .receipts import check
from .spec import MIB
from .state import State

# Execution settings a derived plan may change. The task graph, decision
# program, source files, artifacts and runtime pins stay frozen.
SETTINGS = (
    "allocation_limit",
    "classes",
    "partitions",
    "slurm_memory",
    "slurm_mpi",
    "sharing",
    "cache_slots",
    "max_allocations",
    "max_compute_seconds",
    "max_storage_bytes",
    "max_tasks",
    "max_attempts",
    "failure_mode",
    "lease_seconds",
    "idle_seconds",
    "starvation_seconds",
)
MATERIALS = ("cwd", "files", "programs", "artifacts", "about", "expand")


def create(science, text, *, tasks, scope, **options):
    """Retain scoped inputs in the recipe. Resolve them to artifacts for the worker."""
    tasks = list(tasks)
    require(all(isinstance(t, Task) for t in tasks), "Expected pool tasks")
    view = View(science.store)
    view.require_complete()
    resolved, parents, _ = experiments._resolve(view, tasks, scope)
    frozen = _freeze(view, science.study, "unscheduled", resolved, **options)
    fields = {
        "version": 1,
        "text": text,
        "scope": scope,
        "engine": "native",
        "policy": frozen["policy"],
        "stages": [asdict(t) for t in tasks],
        "pool": {
            k: v for k, v in frozen.items() if k not in {"study", "run_id", "tasks", "policy"}
        },
    }
    return experiments._save(science, science.study, fields, parents)


def configure(science, row, fields, *, jobs, stage_seconds, policy, allocation_limit, pool):
    require(
        jobs is None and stage_seconds is None,
        "Use allocation_limit or pool settings for a pool",
        "invalid_argument",
    )
    require(
        pool is None or isinstance(pool, dict),
        "Supply pool settings as a mapping",
        "invalid_argument",
    )
    changes = dict(pool or {})
    if allocation_limit is not None:
        require(
            changes.get("allocation_limit", allocation_limit) == allocation_limit,
            "Two different allocation limits",
            "invalid_argument",
        )
        changes["allocation_limit"] = allocation_limit
    if policy is not None:
        require(isinstance(policy, Policy), "Supply a worker policy")
        fields["policy"] = asdict(policy)
    if changes or policy is not None:
        fields["pool"] = settings(science.store, row, Policy(**fields["policy"]), changes)
    return experiments._save(science, row["study"], fields, row["parents"])


def preview(row, executable, blockers):
    """Report the frozen initial stages and extra programs for dynamic branches."""
    frozen = row["pool"]
    programs = {path: executable(pin) for path, pin in frozen["programs"].items()}
    initial = {t["step"]["argv"][0] for t in row["stages"]}
    for path, status in programs.items():
        if path not in initial and not (
            status["present"] and status["target_matches"] and status["digest_matches"]
        ):
            blockers.append(
                {"code": "experiment_drift", "message": f"Changed branch executable {path}"}
            )
    limits = {k: v for k, v in frozen.items() if k.startswith("max_") or k == "allocation_limit"}
    stages = []
    for entry in row["stages"]:
        stage = Task.load(entry)
        path = stage.step["argv"][0]
        pin = dict(frozen["programs"][path])
        for field, role in (("code", "code"), ("files", "inputs")):
            pin[role] = [
                {"path": name, "blob": frozen["files"][name]} for name in stage.step.get(field, [])
            ]
        details = {k: entry[k] for k in ("resources", "expand", "repeatable")}
        if stage.expand:
            details.update(expand_timeout=stage.expand_timeout, expand_memory=stage.expand_memory)
        stages.append((stage, pin, programs[path], details))
    return limits, stages, {"pool": frozen, "executables": programs}


def settings(store, row, policy, changes):
    """Return the pool fields of a derived plan. Validate them like a new recipe."""
    frozen = sorted(changes.keys() & {*MATERIALS, "sources", "runtimes", "tasks"})
    require(
        not frozen,
        f"Save a new plan to change frozen materials: {', '.join(frozen)}",
        "invalid_argument",
    )
    unknown = sorted(set(changes) - set(SETTINGS))
    require(not unknown, f"Unknown pool settings: {', '.join(unknown)}", "invalid_argument")
    pool = row["pool"]
    merged = {k: pool.get(k) for k in SETTINGS}
    merged.update(changes)
    merged["slurm_memory"] = merged["slurm_memory"] or "per_node"
    classes = merged.pop("classes")
    if isinstance(classes, dict):
        classes = list(classes.values())
    require(
        isinstance(classes, (list, tuple)), "Supply worker classes as a list", "invalid_argument"
    )
    try:
        classes = [WorkerClass(**c) if isinstance(c, dict) else c for c in classes]
    except TypeError as exc:
        raise Error("invalid_argument", f"Invalid worker class: {exc}") from exc
    sharing = merged["sharing"]
    if sharing is not None:
        require(
            isinstance(sharing, (str, Path))
            and nonempty(str(sharing))
            and Path(sharing).is_absolute()
            and not Path(sharing).resolve().is_relative_to(store.path.resolve()),
            "Supply an absolute sharing directory outside .praxic",
            "invalid_argument",
        )
    config = spec.config(
        row["study"],
        "unscheduled",
        classes,
        merged.pop("allocation_limit"),
        policy=policy,
        execution=pool["execution"],
        **merged,
    )
    result = {k: v for k, v in config.items() if k not in {"study", "run_id", "policy"}}
    # Deriving a plan preserves its archived bytes and original execution defaults.
    result.update({k: pool[k] for k in MATERIALS})
    return result


def definition(source, row, run_id="unscheduled"):
    """Reconstruct a manifest from records alone, before choosing reuse candidates."""
    check(
        row["version"] == 1 and row["engine"] == "native" and nonempty(row["text"]),
        "Invalid native experiment",
    )
    tasks = [Task.load(entry) for entry in row["stages"]]
    resolved, parents, files = experiments._resolve(source, tasks, row["scope"])
    check(parents == row["parents"], "Experiment inputs differ from its dependencies")
    frozen = row["pool"]
    check(
        not {"study", "run_id", "tasks", "policy", "cache", "experiment"}.intersection(frozen),
        "Ambiguous experiment fields",
    )
    plan = {
        **frozen,
        "study": row["study"],
        "policy": row["policy"],
        "run_id": run_id,
        "tasks": [asdict(t) for t in resolved],
    }
    State({**plan, "cache": {}})
    artifacts = {
        key: typed(source, key, "artifact")["blob"]
        for task in resolved
        for key in task.step.get("inputs", {}).values()
        if isinstance(key, str)
    }
    about = {key for task in resolved for key in task.step.get("about", [])}
    check(
        artifacts == plan["artifacts"] and sorted(about) == plan["about"],
        "Unexpected native experiment inputs",
    )
    for path, sha in plan["files"].items():
        worker.check_paths([path], [], [])
        source.blob_size(sha)
    if plan["expand"] is not None:
        check(source.blob_size(plan["expand"]) <= MIB, "Oversized decision program")
    for path, pin in plan["programs"].items():
        check(
            set(pin) == set(experiments._RUNTIME)
            and Path(path).is_absolute()
            and path == pin["executable"]
            and Path(pin["executable_target"]).is_absolute()
            and nonempty(pin["executable_digest"]),
            "Wrong runtime for saved task",
        )
    return plan, files


def verify(source, submission, plan):
    """Check that the receipt used this exact plan, including all dynamic materials."""
    saved = experiments.plan_ids(source, submission)
    if not saved and "experiment" not in plan:
        return
    check(saved == [plan.get("experiment")], "Mismatched native experiment")
    row = typed(source, saved[0], experiments.KIND)
    expected, _ = definition(source, row, plan["run_id"])
    expected.update(experiment=saved[0], cache=plan["cache"])
    check(canonical(plan) == canonical(expected), "Pool differs from its saved experiment")


def prepare(experiment, run_id, directory):
    """Stage an experiment for manual workers, local launch or Slurm."""
    require(nonempty(run_id), "Supply a run ID")
    science, row = experiment.science, experiment.record
    require(row["engine"] == "native", "Expected a native pool plan")
    require(science.status(experiment.id)["status"] == "available", "Unavailable experiment")
    plan, _ = definition(science.store, row, run_id)
    plan["experiment"] = experiment.id
    if directory is None:
        directory = science.store.root / "pools" / digest(canonical([row["study"], run_id]))
    return _submit(science.store, plan, directory)


def open_pool(experiment, name):
    """Read an existing queue, including after withdrawal, without preparing or recovering."""
    store = experiment.science.store
    match = [item for item in experiment.history() if item["name"] == name]
    require(len(match) == 1, "Unknown or ambiguous submission", "not_found")
    sub = typed(store, match[0]["submission"], "submission")
    require(sub["engine"] == "native", "Expected a pool submission")
    pool = Pool(sub["directory"])
    check(pool.submission == sub["id"], "Different pool in the saved directory")
    verify(store, sub, pool.manifest)
    return pool
