"""Saved native experiments. Only submission picks a queue and snapshots cache entries."""

from dataclasses import asdict
from pathlib import Path

from .. import capture, experiments, worker
from ..graph import View
from ..records import nonempty, require, typed
from ..store import canonical, digest
from . import Pool, Task, _freeze, _submit
from .spec import MIB
from .state import State, check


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
        check(len(source.blob(sha)) <= capture.MAX_FILE_BYTES, "Oversized experiment file")
    if plan["expand"] is not None:
        check(len(source.blob(plan["expand"])) <= MIB, "Oversized decision program")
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
