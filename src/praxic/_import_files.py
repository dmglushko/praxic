"""Shared, non-executing source capture and adapter materialization."""

import hashlib
import json
import os
import stat
from pathlib import Path

from ._files import read_file
from ._import_mapping import runtime_plan
from ._import_suggest import relative
from .modules import MAX_PACK_BYTES, _path_problem, load_module


class _Files:
    """Read each dependency once per request, below the pinned project directory."""

    def __init__(self, fd):
        self.fd = fd
        self.blobs = {}
        self.examples = {}
        self.remaining = MAX_PACK_BYTES

    def exists(self, path):
        try:
            path = relative(path)
        except ValueError:
            return False
        try:
            with read_file(self.fd, path):
                return True
        except (FileNotFoundError, NotADirectoryError):
            return False

    def example(self, path):
        with read_file(self.fd, path) as stream:
            self.examples[path] = hashlib.file_digest(stream, "sha256").hexdigest()

    def add(self, path, *, executable=False):
        path = relative(path)
        if problem := _path_problem(path):
            raise ValueError(f"Code and template path {path!r} {problem}")
        dest = "snapshot/" + path
        if dest not in self.blobs:
            with read_file(self.fd, path) as stream:
                mode = os.fstat(stream.fileno()).st_mode
                data = stream.read(self.remaining + 1)
            self.remaining -= len(data)
            if self.remaining < 0:
                raise ValueError("Source snapshot exceeds the module pack size limit")
            self.blobs[dest] = data, bool(mode & stat.S_IXUSR)
        data, can_execute = self.blobs[dest]
        if executable and not can_execute:
            raise ValueError(f"{path} must be executable. For Python scripts use python script.py.")
        return data


def _json(data):
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()


def build_files(files, manifest, plan):
    blobs = files.blobs
    entry = Path(__file__).with_name("_import_runtime.py").read_bytes()
    blobs["adapter.py"] = entry, False
    blobs["_import_config.py"] = Path(__file__).with_name("_import_config.py").read_bytes(), False
    runtime = runtime_plan(plan)
    if manifest.get("qualified_flags"):
        runtime["qualified"] = True
    blobs["mapping.json"] = _json(runtime), False
    manifest["code"] = [name for name in blobs if name != "adapter.py"]
    blobs["module.json"] = _json(manifest), False
    if sum(len(data) for data, _ in blobs.values()) > MAX_PACK_BYTES:
        raise ValueError("Imported files exceed the module pack size limit")
    return blobs


def _write(blobs, staging):
    for name, (data, executable) in blobs.items():
        path = staging / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        if name.startswith("snapshot/"):
            path.chmod(0o555 if executable else 0o444)
    return load_module(staging)
