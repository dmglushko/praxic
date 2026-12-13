"""Operator-owned job policy and durable local reservations."""

from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3

from . import launch


IDENTIFIER = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
_LIMIT = {"plan_job": "max_plans", "execute_job": "max_runs"}
_FIELDS = {"script", "sha256", "files", "cores", "timeout", "max_new_stage_executions",
           "max_runs", "max_plans"}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _check_files(project, job):
    for name, digest in [(job["script"], job["sha256"]), *job["files"].items()]:
        if (not isinstance(name, str) or not name or Path(name).is_absolute()
                or ".." in Path(name).parts or "\\" in name or name == "."
                or str(Path(name)) != name or not isinstance(digest, str)
                or not re.fullmatch("[0-9a-f]{64}", digest)):
            raise ValueError("Invalid file pin")
        path = project / name
        if path.resolve(strict=True) != path or not path.is_file():
            raise ValueError("Expected regular project file without symlinks")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("File digest changed")


def _load(manifest):
    document = json.loads(manifest.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    if (not isinstance(document, dict) or set(document) != {"version", "jobs"}
            or type(document["version"]) is not int or document["version"] != 1
            or not isinstance(document["jobs"], dict) or not document["jobs"]):
        raise ValueError("Expected version 1 jobs manifest")
    for name, job in document["jobs"].items():
        if (not re.fullmatch(IDENTIFIER, name) or not isinstance(job, dict) or set(job) != _FIELDS
                or not isinstance(job["script"], str) or not job["script"].endswith(".py")
                or not isinstance(job["files"], dict) or job["script"] in job["files"]):
            raise ValueError("Invalid job definition")
        for key in ("cores", "max_new_stage_executions", "max_runs", "max_plans"):
            minimum = 1 if key == "cores" else 0
            if type(job[key]) is not int or not (minimum <= job[key] <= 2**31 - 1):
                raise ValueError(f"Invalid {key}")
        timeout = job["timeout"]
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Invalid timeout")
        _check_files(manifest.parent, job)
    return document["jobs"]


@contextmanager
def open_jobs(manifest: Path, root: Path):
    manifest = manifest.resolve(strict=True)
    jobs = _load(manifest)
    root = root.resolve(strict=True)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield Jobs(manifest.parent, jobs, root)
    finally:
        os.close(fd)


def _summary(result):
    status = result.get("status")
    if status not in ("complete", "partial", "planned", "failed", "timeout", "cancelled", "budget_exceeded"):
        status = "error"
    counts = {key: result[key] for key in ("branches", "new", "cached", "shared", "executed",
                                          "reused", "new_stage_executions")
              if type(result.get(key)) is int}
    return {"status": status, **counts}


class Jobs:
    def __init__(self, project, jobs, root):
        self.project = project
        self.jobs = jobs
        self.root = root
        ledger = root / "jobs.sqlite3"
        self.uri = ledger.as_uri() + "?mode=rw"
        policy = hashlib.sha256(json.dumps([str(project), jobs], sort_keys=True).encode()).hexdigest()
        if not any(root.iterdir()):
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute("BEGIN")
                db.execute("CREATE TABLE policy (digest TEXT NOT NULL)")
                db.execute("INSERT INTO policy VALUES (?)", (policy,))
                db.execute("""CREATE TABLE requests (
                    id INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL, job TEXT NOT NULL,
                    action TEXT NOT NULL, result TEXT)""")
        if ledger.is_symlink() or not ledger.is_file():
            raise ValueError("Expected empty root or existing ledger")
        with closing(sqlite3.connect(self.uri, uri=True)) as db:
            if db.execute("SELECT digest FROM policy").fetchall() != [(policy,)]:
                raise ValueError("Output root belongs to a different policy")
        cache = root / "cache"
        cache.mkdir(exist_ok=True)
        if cache.is_symlink():
            raise ValueError("Invalid cache")

    def discover(self):
        with closing(sqlite3.connect(self.uri, uri=True)) as db:
            used = {(job, action): n for job, action, n in db.execute(
                "SELECT job, action, count(*) FROM requests GROUP BY job, action")}
            return {"jobs": [
                {"job": name, "cores": job["cores"], "timeout": job["timeout"],
                 "max_new_stage_executions": job["max_new_stage_executions"],
                 "plans_left": job["max_plans"] - used.get((name, "plan_job"), 0),
                 "runs_left": job["max_runs"] - used.get((name, "execute_job"), 0)}
                for name, job in self.jobs.items()
            ]}

    def request(self, action, job, request_id, *, cancelled=None):
        if (action not in _LIMIT or not isinstance(job, str) or job not in self.jobs
                or not isinstance(request_id, str) or not re.fullmatch(IDENTIFIER, request_id)):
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
                # A crash can leave a child alive. Never retry or overlap an unknown attempt.
                if db.execute("SELECT 1 FROM requests WHERE result IS NULL").fetchone():
                    return {"status": "unresolved"}
                used, = db.execute("SELECT count(*) FROM requests WHERE job = ? AND action = ?",
                                   (job, action)).fetchone()
                if used >= spec[_LIMIT[action]]:
                    return {"status": "limit_reached"}
                try:
                    perform = self._prepare(action, spec, cancelled)
                except (ValueError, OSError, RuntimeError):
                    return {"status": "pin_mismatch"}
                number = db.execute("INSERT INTO requests(token, job, action) VALUES (?, ?, ?)",
                                    (request_id, job, action)).lastrowid

            try:
                result = perform(number)
            except (OSError, ValueError, OverflowError):
                result = {"status": "error"}
            with db:
                db.execute("UPDATE requests SET result = ? WHERE id = ?", (json.dumps(result), number))
            return result

    def _prepare(self, action, spec, cancelled):
        """Check pins inside the reservation transaction, defer launch until commit."""
        _check_files(self.project, spec)
        script = self.project / spec["script"]

        def perform(number):
            options = {"cache": self.root / "cache", "timeout": spec["timeout"], "use_config": False,
                       "cancelled": cancelled}
            if action == "plan_job":
                return _summary(launch.plan_script(script, **options))
            out = self.root / f"run-{number}"
            result = _summary(launch.run_script(
                script, out=out, cores=spec["cores"],
                max_new_stage_executions=spec["max_new_stage_executions"], **options))
            if (result["status"] in ("complete", "partial", "failed")
                    and (out / "report.json").is_file()):
                result["report"] = f"{out.name}/report.json"
            return result

        return perform
