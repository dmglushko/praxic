"""Portable, append-only study notes with SHA-256 evidence snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any, BinaryIO

from ._evidence import load_json
from ._format import REPORT_FORMAT_VERSION, _validate_hex64

__all__ = ["create_study", "add_study_entry", "inspect_study", "study_status"]

KINDS = ("question", "hypothesis", "claim", "observation")
FILE_KINDS = ("run", "code", "dataset", "protocol", "figure", "other")
_LINKS = ("supports", "contradicts", "depends_on")
_Record = dict[str, Any]


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"Expected nonempty {field}")
    value.encode("utf-8")
    return value


def _identifier(value: Any) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", _text(value, "entry ID")):
        raise ValueError("Invalid entry ID")
    return value


def _file_path(value: Any, notebook: str) -> str:
    path = _text(value, "file path")
    if (path == notebook or any(part in ("", ".", "..") for part in path.split("/"))
            or re.search(r"[\\:\x00-\x1f]", path)):
        raise ValueError(f"Expected a relative evidence path distinct from the study: {path!r}")
    return path


def _fields(obj: Any, *names: str) -> None:
    if not isinstance(obj, dict) or obj.keys() != set(names):
        raise ValueError(f"Expected fields {', '.join(names)}")


def _validate(data: Any, notebook: str) -> list[str]:
    _fields(data, "format_version", "title", "entries")
    if type(data["format_version"]) is not int or data["format_version"] != 1:
        raise ValueError("Unsupported study format_version")
    _text(data["title"], "title")
    if not isinstance(data["entries"], list):
        raise ValueError("Expected a list of entries")
    graph = {}
    targets = set()
    for entry in data["entries"]:
        _fields(entry, "id", "kind", "text", "files", *_LINKS)
        key = _identifier(entry["id"])
        if key in graph:
            raise ValueError(f"Duplicate entry ID {key}")
        if entry["kind"] not in KINDS:
            raise ValueError(f"Unknown entry kind for {key}")
        _text(entry["text"], "entry text")
        for relation in _LINKS:
            links = entry[relation]
            if not isinstance(links, list):
                raise ValueError(f"Expected list for {relation}")
            ids = {_identifier(link) for link in links}
            if key in ids or len(ids) != len(links):
                raise ValueError(f"Self or duplicate {relation} link for {key}")
            targets.update(ids)
        graph[key] = entry["depends_on"]
        if not isinstance(entry["files"], list):
            raise ValueError(f"Expected list of files for {key}")
        paths = set()
        for item in entry["files"]:
            _fields(item, "kind", "path", "sha256")
            path = _file_path(item["path"], notebook)
            if path in paths or item["kind"] not in FILE_KINDS or not _validate_hex64(item["sha256"]):
                raise ValueError(f"Invalid or duplicate snapshot for {path}")
            paths.add(path)
    if unknown := targets - graph.keys():
        raise ValueError(f"Unknown entry ID {min(unknown)}")
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise ValueError("Dependency cycle: " + " -> ".join(exc.args[1])) from exc


@contextmanager
def _descend(fd: int, parts: Iterable[str]) -> Iterator[int]:
    """Take ownership of fd and pin each directory before descending."""
    try:
        for part in parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _directory(path: Path, *, writing: bool = False) -> Iterator[int]:
    if os.name != "posix":
        raise RuntimeError("Study notebooks require POSIX directory descriptors")
    first = os.open(path.anchor or ".", os.O_RDONLY | os.O_DIRECTORY)
    with _descend(first, path.parts[1:] if path.anchor else path.parts) as fd:
        if writing:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd


@contextmanager
def _read(root: int, path: str) -> Iterator[BinaryIO]:
    parts = path.split("/")
    with _descend(os.dup(root), parts[:-1]) as parent:
        mode = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError(f"Expected regular file {path!r}")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], flags, dir_fd=parent), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError(f"Expected regular file {path!r}")
            yield stream


def _write(root: int, name: str, data: _Record, overwrite: bool) -> None:
    _validate(data, name)
    if overwrite:
        try:
            mode = os.stat(name, dir_fd=root, follow_symlinks=False).st_mode
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISREG(mode):
                raise ValueError("Cannot replace a symlink or special file")
    tmp = ".study-" + secrets.token_hex(16)
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, allow_nan=False, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(tmp, name, src_dir_fd=root, dst_dir_fd=root)
        else:
            os.link(tmp, name, src_dir_fd=root, dst_dir_fd=root)
    finally:
        try:
            os.unlink(tmp, dir_fd=root)
        except FileNotFoundError:
            pass


def _json(raw: bytes) -> Any:
    try:
        return load_json(raw.decode("utf-8"))
    except RecursionError as exc:
        raise ValueError("JSON nested too deeply") from exc


def _load(root: int, name: str, expected: str | None = None) -> tuple[_Record, list[str]]:
    with _read(root, name) as stream:
        raw = stream.read()
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("The study changed on disk. Reload the notebook before checking its evidence.")
    data = _json(raw)
    return data, _validate(data, name)


def _saved_run(report: Any) -> bool:
    if not isinstance(report, dict) or report.get("saved_run") is not True:
        return False
    version = report.get("format_version")
    if type(version) is not int or version != REPORT_FORMAT_VERSION:
        return False
    branches, count = report.get("branches"), report.get("branch_count")
    if not isinstance(branches, list) or not branches or type(count) is not int or count != len(branches):
        return False
    indices = set()
    for branch in branches:
        if not isinstance(branch, dict) or type(branch.get("index")) is not int:
            return False
        if branch["index"] < 0 or branch["index"] in indices:
            return False
        indices.add(branch["index"])
    # Selected branches retain their source indices. A citation records the
    # bytes of this partial run, without granting it complete evidence status.
    selection = report.get("selection")
    if isinstance(selection, dict) and selection:
        return True
    return indices == set(range(count))


def _snapshot(root: int, path: str, kind: str) -> tuple[str, str | None]:
    with _read(root, path) as stream:
        if kind != "run":
            return hashlib.file_digest(stream, "sha256").hexdigest(), None
        raw = stream.read()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        if _saved_run(_json(raw)):
            return digest, None
    except ValueError:
        pass
    return digest, f"Invalid saved run report {path!r}"


def create_study(path: str | Path, title: str, *, overwrite: bool = False) -> _Record:
    """Create an empty notebook in an existing project directory."""
    if type(overwrite) is not bool:
        raise ValueError("overwrite must be boolean")
    notebook = Path(path)
    data = {"format_version": 1, "title": title, "entries": []}
    with _directory(notebook.parent, writing=True) as root:
        _write(root, notebook.name, data, overwrite)
    return data


def _links(values: Iterable[str]) -> list[str]:
    if isinstance(values, str):
        raise ValueError("Supply a list of entry IDs")
    return list(values)


def _open_revision(path: Path):
    with _directory(path.parent) as root, _read(root, path.name) as stream:
        raw = stream.read()
    data = _json(raw)
    _validate(data, path.name)
    return {**data, "entries": _select(data, None, None)}, hashlib.sha256(raw).hexdigest()


def _study_file(path: Path, relative: str, kind: str) -> str:
    name = _file_path(relative, path.name)
    if kind not in FILE_KINDS:
        raise ValueError(f"Unknown file kind {kind!r}")
    with _directory(path.parent) as root:
        digest, error = _snapshot(root, name, kind)
    if error:
        raise ValueError(error)
    return digest


def add_study_entry(
    path: str | Path, entry_id: str, kind: str, text: str, *,
    files: Iterable[tuple[str, str]] = (), supports: Iterable[str] = (),
    contradicts: Iterable[str] = (), depends_on: Iterable[str] = (),
    expected_notebook: str | None = None, expected_files: dict[str, str] | None = None,
) -> _Record:
    """Append one entry, snapshotting only its new (kind, relative path) pairs."""
    notebook = Path(path)
    entry = {"id": entry_id, "kind": kind, "text": text, "supports": _links(supports),
             "contradicts": _links(contradicts), "depends_on": _links(depends_on), "files": []}
    with _directory(notebook.parent, writing=True) as root:
        with _read(root, notebook.name) as stream:
            raw = stream.read()
        if expected_notebook is not None and hashlib.sha256(raw).hexdigest() != expected_notebook:
            raise ValueError("The study changed on disk. Reload the notebook and review the links again.")
        data = _json(raw)
        _validate(data, notebook.name)
        data["entries"].append(entry)
        for file_kind, filename in files:
            filename = _file_path(filename, notebook.name)
            if file_kind not in FILE_KINDS:
                raise ValueError(f"Unknown file kind {file_kind!r}")
            digest, error = _snapshot(root, filename, file_kind)
            if error:
                raise ValueError(error)
            entry["files"].append({"kind": file_kind, "path": filename, "sha256": digest})
        if expected_files is not None and {f["path"]: f["sha256"] for f in entry["files"]} != expected_files:
            raise ValueError("An attached file changed. Check its contents and attach it again.")
        _write(root, notebook.name, data, True)
    return entry


def _select(data: _Record, entry_id: str | None, kind: str | None) -> list[_Record]:
    if kind is not None and kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}")
    incoming = {item["id"]: {link: [] for link in _LINKS} for item in data["entries"]}
    if entry_id is not None and _identifier(entry_id) not in incoming:
        raise ValueError(f"Unknown entry ID {entry_id}")
    selected = []
    for item in data["entries"]:
        for link in _LINKS:
            for target in item[link]:
                incoming[target][link].append(item["id"])
        if (entry_id is None or entry_id == item["id"]) and (kind is None or kind == item["kind"]):
            selected.append({**item, "incoming": incoming[item["id"]]})
    if entry_id is not None and not selected:
        raise ValueError(f"Entry {entry_id} is not a {kind}")
    return selected


def inspect_study(path: str | Path, *, entry_id: str | None = None, kind: str | None = None) -> _Record:
    """Read recorded entries and both directions of links without opening evidence."""
    notebook = Path(path)
    with _directory(notebook.parent) as root:
        data, _ = _load(root, notebook.name)
    return {**data, "entries": _select(data, entry_id, kind)}


def _check(root: int, path: str, kind: str) -> tuple[str | None, str | None]:
    try:
        return _snapshot(root, path, kind)
    except FileNotFoundError:
        return None, "missing"
    except (OSError, ValueError):
        return None, "unsafe or unreadable"


def study_status(path: str | Path, *, entry_id: str | None = None, kind: str | None = None,
                 expected_notebook: str | None = None) -> _Record:
    """Check selected entries and transitive prerequisites against recorded bytes."""
    notebook = Path(path)
    with _directory(notebook.parent) as root:
        data, order = _load(root, notebook.name, expected_notebook)
        selected = _select(data, entry_id, kind)
        entries = {item["id"]: item for item in data["entries"]}
        needed = {item["id"] for item in selected}
        for key in reversed(order):
            if key in needed:
                needed.update(entries[key]["depends_on"])

        checked = {}
        causes: dict[str, set[int]] = {}
        changes = []
        for key in order:
            if key not in needed:
                continue
            entry = entries[key]
            causes[key] = set()
            for dep in entry["depends_on"]:
                causes[key].update(causes[dep])
            for item in entry["files"]:
                pair = item["path"], item["kind"]
                if pair not in checked:
                    checked[pair] = _check(root, *pair)
                actual, error = checked[pair]
                if error or actual != item["sha256"]:
                    causes[key].add(len(changes))
                    changes.append({"entry_id": key, **item, "actual_sha256": actual,
                                    "reason": error or "changed"})
        for entry in selected:
            indices = causes[entry["id"]]
            entry["status"] = "stale" if indices else "current"
            entry["changes"] = sorted(indices)
            entry["stale_dependencies"] = [dep for dep in entry["depends_on"] if causes[dep]]
    return {**data, "status": "stale" if changes else "current", "entries": selected, "changes": changes}
