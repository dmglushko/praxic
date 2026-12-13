"""Offline, opt-in exchange of trusted Cache results."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ._format import _OBJECT_NAME_RE
from .cache import Cache, _inspect_cache_root
from .hashing import blake3_file, blake3_json

_FORMAT = "praxic-cache-exchange"
_HEX = re.compile("[0-9a-f]{64}")
_FIELDS = {"stage", "code_hash", "inputs", "settings", "outputs", "info"}
_Record = dict[str, Any]
_Source = Cache | str | Path | None


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _regular(path: Path, *, cache_object: bool = False) -> int:
    st = path.lstat()
    # Saved runs can share a read-only inode with their local cache. Never
    # accept links in a transport directory or in mutable request metadata.
    bundled = cache_object and st.st_nlink > 1 and not st.st_mode & 0o222
    _check(stat.S_ISREG(st.st_mode) and (st.st_nlink == 1 or bundled),
           f"Expected a regular file without unsafe links: {path}")
    return st.st_size


def _read(path: Path) -> _Record:
    def unique(pairs: list[tuple[str, Any]]) -> _Record:
        result = dict(pairs)
        _check(len(result) == len(pairs), "Duplicate JSON field")
        return result

    _regular(path)
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    _check(isinstance(data, dict), f"Expected JSON object: {path}")
    return data


def _digest(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


def _objects(records: dict[str, _Record]) -> dict[str, int]:
    """Derive the exact file set exclusively from validated digest/extension pairs."""
    objects: dict[str, int] = {}
    _check(isinstance(records, dict) and bool(records), "Expected at least one request")
    for key, row in records.items():
        _check(_digest(key) and isinstance(row, dict) and row.keys() == _FIELDS | {"nondeterministic_outputs"},
               "Invalid request key or fields")
        _check(isinstance(row["stage"], str) and bool(row["stage"]) and _digest(row["code_hash"]),
               "Invalid stage or code hash")
        _check(all(isinstance(row[k], dict) for k in ("inputs", "settings", "outputs", "info")),
               "Invalid request metadata")
        for value in row["inputs"].values():
            _check(all(_digest(v) for v in (value if isinstance(value, list) else [value])), "Invalid input digest")
        outputs = row["outputs"]
        _check(bool(outputs), "Missing outputs")
        differing = row["nondeterministic_outputs"]
        _check(differing is None or (isinstance(differing, list) and
               all(isinstance(n, str) and n in outputs for n in differing)), "Invalid determinism metadata")
        for meta in outputs.values():
            _check(isinstance(meta, dict) and meta.keys() == {"content_id", "ext", "size_bytes"},
                   "Invalid output fields")
            digest, ext, size = meta["content_id"], meta["ext"], meta["size_bytes"]
            _check(_digest(digest) and isinstance(ext, str) and ".." not in ext
                   and bool(_OBJECT_NAME_RE.fullmatch(digest + ext)), "Invalid object name")
            _check(type(size) is int and size >= 0 and objects.setdefault(digest + ext, size) == size,
                   "Invalid or conflicting object size")
    return objects


def _portable(path: Path) -> _Record:
    record = _read(path)
    _check(type(record.get("v")) is int and record["v"] == 2 and record.get("request_key") == path.stem
           and _FIELDS <= record.keys() and isinstance(record.get("execution"), dict),
           f"Invalid cache record: {path.name}")
    row = {k: record[k] for k in _FIELDS}
    row["nondeterministic_outputs"] = record["execution"].get("nondeterministic_outputs")
    return row


def _verify_file(path: Path, size: int, *, cache_object: bool = False) -> None:
    _check(_regular(path, cache_object=cache_object) == size, f"Size mismatch: {path.name}")
    _check(blake3_file(path) == path.name[:64], f"BLAKE3 mismatch: {path.name}")


def _summary(records: dict[str, _Record], objects: dict[str, int]) -> _Record:
    return {"request_keys": sorted(records), "objects": len(objects), "size_bytes": sum(objects.values())}


def export_exchange(cache: _Source, directory: str | Path, keys: Iterable[str] = (), *,
                    all_requests: bool = False) -> _Record:
    """Copy selected requests and their output objects into a new directory."""
    source = cache if isinstance(cache, Cache) else Cache.open_existing(cache)
    _inspect_cache_root(source.root, require_existing=True)
    prefixes = {keys} if isinstance(keys, str) else set(keys)
    _check(bool(prefixes) != all_requests, "Select request keys or --all exclusively")
    root = Path(directory)
    with source.lease() as lease:
        with source._locked():
            available = {p.stem for p in source.requests_dir.iterdir()
                         if p.suffix == ".json" and _digest(p.stem)}
            selected = available if all_requests else set()
            for prefix in prefixes:
                _check(bool(re.fullmatch("[0-9a-f]{1,64}", prefix)), "Invalid request prefix")
                matches = [k for k in available if k.startswith(prefix)]
                _check(len(matches) == 1, f"Unknown or ambiguous request prefix: {prefix}")
                selected.add(matches[0])
            records = {k: _portable(source._request_path(k)) for k in selected}
            objects = _objects(records)
            lease.pin(objects, _locked=True)
        manifest = {"format": _FORMAT, "version": 1, "requests": records, "requests_blake3": blake3_json(records)}
        root.mkdir(mode=0o700)
        try:
            target = root / "objects"
            target.mkdir()
            for name, size in objects.items():
                src = source.objects_dir / name
                _check(_regular(src, cache_object=True) == size, f"Size mismatch: {name}")
                shutil.copyfile(src, target / name)
                _verify_file(target / name, size)
            (root / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        except BaseException:
            shutil.rmtree(root, ignore_errors=True)
            raise
    return _summary(records, objects)


def _contents(path: Path) -> set[str]:
    _check(stat.S_ISDIR(path.lstat().st_mode), f"Expected a real directory: {path}")
    return {entry.name for entry in path.iterdir()}


def _verified(root: Path) -> tuple[dict[str, _Record], dict[str, int]]:
    _check(_contents(root) == {"manifest.json", "objects"}, "Unexpected exchange contents")
    manifest = _read(root / "manifest.json")
    _check(manifest.keys() == {"format", "version", "requests", "requests_blake3"}
           and manifest["format"] == _FORMAT and type(manifest["version"]) is int and manifest["version"] == 1,
           "Unsupported exchange manifest")
    records = manifest["requests"]
    objects = _objects(records)
    _check(blake3_json(records) == manifest["requests_blake3"], "Request checksum mismatch")
    _check(_contents(root / "objects") == objects.keys(), "Missing or unexpected objects")
    for name, size in objects.items():
        _verify_file(root / "objects" / name, size)
    return records, objects


def verify_exchange(directory: str | Path) -> _Record:
    """Inspect an exchange offline, checking every object without opening any cache."""
    return _summary(*_verified(Path(directory)))


def import_exchange(cache: _Source, directory: str | Path) -> _Record:
    """Verify first, then add missing objects and requests without replacing local files."""
    root = Path(directory)
    records, objects = _verified(root)
    destination = cache.root if isinstance(cache, Cache) else Cache._resolve_root(cache)
    _check(not destination.is_relative_to(root.resolve()), "Destination must be outside the exchange")
    dest = cache if isinstance(cache, Cache) else Cache(cache)
    _inspect_cache_root(dest.root, require_existing=True)
    with dest._locked():
        _check(not dest.pool_mode and not dest.live_pools_unlocked(), "Cannot import during a worker pool run")
        pending = {}
        for key, row in records.items():
            path = dest._request_path(key)
            if os.path.lexists(path):
                _check(blake3_json(_portable(path)) == blake3_json(row), f"Conflicting request: {key}")
            else:
                pending[key] = row
        missing = []
        for name, size in objects.items():
            path = dest.objects_dir / name
            if os.path.lexists(path):
                _verify_file(path, size, cache_object=True)
            else:
                missing.append(name)

        # Stage and rehash all copies before publishing. Exclusive links never replace a
        # concurrent writer, and no cache file shares an inode with the exchange.
        staging = dest.make_temp_dir()
        try:
            for name in missing:
                src = root / "objects" / name
                _regular(src)
                shutil.copyfile(src, staging / name)
                _verify_file(staging / name, objects[name])
                (staging / name).chmod(0o444)
            requests = staging / "requests"
            requests.mkdir()
            for key, row in pending.items():
                fields = row.copy()
                differing = fields.pop("nondeterministic_outputs")
                execution: _Record = {"imported": True}
                if differing is not None:
                    execution["nondeterministic_outputs"] = differing
                record = {"v": 2, "request_key": key, **fields, "execution": execution}
                (requests / f"{key}.json").write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
            for name in missing:
                os.link(staging / name, dest.objects_dir / name)
            for key in pending:
                os.link(requests / f"{key}.json", dest._request_path(key))
        finally:
            shutil.rmtree(staging)
    return {**_summary(records, objects), "imported": len(pending), "reused": len(records) - len(pending)}
