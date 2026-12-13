"""Approved workflow jobs on the script server's locked reservation ledger."""

from contextlib import closing, contextmanager
import fcntl
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time

from . import _jobs, launch
from .project import _file, _local
from .workflow import load_workflow


def _check_workflow(project, spec, manifest, root):
    name = spec["workflow"]
    if not isinstance(name, str) or Path(name).name != "workflow.json" or name in spec["files"]:
        raise ValueError("Expected a workflow.json pin")
    _jobs._check_files(project, dict(spec, script=name))
    path = project / name
    folder = path.parent
    pins = {project / key for key in spec["files"]} | {path}
    if any(not p.is_relative_to(folder) or p.is_relative_to(root) or p == manifest for p in pins):
        raise ValueError("Expected workflow files outside server state")
    # Reject undeclared helpers (including bytecode) even if imports could find them.
    directories = {parent for p in pins for parent in p.parents if parent.is_relative_to(folder)}
    for directory in directories:
        for member in directory.iterdir():
            if member in (manifest, root) and folder == project:
                continue
            if member not in pins and member not in directories:
                raise ValueError("Unexpected workflow directory member")
    for pin in pins:
        _file(pin)
    workflow = load_workflow(path)
    expected = {path, *(folder / item["path"] for item in workflow.inputs.values())}
    for node, module in workflow.modules.items():
        source = folder / workflow.nodes[node]["module"]
        if source not in (module.root, module.root / "module.json"):
            raise ValueError("Expected a direct module reference")
        expected.update(module.root / member for member in module.files)
    if pins != expected:
        raise ValueError("Pins must exactly match the workflow declarations")
    return workflow


def _validate(project, jobs, manifest, root):
    for name, spec in jobs.items():
        if not re.fullmatch(_jobs.IDENTIFIER, name) or not isinstance(spec, dict):
            raise ValueError("Invalid job definition")
        workflow = "workflow" in spec
        fields = (_jobs._FIELDS - {"script"}) | {"workflow"} if workflow else _jobs._FIELDS
        if set(spec) != fields or not isinstance(spec["files"], dict):
            raise ValueError("Invalid job fields")
        for key in ("cores", "max_new_stage_executions", "max_runs", "max_plans"):
            if type(spec[key]) is not int or not ((1 if key == "cores" else 0) <= spec[key] <= 2**31 - 1):
                raise ValueError(f"Invalid {key}")
        timeout = spec["timeout"]
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Invalid timeout")
        if workflow:
            _check_workflow(project, spec, manifest, root)
        else:
            script = spec["script"]
            if not isinstance(script, str) or not script.endswith(".py") or script in spec["files"]:
                raise ValueError("Invalid script")
            _jobs._check_files(project, spec)


@contextmanager
def open_jobs(manifest: Path, root: Path):
    manifest = _file(manifest).resolve(strict=True)
    document = json.loads(manifest.read_text(encoding="utf-8"), object_pairs_hook=_jobs._unique)
    if (not isinstance(document, dict) or set(document) != {"version", "jobs"}
            or type(document["version"]) is not int or document["version"] != 1
            or not isinstance(document["jobs"], dict) or not document["jobs"]):
        raise ValueError("Expected version 1 jobs manifest")
    root = _local(root).resolve(strict=True)
    jobs = document["jobs"]
    _validate(manifest.parent, jobs, manifest, root)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        server = Jobs(manifest.parent, jobs, root)
        server.manifest = manifest
        yield server
    finally:
        os.close(fd)


class Jobs(_jobs.Jobs):
    def discover(self):
        result = super().discover()
        for row in result["jobs"]:
            row["kind"] = "workflow" if "workflow" in self.jobs[row["job"]] else "script"
        return result

    def request(self, action, job, request_id, *, cancelled=None):
        if not isinstance(job, str) or "workflow" not in self.jobs.get(job, {}):
            return super().request(action, job, request_id)
        if (action not in _jobs._LIMIT or not isinstance(request_id, str)
                or not re.fullmatch(_jobs.IDENTIFIER, request_id)):
            return {"status": "invalid_request"}
        spec = self.jobs[job]
        with closing(sqlite3.connect(self.uri, uri=True)) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                prior = db.execute("SELECT job, action, result FROM requests WHERE token = ?",
                                   (request_id,)).fetchone()
                if prior:
                    if prior[:2] != (job, action):
                        return {"status": "request_conflict"}
                    return json.loads(prior[2]) if prior[2] else {"status": "unresolved"}
                if db.execute("SELECT 1 FROM requests WHERE result IS NULL").fetchone():
                    return {"status": "unresolved"}
                used, = db.execute("SELECT count(*) FROM requests WHERE job = ? AND action = ?",
                                   (job, action)).fetchone()
                if used >= spec[_jobs._LIMIT[action]]:
                    return {"status": "limit_reached"}
                try:
                    workflow = _check_workflow(self.project, spec, self.manifest, self.root)
                except (ValueError, OSError, RuntimeError):
                    return {"status": "pin_mismatch"}
                number = db.execute("INSERT INTO requests(token, job, action) VALUES (?, ?, ?)",
                                    (request_id, job, action)).lastrowid

            if action == "plan_job":
                result = {"status": "planned", "branches": workflow.branches, "nodes": len(workflow.nodes)}
            else:
                try:
                    result = _run(workflow.path, spec, self.root / f"run-{number}", cancelled)
                except (OSError, ValueError, OverflowError):
                    result = {"status": "error"}
            with db:
                db.execute("UPDATE requests SET result = ? WHERE id = ?", (json.dumps(result), number))
            return result


def _child():
    """Give the CLI the parent's process tracking directory for parallel stages."""
    from . import _launch_control
    from .cli import main

    directory = Path(sys.argv.pop(1))
    _launch_control.active = _launch_control.Control(directory, None, None, False)
    raise SystemExit(main())


def _run(path, spec, out, cancelled):
    cache = out.parent / "cache"
    if os.path.lexists(out) or not _local(cache).is_dir():
        raise ValueError("Expected a fresh output and private cache")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PRAXIC_")}
    env.update(PRAXIC_NO_CONFIG="1", PRAXIC_CACHE_DIR=str(cache))
    bootstrap = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                 "from praxic._workflow_job import _child; _child()")
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as stdout:
        command = [sys.executable, "-c", bootstrap, str(Path(__file__).resolve().parents[1]), tmp,
                   "workflow", "run", str(path), "--json", "--summary-only", "--out", str(out),
                   "--cache-dir", str(cache), "--cores", str(spec["cores"]),
                   "--max-new-stage-executions", str(spec["max_new_stage_executions"])]
        if cancelled is not None and cancelled.is_set():
            return {"status": "cancelled"}
        proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=stdout,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            deadline = time.monotonic() + spec["timeout"]
            while True:
                if cancelled is not None and cancelled.is_set():
                    launch._stop(proc, Path(tmp))
                    return {"status": "cancelled"}
                remaining = deadline - time.monotonic()
                try:
                    proc.wait(timeout=min(remaining, 0.1))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        launch._stop(proc, Path(tmp))
                        return {"status": "timeout"}
        except BaseException:
            launch._stop(proc, Path(tmp))
            raise
        stdout.seek(0)
        data = json.load(stdout)
    if not isinstance(data, dict) or data.get("out") != str(out):
        return {"status": "error"}
    status = data.get("status")
    if status == "budget_exceeded" and proc.returncode == 1:
        return _jobs._summary(data)
    report = out / "report.json"
    if (status not in ("ok", "partial", "failed") or proc.returncode != int(status == "failed")
            or not _local(report).is_file()):
        return {"status": "error"}
    result = _jobs._summary(dict(data, status="complete" if status == "ok" else status,
                                 cached=data.get("cache_hits"), executed=data.get("cache_misses")))
    result["report"] = f"{out.name}/report.json"
    return result
