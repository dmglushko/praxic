"""A saved scientific experiment reuses the ordinary dispatch and worker protocol.

Opening a plan reads only records and blobs. Running it is an explicit decision
to execute the saved code with the specified local runtime and worker policy.
"""

from __future__ import annotations

import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from . import capture, dispatch, flow_spec
from .graph import View
from .policy import Policy
from .records import nonempty, require, typed
from .store import METADATA, Error, canonical

if TYPE_CHECKING:
    from .science import Science

KIND = "experiment_plan"
_RUNTIME = ("executable", "executable_target", "executable_digest")
_OPTIONS = ("engine", "jobs", "stage_seconds", "policy")


def _pin(store, cwd, stage):
    step = stage.step
    code, files = step.get("code", []), step.get("files", [])
    for name in code + files:
        source = cwd / name
        require(source.resolve(strict=True) == source, f"Symlink in {name}", "unsafe_path")
    req = capture.prepare(store, step["argv"], cwd=cwd, code=code, inputs=files)
    return {k: req[k] for k in (*_RUNTIME, "code", "inputs")}


def _resolve(store, stages, scope):
    """Retain the typed scientific inputs in the recipe. Stage only their artifacts."""
    parents, resolved, files = set(), [], set()
    for stage in stages:
        step = stage.step
        inputs = {}
        for path, key in step.get("inputs", {}).items():
            if isinstance(key, dict):
                inputs[path] = key
                continue
            parents.add(key)
            source = store.get(key)
            if source["kind"] == "file_result":
                require(canonical(source["scope"]) == canonical(scope), "Input scope differs")
                files.add(key)
                key = source["artifact"]
            artifact = typed(store, key, "artifact")
            capture.verify_artifact(store, artifact)
            inputs[path] = key
        for key in step.get("about", []):
            require(
                store.get(key)["kind"] in flow_spec.EXPLANATIONS,
                "Invalid explanation for a step",
            )
            parents.add(key)
        if inputs:
            step = {**step, "inputs": inputs}
        resolved.append(replace(stage, step=step))
    return resolved, sorted(parents), sorted(files)


def _definition(store, row):
    """Validate a saved plan offline. This never consults a live runtime or working tree."""
    require(row["version"] == 1 and nonempty(row["text"]), "Invalid experiment version or title")
    policy = Policy(**row["policy"])
    stages = [dispatch.Stage(**entry) for entry in row["stages"]]
    dispatch.validate(stages, row["engine"], policy, row["jobs"], row["stage_seconds"])
    resolved, parents, files = _resolve(store, stages, row["scope"])
    require(parents == row["parents"], "Experiment inputs differ from its dependencies", "corrupt")
    materials = row["materials"]
    require(set(materials) == {s.id for s in stages}, "Incomplete experiment sources")
    sources = {}
    for stage in stages:
        pin = materials[stage.id]
        require(
            set(pin) == {*_RUNTIME, "code", "inputs"}
            and pin["executable"] == stage.step["argv"][0]
            and nonempty(pin["executable_target"])
            and nonempty(pin["executable_digest"]),
            "Wrong runtime for saved stage",
        )
        for field, role in (("code", "code"), ("files", "inputs")):
            require(
                [f["path"] for f in pin[role]] == stage.step.get(field, []),
                "Experiment files differ from the stage definition",
            )
            for f in pin[role]:
                path, sha = f["path"], f["blob"]
                if path not in sources:
                    store.blob_size(sha)
                    sources[path] = sha
                require(sources[path] == sha, f"Two versions of {path} in one plan")
    return resolved, files, sources


def inspect_plan(store, row):
    """List scientific file premises after checking the complete archived configuration."""
    try:
        if row["engine"] == "native":
            from .pool.experiments import definition

            return definition(store, row)[1]
        return _definition(store, row)[1]
    except Error:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, IndexError) as exc:
        raise Error("corrupt", f"Invalid experiment plan: {exc}") from exc


def plan_ids(store, submission):
    return [k for k in submission["parents"] if store.get(k)["kind"] == KIND]


def run_plans(store, runs):
    plans = set()
    for key in runs:
        run = typed(store, key, "manager_run")
        plans.update(plan_ids(store, typed(store, run["submission"], "submission")))
    return sorted(plans)


def verify_submission(store, submission, nodes):
    """Require the scheduled stages and their actual bytes to match the cited recipe."""
    plans = plan_ids(store, submission)
    if not plans:
        return
    require(len(plans) == 1, "A submission must identify a single plan", "corrupt")
    recipe = typed(store, plans[0], KIND)
    stages, _, _ = _definition(store, recipe)
    require(
        recipe["study"] == submission["study"]
        and all(canonical(recipe[k]) == canonical(submission[k]) for k in _OPTIONS)
        and canonical({s.id: asdict(s) for s in stages}) == canonical(submission["stages"]),
        "Submission differs from its saved plan",
        "corrupt",
    )
    for name, result in nodes.items():
        req = typed(store, result["request"], "request")
        pin = recipe["materials"][name]
        require(
            all(req[k] == pin[k] for k in (*_RUNTIME, "code"))
            and [f for f in req["inputs"] if "artifact" not in f] == pin["inputs"],
            f"Runtime or source differs from the saved plan at {name}",
            "corrupt",
        )


def _save(science, study, fields, parents):
    row = {**fields, "parents": parents, "study": study}
    for key in inspect_plan(science.store, row):
        require(science.status(key)["status"] == "available", "Unavailable file result")
    record = science.store.add(KIND, study, fields, parents=parents)
    return Experiment(science, record["id"])


def create(science, text, *, scope, stages, cwd, jobs, stage_seconds, policy):
    policy = Policy() if policy is None else policy
    stages = list(stages)
    jobs = dispatch.local_jobs(stages, policy, jobs, stage_seconds)
    cwd = Path(cwd).resolve(strict=True)
    require(cwd.is_dir(), "Expected an experiment directory")
    _, parents, _ = _resolve(science.store, stages, scope)
    fields = {
        "version": 1,
        "text": text,
        "scope": scope,
        "stages": [asdict(s) for s in stages],
        "materials": {s.id: _pin(science.store, cwd, s) for s in stages},
        "engine": "local",
        "policy": asdict(policy),
        "jobs": jobs,
        "stage_seconds": stage_seconds,
    }
    return _save(science, science.study, fields, parents)


def _restore(store, row, sources):
    """Publish a whole read-only source tree once. Verify an existing tree on each launch."""
    base = store.path.resolve() / "experiments"
    base.mkdir(exist_ok=True)
    require(base.resolve() == base, "Invalid experiment directory")
    dest = base / row["id"]
    with store.lock(f"experiment:{row['id']}"):
        if not dest.exists():
            with tempfile.TemporaryDirectory(dir=base) as tmp:
                folder = Path(tmp) / "sources"
                folder.mkdir()
                for path, sha in sources.items():
                    target = folder / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as stream:
                        store.copy_blob(sha, stream)
                    target.chmod(0o400)
                folder.rename(dest)
        require(dest.resolve() == dest and dest.is_dir(), "Invalid saved source directory")
        for stage in row["stages"]:
            pin = _pin(store, dest, dispatch.Stage(**stage))
            require(
                pin == row["materials"][stage["id"]],
                f"Runtime or restored input changed at {stage['id']}",
                "experiment_drift",
            )
    return dest


@dataclass(frozen=True)
class Experiment:
    """An immutable plan. All run and result identifiers are project record IDs."""

    science: Science
    id: str

    @property
    def record(self):
        return typed(self.science.store, self.id, KIND)

    def configure(
        self, *, jobs=None, policy=None, stage_seconds=None, allocation_limit=None, pool=None
    ):
        """Derive a pool or local plan using the original archived materials.

        ``pool`` maps pool execution settings (worker classes, partitions,
        Slurm memory and MPI modes, sharing and study limits) to new values.
        Tasks, the decision program, source files and runtime pins stay frozen.
        """
        row = self.record
        fields = {k: v for k, v in row.items() if k not in METADATA}
        if row["engine"] == "native":
            from .pool.experiments import settings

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
                fields["pool"] = settings(
                    self.science.store, row, Policy(**fields["policy"]), changes
                )
            return _save(self.science, row["study"], fields, row["parents"])
        require(
            allocation_limit is None and pool is None,
            "Only pools have an allocation limit or pool settings",
            "invalid_argument",
        )
        fields["engine"] = "local"
        if policy is not None:
            require(isinstance(policy, Policy), "Supply a worker policy")
            previous = Policy(**row["policy"])
            if jobs is None and (
                previous.placement != policy.placement
                or ("cuda" in previous.record) != ("cuda" in policy.record)
            ):
                # A narrower placement can reduce the limit. Increasing an existing
                # limit, including a deliberate serial choice, needs an explicit jobs.
                jobs = min(row["jobs"], dispatch.default_jobs(len(row["stages"]), policy))
            fields["policy"] = asdict(policy)
        for key, value in (("jobs", jobs), ("stage_seconds", stage_seconds)):
            if value is not None:
                fields[key] = value
        return _save(self.science, row["study"], fields, row["parents"])

    def prepare_pool(self, name, *, directory=None):
        """Freeze a submission without launching workers."""
        from .pool.experiments import prepare

        return prepare(self, name, directory)

    def open_pool(self, name):
        """Open an existing submission without creating or changing any files."""
        from .pool.experiments import open_pool

        return open_pool(self, name)

    def run(self, run_id, *, env=None, timeout=600, directory=None):
        """Resume a named submission, or apply the saved reuse policy for a new name."""
        require(nonempty(run_id), "Supply a run ID")
        require(type(timeout) is int and timeout > 0, "Supply a positive timeout in seconds")
        row = self.record
        if row["engine"] == "native":
            require(env is None, "Pool commands use the declared environment")
            pool = self.prepare_pool(run_id, directory=directory)
            status = pool.run_local(timeout=timeout)
            require(
                status["complete"],
                f"Pool is incomplete. Inspect {pool.directory} and resume after checking limits.",
                "incomplete_graph",
            )
            result = pool.publish(self.science.store)
            require(
                result["status"] == "succeeded",
                f"Native run {result['id']} ended with status {result['status']}",
                "run_failed",
            )
            return result["id"]
        require(directory is None, "Only worker pools accept a queue directory")
        dispatch.require_local(row["engine"])
        require(self.science.status(self.id)["status"] == "available", "Unavailable experiment")
        store = self.science.store
        stages, _, sources = _definition(store, row)
        submission = dispatch.prepare(
            store,
            row["study"],
            run_id,
            stages,
            cwd=_restore(store, row, sources),
            jobs=row["jobs"],
            stage_seconds=row["stage_seconds"],
            policy=Policy(**row["policy"]),
            parents=[self.id],
        )
        return submission.run(env=env, timeout=timeout)["id"]

    def history(self):
        """Include unfinished and failed submissions, even if a later attempt succeeded."""
        view = View(self.science.store)
        view.require_complete()
        rows = {}
        for sub in view.related("submission", self.id):
            row = {"submission": sub["id"], "name": sub["run_id"], "runs": [], "failures": []}
            if sub["engine"] == "native":
                row.update(directory=sub["directory"], publications={})
            rows[sub["id"]] = row
        for kind, field in (("manager_run", "runs"), ("manager_failure", "failures")):
            for event in view.related_many(kind, rows):
                row = rows.get(event["submission"])
                if row is not None:
                    row[field].append(event["id"])
                    if field == "runs" and "publications" in row:
                        row["publications"][event["id"]] = event["status"]
        return sorted(rows.values(), key=lambda row: row["name"])

    def report(self, run):
        """Reopen a single attempt after verifying that it belongs to this plan."""
        store = self.science.store
        require(run_plans(store, [run]) == [self.id], "Run belongs to a different experiment")
        return dispatch.inspect_run(store, run)

    def result(self, run, *, node, output, metric):
        """Read a named integer from this run's one-case JSON output."""
        self.report(run)
        row = self.record
        experiment = self.science.from_runs(
            [run], node=node, output=output, text=row["text"], scope=row["scope"]
        )
        case = self.science.manifest(experiment)["metrics"][0]["case_id"]
        return self.science.result(experiment, case, metric)

    def file(self, run, *, node, output, text):
        """Keep a named binary or text file with its producing run."""
        self.report(run)
        return self.science.file_result(
            run=run, node=node, output=output, text=text, scope=self.record["scope"]
        )
