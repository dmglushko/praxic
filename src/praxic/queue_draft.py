"""Edit local queue documents without importing experiment code."""

from __future__ import annotations

import fcntl
import json
import os
import stat
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from ._evidence import load_json
from .config import config_path, load_config, read_config, resolve_config
from .queue import _fields, _integer, _plan_queue


def _project_settings(directory: Path):
    """Mirror automatic config discovery in a child started in directory."""
    directory = directory.resolve()
    env = os.environ.copy()
    for key in ("PRAXIC_CONFIG", "PRAXIC_MACHINE_CONFIG", "PRAXIC_CACHE_DIR", "XDG_CONFIG_HOME"):
        if env.get(key):
            env[key] = str(directory / Path(env[key]).expanduser())
    documents = {}
    if env.get("PRAXIC_NO_CONFIG") != "1":
        for scope, key in (("project", "PRAXIC_CONFIG"), ("machine", "PRAXIC_MACHINE_CONFIG")):
            if scope == "project" and not env.get(key):
                source = directory / "praxic.json"
            else:
                source = config_path(scope, env=env)
            try:
                documents[scope], _ = read_config(source, scope=scope)
            except FileNotFoundError:
                if env.get(key):
                    raise
    return resolve_config(**documents, env=env)


def _read(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"expected a regular queue file at {path}")
        return stream.read()


class QueueDraft:
    """A mutable version 1 document. Only save publishes changes."""

    def __init__(self, path: str | Path, *, project_directory: bool = False):
        self._path = Path(path).absolute()
        self.data: dict[str, Any] = {"version": 1, "jobs": []}
        self._project_directory = project_directory
        self._revision: bytes | None = None

    @property
    def path(self) -> Path:
        return self._path

    @classmethod
    def open(cls, path: str | Path, *, project_directory: bool = False) -> QueueDraft:
        """Read a queue for editing, even if a job still needs repair."""
        draft = cls(path, project_directory=project_directory)
        draft._revision = _read(draft.path)
        data = load_json(draft._revision)
        _fields(data, ("version", "limits", "jobs"), "plan")
        if _integer(data.get("version"), "version") != 1:
            raise ValueError("expected queue version 1")
        if not isinstance(data.get("jobs"), list) or not all(isinstance(j, dict) for j in data["jobs"]):
            raise ValueError("expected a list of queue jobs")
        draft.data = data
        return draft

    @property
    def dirty(self) -> bool:
        """Include direct edits to nested JSON values."""
        return self._revision is None or json.dumps(self.data, sort_keys=True) != json.dumps(
            load_json(self._revision), sort_keys=True
        )

    def set_job(self, job: dict) -> None:
        """Replace a whole job in place, or append a new ID."""
        if not isinstance(job, dict) or not isinstance(job.get("id"), str) or not job["id"]:
            raise ValueError("expected a job with an id")
        jobs = self.data["jobs"]
        for index, old in enumerate(jobs):
            if old.get("id") == job["id"]:
                jobs[index] = deepcopy(job)
                return
        jobs.append(deepcopy(job))

    def remove_job(self, job_id: str) -> None:
        jobs = self.data["jobs"]
        remaining = [job for job in jobs if job.get("id") != job_id]
        if len(remaining) == len(jobs):
            raise ValueError(f"unknown job {job_id!r}")
        for job in remaining:
            if job_id in job.get("depends_on", []):
                raise ValueError(f"{job.get('id')} depends on {job_id}")
        self.data["jobs"] = remaining

    def set_limits(self, *, cores: int | None = None, memory_mb: int | None = None,
                   gpu_ids: Sequence[str | int] | None = None) -> None:
        limits = {}
        if cores is not None:
            limits["cores"] = cores
        if memory_mb is not None:
            limits["memory_mb"] = memory_mb
        if gpu_ids is not None:
            if isinstance(gpu_ids, (str, bytes)):
                raise ValueError("expected a sequence of GPU IDs")
            limits["gpu_ids"] = list(gpu_ids)
        if limits:
            self.data["limits"] = limits
        else:
            self.data.pop("limits", None)

    def validate(self) -> dict[str, Any]:
        """Plan an independent JSON snapshot without creating a file."""
        return self._plan(json.dumps(self.data, allow_nan=False))

    def _plan(self, raw):
        settings = _project_settings(self.path.parent) if self._project_directory else load_config()
        return _plan_queue(self.path, load_json(raw), settings)

    def save(self) -> Path:
        """Validate and atomically publish, serializing cooperating writers."""
        raw = (json.dumps(self.data, indent=2, allow_nan=False) + "\n").encode()
        self._plan(raw)
        parent = self.path.parent
        parent.mkdir(parents=True, exist_ok=True)
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            with NamedTemporaryFile(dir=parent, prefix=".queue-", delete=False) as stream:
                tmp = Path(stream.name)
                try:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                    if self._revision is None:
                        os.link(tmp, self.path)
                    else:
                        tmp.chmod(self.path.lstat().st_mode & 0o777)
                        if _read(self.path) != self._revision:
                            raise ValueError("queue changed on disk, reopen it before saving")
                        os.replace(tmp, self.path)
                    self._revision = raw
                finally:
                    tmp.unlink(missing_ok=True)
            os.fsync(directory)
        finally:
            os.close(directory)
        return self.path
