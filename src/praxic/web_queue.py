"""Project-local queue editing, confirmation and monitoring for Studio."""

import csv
import hashlib
import json
import shlex
import subprocess
import threading

from .queue import queue_status, request_queue_control
from .queue_draft import QueueDraft
from .queue_resources import pool_status


def _path(project, value, base=None):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Choose a queue path")
    path = (base or project.root) / value
    if not path.resolve().is_relative_to(project.root) or path.is_symlink():
        raise ValueError("Choose a path inside the Studio project")
    return path.resolve()


def _document(draft):
    return {"plan": draft.data, "revision": hashlib.sha256(draft._revision).hexdigest()}


def _draft(project, body):
    path = _path(project, body["path"])
    if path.suffix.lower() != ".json":
        raise ValueError("Choose a .json plan file")
    if body.get("queueRevision") is None:
        if path.exists():
            raise ValueError("Plan already exists. Open it before editing.")
        draft = QueueDraft(path, project_directory=True)
    else:
        draft = QueueDraft.open(path, project_directory=True)
        if _document(draft)["revision"] != body["queueRevision"]:
            raise ValueError("Plan changed on disk. Reload it before continuing.")
    return draft


def _check_targets(project, draft):
    for job in draft.data["jobs"]:
        if not isinstance(job, dict):
            raise ValueError("Expected a job object")
        for key in ("workflow", "script"):
            if key in job:
                target = _path(project, job[key], draft.path.parent)
                if key == "workflow" and target.is_dir():
                    _path(project, "workflow.json", target)
        for value in job.get("inputs", []):
            _path(project, value, draft.path.parent)


def _monitor(project, directory):
    file = _path(project, "status.json", directory)
    if not file.is_file():
        raise ValueError("No queue status in this directory")
    status = queue_status(directory)
    if not all(isinstance(j, dict) and isinstance(j.get("id"), str) for j in status["jobs"]):
        raise ValueError("Invalid job in queue status")
    if "resource_pool" in status and not isinstance(status["resource_pool"], str):
        raise ValueError("Invalid resource pool in queue status")
    status["directory"] = str(directory.relative_to(project.root))
    return status


def _attempt(project, body, directory):
    status = _monitor(project, directory)
    job = next((j for j in status["jobs"] if j["id"] == body["job"]), None)
    if not job:
        raise ValueError("Job missing from this queue")
    which = body["stream"]
    if which in ("stdout", "stderr"):
        file = _path(project, job[which])
        if file.name != which + ".log" or not file.is_relative_to(directory) or not file.is_file():
            raise ValueError("Invalid attempt log")
        with file.open("rb") as stream:
            stream.seek(max(0, file.stat().st_size - 65536))
            return {"log": stream.read().decode(errors="replace")}
    if which == "results":
        file = _path(project, "report.csv", _path(project, job["output"]))
        if not file.is_file() or file.stat().st_size > 16_000_000:
            raise ValueError("Missing or oversized report")
        with file.open(newline="") as stream:
            return {"rows": list(csv.DictReader(stream))}
    raise ValueError("Unknown attempt file")


def _launch(project, body, draft, execute):
    _check_targets(project, draft)
    parent = draft.path.parent
    args = [str(project.python), "-I", "-m", "praxic", "queue"]
    flags = [str(draft.path), "--json"]
    if body.get("pool"):
        flags += ["--resource-pool", str(_path(project, body["pool"], parent))]
    check = subprocess.run([*args, "plan", *flags], cwd=parent, capture_output=True, text=True)
    if check.returncode:
        raise ValueError(check.stdout or check.stderr or "Could not plan this queue")
    plan = json.loads(check.stdout)
    if plan.get("resource_pool"):
        _path(project, plan["resource_pool"])
    out = _path(project, body["out"], parent)
    if out.exists():
        raise ValueError("Choose a new output directory")
    command = [*args, "run", *flags, "--out", str(out), "--expect-plan", plan["confirmation_sha256"]]
    if body.get("resume"):
        previous = _path(project, body["resume"])
        for job in _monitor(project, previous)["jobs"]:
            if job.get("output"):
                _path(project, job["output"])
        command += ["--resume-from", str(previous)]
    preview = shlex.join(command)
    if not execute:
        return {"plan": plan, "command": preview}
    if preview != body.get("command"):
        raise ValueError("The launch changed since confirmation. Review the plan again.")
    # Keep launch errors available even if the runner failed before publishing status.json.
    with project.lock:
        launches = vars(project).setdefault("_queue_launches", {})
        if out in launches and launches[out] is None:
            raise ValueError("Queue already starting")
        proc = subprocess.Popen(command, cwd=parent, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True)
        launches[out] = None

    def finish():
        output, _ = proc.communicate()
        with project.lock:
            if (out / "status.json").exists():
                launches.pop(out, None)
            else:
                launches[out] = output[-8192:].decode(errors="replace") or "Queue did not start"

    threading.Thread(target=finish, daemon=True).start()
    return {"directory": str(out.relative_to(project.root))}


def request(project, action, body):
    if action == "queue-open":
        path = _path(project, body["path"])
        if path.suffix.lower() != ".json":
            raise ValueError("Choose a .json plan file")
        draft = QueueDraft.open(path, project_directory=True)
        return _document(draft)
    if action in ("queue-save", "queue-plan", "queue-run"):
        draft = _draft(project, body)
        if action == "queue-save":
            draft.data = body["plan"]
            _check_targets(project, draft)
            # A browser round trip turns 1.0 into 1. Preserve the existing
            # representation of equivalent delays so resume fingerprints survive.
            if draft._revision is not None:
                saved = json.loads(draft._revision)
                old = {j.get("id"): j for j in saved["jobs"]}
                for job in draft.data["jobs"]:
                    previous = old.get(job.get("id"), {})
                    for key in ("timeout_s", "retry_backoff_s"):
                        if key in previous and type(job.get(key)) is int and job[key] == previous[key]:
                            job[key] = previous[key]
            if draft.dirty:
                draft.save()
            else:
                draft.validate()
            return _document(draft)
        if not draft.path.exists():
            raise ValueError("Save the plan before launching")
        return _launch(project, body, draft, action == "queue-run")
    directory = _path(project, body["directory"])
    if action == "queue-status":
        with project.lock:
            launches = getattr(project, "_queue_launches", {})
            if directory in launches and not (directory / "status.json").exists():
                if launches[directory] is not None:
                    raise ValueError(launches[directory])
                return {"state": "starting", "jobs": []}
        return _monitor(project, directory)
    if action == "queue-control":
        for file in ("status.json", ".control", ".control.lock", ".runner.lock"):
            _path(project, file, directory)
        return request_queue_control(directory, body["control"])
    if action == "queue-attempt":
        return _attempt(project, body, directory)
    if action == "queue-pool":
        return pool_status(_path(project, _monitor(project, directory)["resource_pool"]))
    raise ValueError("Unknown queue action")
