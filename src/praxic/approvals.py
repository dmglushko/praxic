"""Prepare and verify operator-owned job manifests without starting a server."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import _jobs, _workflow_job
from .catalog import _publish
from .project import _copy, _declarations, _file, _local, _validate_shapes, project_inventory

_TRUST = ("Workflow copies may contain raw data. Review all files and limits before serving. "
          "SHA-256 verifies integrity only. Execution runs trusted code without a sandbox.")


def _inventory_sha256(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def preview_approval(workflow: str | Path) -> dict:
    """List and fingerprint exactly the files an approved workflow would copy."""
    files = project_inventory(workflow, include_inputs=True)["files"]
    return {"status": "preview", "files": files, "inventory_sha256": _inventory_sha256(files),
            "inputs": [f["path"] for f in files if f["role"] == "input"], "trust": _TRUST}


@_validate_shapes
def check_approval(manifest: str | Path) -> dict:
    """Check the jobs manifest and current pins without opening a reservation ledger."""
    path = _file(manifest).resolve(strict=True)
    document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_jobs._unique)
    if (not isinstance(document, dict) or set(document) != {"version", "jobs"}
            or type(document["version"]) is not int or document["version"] != 1
            or not isinstance(document["jobs"], dict) or not document["jobs"]):
        raise ValueError("Expected version 1 jobs manifest")
    jobs = document["jobs"]
    # No state directory exists here. The manifest is already excluded from workflow pins
    # and, as a regular file, cannot contain any other files.
    _workflow_job._validate(path.parent, jobs, path, root=path)
    rows = []
    for name, spec in jobs.items():
        kind = "workflow" if "workflow" in spec else "script"
        rows.append({"job": name, "kind": kind, "file_count": 1 + len(spec["files"]),
                     **{key: spec[key] for key in ("cores", "timeout", "max_new_stage_executions",
                                                   "max_plans", "max_runs")}})
    return {"status": "ok", "manifest": str(path), "jobs": rows, "trust": _TRUST}


def prepare_approval(workflow: str | Path, *, out: str | Path, name: str,
                     include_inputs: bool = False, cores: int = 1, timeout: float = 60,
                     max_new_stage_executions: int = 0, max_plans: int = 1, max_runs: int = 0,
                     expected_inventory: str | None = None) -> dict:
    """Copy one declared workflow into a new private directory and check its jobs.json."""
    if not isinstance(name, str) or type(include_inputs) is not bool:
        raise ValueError("Expected a job name and a boolean include_inputs")
    destination = _local(out, new=True)
    source = _local(workflow)
    if source.is_dir():
        source /= "workflow.json"
    files = _declarations(source, None, None, None)
    inputs = sorted(key for key, (_, fields) in files.items() if fields["role"] == "input")
    if inputs and not include_inputs:
        raise ValueError("Copying raw inputs requires --include-inputs (include_inputs=True)")

    with TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp) / "pending"
        staged.mkdir(mode=0o700)
        pins = {}
        inventory = []
        for key, (path, fields) in sorted(files.items()):
            relative = f"graph/{key}"
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            record = dict(path=key, size=path.stat().st_size, included=True, **fields)
            with target.open("xb") as stream:
                pins[relative] = record["sha256"] = _copy(path, record, stream)
            inventory.append(record)
            if fields.get("executable"):
                target.chmod(0o700)
        digest = _inventory_sha256(inventory)
        if expected_inventory is not None and digest != expected_inventory:
            raise ValueError("The workflow inventory changed. Review the files again before preparing this job.")
        entry = "graph/workflow.json"
        spec = {"workflow": entry, "sha256": pins.pop(entry), "files": pins,
                "cores": cores, "timeout": timeout, "max_new_stage_executions": max_new_stage_executions,
                "max_plans": max_plans, "max_runs": max_runs}
        manifest = staged / "jobs.json"
        with manifest.open("x", encoding="utf-8") as stream:
            json.dump({"version": 1, "jobs": {name: spec}}, stream, indent=2, allow_nan=False)
            stream.write("\n")
        result = check_approval(manifest)
        _publish(staged, destination)
        return {**result, "manifest": str(destination / "jobs.json"), "inputs": inputs, "inventory_sha256": digest}
