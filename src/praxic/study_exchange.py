"""Deterministic, data-only study handoffs for offline review."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from ._files import descend as _descend, directory as _directory, read_file as _read
from ._format import _OBJECT_NAME_RE, _validate_hex64
from .study import (
    _LINKS,
    _fields,
    _identifier,
    _json,
    _saved_run,
    _validate,
)

__all__ = ["inspect_study_pack", "pack_study", "restore_study", "study_inventory"]

_MAGIC = {1: b"praxic-study-v1\n", 2: b"praxic-study-v2\n"}
_METADATA = 4 << 20
_EVIDENCE = 64 << 20
_MAX_FILES = 1024
_BOOK = "study.json"


def _encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _unique(values):
    items = list(values)
    if (isinstance(values, str) or not all(isinstance(item, str) for item in items)
            or len(set(items)) != len(items)):
        raise ValueError("Invalid or duplicate selection")
    return sorted(items)


def _subset(book, ids):
    entries = {entry["id"]: entry for entry in book["entries"]}
    pending = list(ids)
    selected = set()
    while pending:
        key = _identifier(pending.pop())
        if key in selected:
            continue
        if key not in entries:
            raise ValueError(f"Unknown entry ID {key}")
        selected.add(key)
        for link in _LINKS:
            pending.extend(entries[key][link])
    subset = {**book, "entries": [e for k, e in entries.items() if k in selected]}
    # Follow outgoing links first. A small root set can still reach every entry.
    if len(selected) < len(entries):
        subset.update(format_version=2, scope="excerpt")
    return subset


def _home_path(text):
    # A web link to a researcher's profile can contain /users/ in its route.
    local = re.sub(r"(?i)\bhttps?://[a-z0-9][a-z0-9.:-]*/[\w.%+~/-]*", "", text)
    return bool(re.search(r"(?i)(?:[/\\](?:home|users|root)[/\\]|~[/\\])", local))


def _paths(book, *, for_sharing=True):
    if for_sharing:
        if _home_path(book["title"]):
            raise ValueError("Home path in study title")
        for entry in book["entries"]:
            if _home_path(entry["text"]):
                raise ValueError(f"Home path in study text for {entry['id']}. Exclude this note before sharing.")
    paths = {}
    for entry in book["entries"]:
        for item in entry["files"]:
            paths.setdefault(item["path"], set()).add(item["kind"])
    if len(paths) > _MAX_FILES:
        raise ValueError("Too many evidence files")
    seen = {}
    for path in [_BOOK, *paths]:
        parts = path.split("/")
        if (len(parts) > 32 or len(path.encode()) > 4096 or not path.isprintable()
                or any(len(p.encode()) > 255 or p.startswith((".", "~")) or p.endswith((" ", "."))
                       for p in parts)):
            raise ValueError(f"Unsafe evidence path {path!r}")
        for i in range(1, len(parts) + 1):
            prefix = "/".join(parts[:i])
            folded = unicodedata.normalize("NFC", prefix.casefold())
            identity = (prefix, i == len(parts))
            if seen.setdefault(folded, identity) != identity:
                raise ValueError("Conflicting evidence paths")
    return paths


def _valid_run(raw):
    try:
        return _saved_run(_json(raw))
    except ValueError:
        return False


def _inventory(book, ids, source, files, order):
    """Derive status from snapshots, keeping original and observed hashes separate."""
    records = {f["path"]: f for f in files}
    entries = {e["id"]: e for e in book["entries"]}
    statuses = {}
    for key in order:
        entry = entries[key]
        changes = []
        for item in entry["files"]:
            record = records[item["path"]]
            if record["sha256"] is None:
                reason = "missing"
            elif item["kind"] == "run" and not record["valid_run"]:
                reason = "invalid run"
            elif item["sha256"] != record["sha256"]:
                reason = "changed"
            else:
                continue
            changes.append({"path": item["path"], "reason": reason})
        stale = [k for k in entry["depends_on"] if statuses[k]["status"] == "stale"]
        statuses[key] = {"status": "stale" if changes or stale else "current",
                         "changes": changes, "stale_dependencies": stale}
    return {"praxic_study": book["format_version"], "source_sha256": source, "selected": ids,
            "notebook": book, "files": files, "source_status": statuses}


def _regular(stream):
    if os.fstat(stream.fileno()).st_nlink != 1:
        raise ValueError("Expected a regular file without hard links")


def _bounded(root, name, limit):
    with _read(root, name) as stream:
        _regular(stream)
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Study size limit exceeded")
        return raw


def _read_evidence(root, name, limit):
    """Hash a pinned file once. Keep bytes only for inclusion or report inspection."""
    with _read(root, name) as stream:
        info = os.fstat(stream.fileno())
        content_id = None
        if info.st_nlink != 1:
            # A saved run normally shares read-only objects with its cache.
            # The name alone is insufficient to identify such a file.
            path = Path(name)
            if (info.st_nlink < 2 or info.st_mode & 0o222 or path.parent.name != "objects"
                    or ".." in path.name or not _OBJECT_NAME_RE.fullmatch(path.name)):
                raise ValueError("Only read-only bundled objects may have hard links")
            try:
                from blake3 import blake3
            except ModuleNotFoundError as exc:
                if exc.name != "blake3":
                    raise
                raise RuntimeError("Checking linked run objects requires praxic-review[verify]") from exc
            content_id = blake3()
        if limit is not None and info.st_size > limit:
            raise ValueError("Study size limit exceeded")
        digest = hashlib.sha256()
        chunks = []
        size = 0
        while chunk := stream.read(1 << 20):
            size += len(chunk)
            if limit is not None:
                if size > limit:
                    raise ValueError("Study size limit exceeded")
                chunks.append(chunk)
            digest.update(chunk)
            if content_id is not None:
                content_id.update(chunk)
        if size != info.st_size or size != os.fstat(stream.fileno()).st_size:
            raise ValueError(f"Evidence size changed during packing: {name}")
        if content_id is not None and content_id.hexdigest() != path.name[:64]:
            raise ValueError(f"BLAKE3 mismatch for linked run object: {name}")
        return size, digest.hexdigest(), b"".join(chunks) if limit is not None else None


def _prepare(notebook, entry_ids, include, *, for_sharing=True):
    path = Path(notebook)
    included = _unique(include)
    payload = {}
    with _directory(path.parent) as root:
        raw = _bounded(root, path.name, _METADATA)
        book = _json(raw)
        _validate(book, path.name)
        ids = sorted(e["id"] for e in book["entries"]) if entry_ids is None else _unique(entry_ids)
        if not ids and book["entries"]:
            raise ValueError("Empty entry selection")
        book = _subset(book, ids)
        order = _validate(book, _BOOK)
        paths = _paths(book, for_sharing=for_sharing)
        if set(included) - paths.keys():
            raise ValueError("Only referenced files in this selection can be included")
        files = []
        remaining = _EVIDENCE
        for name, kinds in sorted(paths.items()):
            record = {"path": name, "included": name in included, "size": None, "sha256": None, "valid_run": None}
            try:
                limit = remaining if record["included"] or "run" in kinds else None
                size, digest, content = _read_evidence(root, name, limit)
            except FileNotFoundError:
                if record["included"]:
                    raise ValueError(f"Missing selected file {name}") from None
            else:
                if content is not None:
                    remaining -= size
                record.update(size=size, sha256=digest)
                if "run" in kinds:
                    record["valid_run"] = _valid_run(content)
                if record["included"]:
                    payload[name] = content
            files.append(record)
    index = _inventory(book, ids, _digest(raw), files, order)
    if len(_encode(index)) > _METADATA:
        raise ValueError("Study inventory too large")
    return index, payload


def study_inventory(notebook: str | Path, *, entry_ids: Iterable[str] | None = None,
                    include: Iterable[str] = ()) -> dict:
    """Preview selection, source status and disclosure without writing an archive."""
    return _prepare(notebook, entry_ids, include)[0]


def _create(root, name):
    return os.fdopen(os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=root), "wb")


def pack_study(notebook: str | Path, archive: str | Path, *, entry_ids: Iterable[str] | None = None,
               include: Iterable[str] = (), expected: dict | None = None) -> dict:
    """Write the selected notebook and only named evidence bytes to a new archive."""
    index, payload = _prepare(notebook, entry_ids, include)
    raw = _encode(index)
    if expected is not None and raw != _encode(expected):
        raise ValueError("The study inventory changed. Review the selected files again.")
    path = Path(archive)
    with _directory(path.parent, writing=True) as root:
        target = _create(root, path.name)
        try:
            with target:
                target.write(_MAGIC[index["praxic_study"]] + hashlib.sha256(raw).digest() + raw)
                target.writelines(payload.values())
        except BaseException:
            os.unlink(path.name, dir_fd=root)
            raise
    return index


def _verify(index, raw, stream, magic):
    _fields(index, "praxic_study", "source_sha256", "selected", "notebook", "files", "source_status")
    book, ids, files = index["notebook"], index["selected"], index["files"]
    order = _validate(book, _BOOK)
    if magic != _MAGIC[book["format_version"]]:
        raise ValueError("Study archive and notebook versions differ")
    paths = _paths(book)
    if (not _validate_hex64(index["source_sha256"]) or not isinstance(ids, list)
            or ids != _unique(ids) or _subset(book, ids) != book
            or not isinstance(files, list) or len(files) != len(paths)):
        raise ValueError("Invalid study selection or inventory")
    remaining = _EVIDENCE
    payload = {}
    for record, (name, kinds) in zip(files, sorted(paths.items())):
        _fields(record, "path", "size", "included", "sha256", "valid_run")
        size, digest, valid = record["size"], record["sha256"], record["valid_run"]
        if record["path"] != name or type(record["included"]) is not bool:
            raise ValueError("Invalid or duplicate file record")
        if size is None and digest is None and valid is None and not record["included"]:
            continue
        buffered = record["included"] or "run" in kinds
        limit = remaining if buffered else (1 << 63) - 1
        if (type(size) is not int or not 0 <= size <= limit or not _validate_hex64(digest)
                or (type(valid) is not bool if "run" in kinds else valid is not None)):
            raise ValueError("Invalid evidence metadata or size")
        if buffered:
            remaining -= size
        if record["included"]:
            content = stream.read(size)
            if (len(content) != size or _digest(content) != digest
                    or ("run" in kinds and _valid_run(content) != valid)):
                raise ValueError(f"Evidence mismatch for {name}")
            payload[name] = content
    expected = _inventory(book, ids, index["source_sha256"], files, order)
    if _encode(expected) != raw or stream.read(1):
        raise ValueError("Invalid study inventory, status or trailing data")
    return expected, payload


def _unpack(archive):
    path = Path(archive)
    with _directory(path.parent) as root, _read(root, path.name) as stream:
        _regular(stream)
        magic = stream.read(len(_MAGIC[1]))
        if magic not in _MAGIC.values():
            raise ValueError("Expected a Praxic study v1 or v2 archive")
        checksum = stream.read(32)
        raw = stream.readline(_METADATA + 1)
        if len(raw) > _METADATA or hashlib.sha256(raw).digest() != checksum:
            raise ValueError("Invalid study inventory size or checksum")
        return _verify(_json(raw), raw, stream, magic)


def inspect_study_pack(archive: str | Path) -> dict:
    """Verify all included bytes and return the source inventory."""
    return _unpack(archive)[0]


def _restore_file(root, name, content):
    part, separator, rest = name.partition("/")
    if not separator:
        with _create(root, part) as target:
            target.write(content)
        return
    try:
        os.mkdir(part, 0o700, dir_fd=root)
    except FileExistsError:
        pass
    with _descend(os.dup(root), [part]) as child:
        _restore_file(child, rest, content)


def restore_study(archive: str | Path, directory: str | Path) -> dict:
    """Verify before creating a private directory. Publish study.json last."""
    index, payload = _unpack(archive)
    path = Path(directory)
    with _directory(path.parent, writing=True) as parent:
        os.mkdir(path.name, 0o700, dir_fd=parent)
        with _descend(os.dup(parent), [path.name]) as root:
            for name, content in payload.items():
                _restore_file(root, name, content)
            _restore_file(root, _BOOK, _encode(index["notebook"]))
    return index
