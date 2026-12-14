"""Non-executing Studio imports. Publish exactly the reviewed v1 module once."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from ._files import directory, read_file
from ._import_mapping import compile_mapping, invocation, runtime_plan
from ._import_suggest import WARNINGS, relative, suggest
from .modules import MAX_PACK_BYTES, _path_problem, _publish, load_module

_KEY = secrets.token_bytes(32)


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


def _review(files, root, draft):
    # Work on a detached copy. Bind the token to the original draft too, even
    # for edits that leave the generated adapter unchanged.
    plan = json.loads(_json(draft))
    path = relative(plan["path"])
    destination = root / path
    if any(p.is_symlink() for p in (destination, *destination.parents)):
        raise ValueError("The destination cannot pass through a symbolic link")
    if os.path.lexists(destination):
        raise ValueError(f"{path} already exists. Choose a new folder.")
    manifest, examples = compile_mapping(files, plan)
    blobs = files.blobs
    entry = Path(__file__).with_name("_import_runtime.py").read_bytes()
    blobs["adapter.py"] = entry, False
    blobs["_import_config.py"] = Path(__file__).with_name("_import_config.py").read_bytes(), False
    blobs["mapping.json"] = _json(runtime_plan(plan)), False
    manifest["code"] = [name for name in blobs if name != "adapter.py"]
    blobs["module.json"] = _json(manifest), False
    if sum(len(data) for data, _ in blobs.values()) > MAX_PACK_BYTES:
        raise ValueError("Imported files exceed the module pack size limit")
    records = [dict(path=name, sha256=hashlib.sha256(data).hexdigest(), size=len(data), executable=exe)
               for name, (data, exe) in blobs.items()]
    digest = _json([str(root), draft, records, files.examples])
    token = hmac.new(_KEY, digest, "sha256").hexdigest()
    warnings = WARNINGS[1:]
    if plan["config"]:
        warnings.append("The template is rewritten in scratch. Formatting and comments can change.")
    if len(plan["commands"]) > 1:
        warnings.append("Commands share one working directory and one cache entry. Only final stdout is captured.")
    return dict(token=token, path=path, name=manifest["name"], inputs=examples, manifest=manifest,
                entry=entry.decode(), files=records, warnings=warnings, invocation=invocation(plan))


@contextmanager
def _parent(root_fd, path):
    # Keep directory descriptors pinned through publication, including newly
    # created parents. renameat2 refuses even an empty competing destination.
    fd = os.dup(root_fd)
    try:
        for part in Path(path).parts[:-1]:
            try:
                os.mkdir(part, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield Path(f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)


def _write(blobs, staging):
    for name, (data, executable) in blobs.items():
        path = staging / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        if name.startswith("snapshot/"):
            path.chmod(0o555 if executable else 0o444)
    load_module(staging)


def _create(project, files, review, token):
    if not isinstance(token, str) or not hmac.compare_digest(token.encode(), review["token"].encode()):
        raise ValueError("Source or mapping changed, or preview expired. Review the module again.")
    lock = getattr(project, "lock", None)
    if lock is not None and not lock.acquire(blocking=False):
        raise ValueError("Another project action is in progress")
    try:
        with _parent(files.fd, review["path"]) as parent:
            with tempfile.TemporaryDirectory(prefix=".import-", dir=parent) as temp:
                staging = Path(temp) / "module"
                staging.mkdir()
                _write(files.blobs, staging)
                _publish(staging, parent / Path(review["path"]).name)
    finally:
        if lock is not None:
            lock.release()
    return {key: review[key] for key in ("path", "name", "inputs")}


def request(project, action, body):
    """Suggest, review, or create. Execution belongs to the workflow runtime."""
    if action not in ("imports-suggest", "imports-preview", "imports-create"):
        raise ValueError("Unknown import action")
    if not isinstance(body, dict):
        raise ValueError("Expected an object")
    try:
        root = Path(project.root).resolve(strict=True)
        with directory(root) as fd:
            files = _Files(fd)
            if action == "imports-suggest":
                result = suggest(files, body)
                _json(result)
                return result
            review = _review(files, root, body["draft"])
            if action == "imports-create":
                return _create(project, files, review, body.get("token"))
            with tempfile.TemporaryDirectory() as temp:
                _write(files.blobs, Path(temp))
            return review
    except (OSError, KeyError, TypeError, AttributeError, IndexError, SyntaxError,
            RecursionError, OverflowError) as exc:
        raise ValueError(f"Cannot import method: {exc}") from exc
