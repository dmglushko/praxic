"""Offline catalog of Praxic module packs and portable, exact module locks."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .modules import (
    _NAME_RE,
    _PART_RE,
    _TYPE_RE,
    _VERSION_RE,
    MANIFEST,
    MAX_PACK_BYTES,
    PACK_INDEX,
    Module,
    ModuleError,
    _no_constant,
    _no_duplicate_keys,
    _sha256_file,
    compatible,
    install_module,
    load_module,
    pack_module,
)

__all__ = ["add_module", "list_modules", "lock_modules", "restore_modules", "verify_modules"]

_Path = str | os.PathLike[str]
_Record = dict[str, Any]
_SUFFIX = ".praxic.zip"
_HASH = re.compile("[0-9a-f]{64}")


def _path(value: _Path) -> Path:
    path = Path(value)
    if ".." in path.parts:
        raise ModuleError(f"unsafe path {path!s}")
    for part in (*reversed(path.parents), path):
        if part.is_symlink():
            raise ModuleError(f"symbolic link in path {part}")
    return path


def _regular(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ModuleError(f"{path} must be a regular file without links")
    return info


def _identity(name: Any, version: Any) -> str:
    if not (isinstance(name, str) and _NAME_RE.fullmatch(name)
            and isinstance(version, str) and _VERSION_RE.fullmatch(version)):
        raise ModuleError(f"expected exact name@version, got {name!r}@{version!r}")
    return f"{name}@{version}"


def _json(raw: bytes, marker: str) -> _Record:
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constant)
        # Reject numeric overflow and unpaired surrogates, including in extension fields.
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise ModuleError(f"invalid {marker} JSON: {exc}") from exc
    if not isinstance(data, dict) or type(data.get(marker)) is not int or data[marker] != 1:
        raise ModuleError(f"expected {marker} format 1")
    return data


def _check_files(files: Any, manifest: str) -> None:
    if not isinstance(files, list) or len(files) < 2:
        raise ModuleError("expected manifest and code file records")
    seen: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or item.keys() != {"path", "size", "sha256", "executable"}:
            raise ModuleError("invalid file record")
        rel = item["path"]
        if (not isinstance(rel, str) or not all(_PART_RE.fullmatch(p) for p in rel.split("/"))
                or rel.casefold() in seen or rel.casefold() == PACK_INDEX):
            raise ModuleError(f"unsafe or duplicate file path {rel!r}")
        seen.add(rel.casefold())
        if (type(item["size"]) is not int or item["size"] < 0 or type(item["executable"]) is not bool
                or not isinstance(item["sha256"], str) or not _HASH.fullmatch(item["sha256"])):
            raise ModuleError(f"invalid file record for {rel}")
    if not any(f["path"] == MANIFEST and f["sha256"] == manifest for f in files):
        raise ModuleError("manifest SHA-256 disagrees with file records")


def _unpack(archive: Path, dest: Path, expected: str | None = None) -> tuple[Module, _Record]:
    _regular(archive)
    digest = _sha256_file(archive)
    if expected is not None and digest != expected:
        raise ModuleError(f"archive SHA-256 mismatch for {archive.name}")
    try:
        with zipfile.ZipFile(archive) as pack:
            if sum(i.file_size for i in pack.infolist()) > MAX_PACK_BYTES:
                raise ModuleError(f"oversized pack {archive}")
            if any(i.orig_filename != i.filename for i in pack.infolist()):
                raise ModuleError(f"unsafe archive member in {archive}")
            index = _json(pack.read(PACK_INDEX), "praxic_module_pack")
            raw = pack.read(MANIFEST)
            manifest = _json(raw, "praxic_module")
        if index.keys() != {"praxic_module_pack", "name", "version", "files"}:
            raise ModuleError("invalid pack index fields")
        key = _identity(index["name"], index["version"])
        if (manifest.get("name"), manifest.get("version")) != (index["name"], index["version"]):
            raise ModuleError(f"pack identity disagrees with manifest for {key}")
        _check_files(index["files"], hashlib.sha256(raw).hexdigest())
        module = install_module(archive, dest, sha256=digest)
    except (zipfile.BadZipFile, KeyError, RuntimeError, zlib.error, OverflowError, RecursionError) as exc:
        raise ModuleError(f"invalid pack {archive}: {exc}") from exc
    pin = {"name": module.name, "version": module.version, "archive_sha256": digest,
           "manifest_sha256": module.manifest_sha256, "files": sorted(index["files"], key=lambda f: f["path"])}
    return module, pin


def _entry(module: Module, pin: _Record) -> _Record:
    return {**pin, "category": module.category, "description": module.description,
            "requires": list(module.requires),
            "inputs": {k: v.type for k, v in module.inputs.items()},
            "outputs": {k: v.type for k, v in module.outputs.items()}}


def add_module(catalog: _Path, source: _Path) -> _Record:
    """Contribute a module folder or existing pack. Identical contributions are idempotent."""
    root, src = _path(catalog), _path(source)
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        archive = Path(tmp) / "new.zip"
        if src.is_dir():
            module = load_module(src)
            for rel in module.files:
                _regular(src / rel)
            pack_module(src, archive)
        else:
            _regular(src)
            shutil.copyfile(src, archive)
        module, pin = _unpack(archive, Path(tmp) / "check")
        target = root / (_identity(module.name, module.version) + _SUFFIX)
        try:
            os.link(archive, target)
        except FileExistsError:
            _regular(target)
            if _sha256_file(target) != pin["archive_sha256"]:
                raise ModuleError(f"{target.name} already exists with different bytes") from None
        return _entry(module, pin)


def list_modules(catalog: _Path, *, name: str | None = None, category: str | None = None,
                 version: str | None = None, input_type: str | None = None,
                 output_type: str | None = None) -> list[_Record]:
    """Find modules accepting input_type and producing a type usable as output_type."""
    for value in (input_type, output_type):
        if value is not None and not _TYPE_RE.fullmatch(value):
            raise ModuleError(f"invalid port type {value!r}")
    results = []
    for archive in sorted(_path(catalog).iterdir()):
        if not archive.name.endswith(_SUFFIX):
            continue
        with tempfile.TemporaryDirectory() as tmp:
            module, pin = _unpack(archive, Path(tmp) / "check")
        if archive.name != _identity(module.name, module.version) + _SUFFIX:
            raise ModuleError(f"wrong catalog filename {archive.name}")
        if any(v is not None and v != actual for v, actual in (
                (name, module.name), (version, module.version), (category, module.category))):
            continue
        if input_type and not any(compatible(input_type, p.type) for p in module.inputs.values()):
            continue
        if output_type and not any(compatible(p.type, output_type) for p in module.outputs.values()):
            continue
        results.append(_entry(module, pin))
    return results


def lock_modules(catalog: _Path, selections: Sequence[str], output: _Path) -> _Record:
    """Write a new portable lock for one or more exact name@version strings."""
    root, target = _path(catalog), _path(output)
    if not selections or isinstance(selections, str):
        raise ModuleError("select one or more name@version pairs")
    pins = {}
    for selection in selections:
        name, _, version = selection.partition("@")
        key = _identity(name, version)
        if name in pins:
            raise ModuleError(f"duplicate module {name}")
        with tempfile.TemporaryDirectory() as tmp:
            module, pin = _unpack(root / (key + _SUFFIX), Path(tmp) / "check")
        if (module.name, module.version) != (name, version):
            raise ModuleError(f"wrong package for {key}")
        pins[name] = pin
    lock = {"praxic_module_lock": 1, "modules": [pins[n] for n in sorted(pins)]}
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / "lock"
        staged.write_bytes((json.dumps(lock, sort_keys=True, indent=2) + "\n").encode())
        os.link(staged, target)
    return lock


def _read_lock(path: _Path) -> _Record:
    source = _path(path)
    _regular(source)
    lock = _json(source.read_bytes(), "praxic_module_lock")
    if (lock.keys() != {"praxic_module_lock", "modules"}
            or not isinstance(lock["modules"], list) or not lock["modules"]):
        raise ModuleError("expected a nonempty module lock")
    names = set()
    for pin in lock["modules"]:
        if not isinstance(pin, dict) or pin.keys() != {"name", "version", "archive_sha256", "manifest_sha256", "files"}:
            raise ModuleError("invalid module pin")
        key = _identity(pin["name"], pin["version"])
        if pin["name"] in names:
            raise ModuleError(f"duplicate module {key}")
        names.add(pin["name"])
        for field in ("archive_sha256", "manifest_sha256"):
            if not isinstance(pin[field], str) or not _HASH.fullmatch(pin[field]):
                raise ModuleError(f"invalid {field} for {key}")
        _check_files(pin["files"], pin["manifest_sha256"])
        pin["files"].sort(key=lambda f: f["path"])
    return lock


def _publish(source: Path, target: Path) -> None:
    # Linux RENAME_NOREPLACE also protects an empty directory created during restore.
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, "renameat2"):
        raise ModuleError("atomic restore requires Linux renameat2")
    at_fdcwd, rename_noreplace = -100, 1
    if libc.renameat2(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(target), rename_noreplace):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), target)


def restore_modules(catalog: _Path, lockfile: _Path, destination: _Path) -> _Record:
    """Validate all pinned packs and publish a fresh modules folder in one rename."""
    root, dest = _path(catalog), _path(destination)
    if os.path.lexists(dest):
        raise ModuleError(f"{dest} already exists")
    lock = _read_lock(lockfile)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp) / "modules"
        staged.mkdir()
        for pin in lock["modules"]:
            key = _identity(pin["name"], pin["version"])
            _, actual = _unpack(root / (key + _SUFFIX), staged / pin["name"], pin["archive_sha256"])
            if actual != pin:
                raise ModuleError(f"pack disagrees with lock for {key}")
        _publish(staged, dest)
    return lock


def _tree(folder: Path) -> dict[str, Path]:
    """Walk explicitly so unreadable folders and unexpected empty directories count."""
    found = {}
    pending = [folder]
    while pending:
        for path in pending.pop().iterdir():
            if stat.S_ISDIR(path.lstat().st_mode):
                pending.append(path)
            else:
                _regular(path)
            found[path.relative_to(folder).as_posix()] = path
    return found


def verify_modules(lockfile: _Path, directory: _Path) -> _Record:
    """Check installed contents against a trusted lock without needing the catalog."""
    lock, folder = _read_lock(lockfile), _path(directory)
    found = _tree(folder)
    expected = set()
    for pin in lock["modules"]:
        for item in pin["files"]:
            rel = Path(pin["name"]) / item["path"]
            expected.update(p.as_posix() for p in rel.parents if p != Path("."))
            expected.add(rel.as_posix())
            path = found.get(rel.as_posix())
            if path is None:
                raise ModuleError(f"missing {rel}")
            info = _regular(path)
            if (info.st_size != item["size"] or bool(info.st_mode & stat.S_IXUSR) != item["executable"]
                    or _sha256_file(path) != item["sha256"]):
                raise ModuleError(f"changed {rel}")
        module = load_module(folder / pin["name"])
        if ((module.name, module.version) != (pin["name"], pin["version"])
                or sorted(module.files) != [f["path"] for f in pin["files"]]):
            raise ModuleError(f"manifest disagrees with lock for {pin['name']}")
    if extra := found.keys() - expected:
        raise ModuleError(f"unexpected {min(extra)}")
    return lock
