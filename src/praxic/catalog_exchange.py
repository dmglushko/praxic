"""One-file offline exchange of a module lock and its exact catalog archives."""

from __future__ import annotations

import os
import shutil
import stat
import struct
import tempfile
import zipfile
from pathlib import Path

from .catalog import (
    _HASH,
    _SUFFIX,
    _Path,
    _Record,
    _identity,
    _path,
    _publish,
    _read_lock,
    _regular,
    _unpack,
)
from .modules import MAX_PACK_BYTES, ModuleError, _sha256_file, _snapshot_pack

__all__ = ["pack_catalog", "inspect_catalog_pack", "unpack_catalog"]

_LOCK = "modules.lock.json"
_MAX_LOCK_BYTES = 16 * 1024 * 1024


def _members(lock: _Record) -> dict[str, _Record]:
    return {"catalog/" + _identity(pin["name"], pin["version"]) + _SUFFIX: pin
            for pin in lock["modules"]}


def _validate(root: Path, members: dict[str, _Record]) -> None:
    for name, pin in members.items():
        with tempfile.TemporaryDirectory(dir=root.parent) as tmp:
            _, actual = _unpack(root / name, Path(tmp) / "check", pin["archive_sha256"])
            if actual != pin:
                raise ModuleError(f"pack disagrees with lock for {name}")


def pack_catalog(catalog: _Path, lockfile: _Path, archive: _Path) -> _Record:
    """Create a new deterministic ZIP. Return its SHA-256 and verified module pins."""
    source, lock_path, target = _path(catalog), _path(lockfile), _path(archive)
    if os.path.lexists(target):
        raise FileExistsError(f"{target} already exists")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        root = Path(tmp) / "handoff"
        (root / "catalog").mkdir(parents=True)
        size = _regular(lock_path).st_size
        if size > _MAX_LOCK_BYTES:
            raise ModuleError("oversized module lock")
        shutil.copyfile(lock_path, root / _LOCK)
        lock = _read_lock(root / _LOCK)
        members = _members(lock)
        for name in members:
            src = source / Path(name).name
            size += _regular(src).st_size
            if size > MAX_PACK_BYTES:
                raise ModuleError("oversized catalog pack")
            shutil.copyfile(src, root / name)
        _validate(root, members)
        staged = Path(tmp) / "pack.zip"
        with zipfile.ZipFile(staged, "x") as out:
            for name in [_LOCK, *sorted(members)]:
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                with (root / name).open("rb") as src_file, out.open(info, "w") as dst:
                    shutil.copyfileobj(src_file, dst)
        digest = _sha256_file(staged)
        os.link(staged, target)
    return {"sha256": digest, "modules": lock["modules"]}


def _stage(archive: _Path, root: Path, expected: str | None = None) -> _Record:
    source = _path(archive)
    size = _regular(source).st_size
    if size > MAX_PACK_BYTES + _MAX_LOCK_BYTES:
        raise ModuleError("oversized catalog pack")
    snapshot = root.parent / "handoff.zip"
    digest = _snapshot_pack(source, snapshot, limit=MAX_PACK_BYTES + _MAX_LOCK_BYTES)
    if expected is not None and digest != expected:
        raise ModuleError("catalog pack SHA-256 mismatch")
    (root / "catalog").mkdir(parents=True)
    try:
        with snapshot.open("rb") as stream, zipfile.ZipFile(stream) as pack:
            infos = pack.infolist()
            names = set(pack.namelist())
            if len(names) != len(infos) or _LOCK not in names:
                raise ModuleError("duplicate member or missing module lock")
            if (pack.getinfo(_LOCK).file_size > _MAX_LOCK_BYTES
                    or sum(i.file_size for i in infos) > MAX_PACK_BYTES):
                raise ModuleError("oversized catalog pack or lock")
            # Only plain stored entries. Account for both headers and the ZIP end
            # record so prepended data, trailing data and gaps cannot carry files.
            length = 22
            for info in infos:
                if (info.orig_filename != info.filename or not info.filename.isascii()
                        or info.compress_type != zipfile.ZIP_STORED or info.flag_bits
                        or info.compress_size != info.file_size or info.extra or info.comment
                        or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)
                        or info.external_attr & 0x10):
                    raise ModuleError(f"invalid catalog member {info.orig_filename!r}")
                # ZipFile reads sizes from the central directory. Check the
                # corresponding local header too, including name, sizes and CRC.
                header = info.FileHeader()
                stream.seek(info.header_offset)
                if stream.read(len(header)) != header:
                    raise ModuleError(f"inconsistent ZIP header for {info.filename!r}")
                length += len(header) + info.file_size + 46 + len(info.filename)
            if length != size or pack.comment:
                raise ModuleError("unexpected data in catalog pack")
            (root / _LOCK).write_bytes(pack.read(_LOCK))
            lock = _read_lock(root / _LOCK)
            members = _members(lock)
            if names != {_LOCK, *members}:
                raise ModuleError("catalog members disagree with module lock")
            # Write only names derived from validated pins, never supplied paths.
            for name in members:
                with pack.open(name) as src, (root / name).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                    if dst.tell() != pack.getinfo(name).file_size:
                        raise ModuleError(f"wrong size for {name}")
    except (zipfile.BadZipFile, EOFError, OverflowError, struct.error) as exc:
        raise ModuleError(f"invalid catalog pack: {exc}") from exc
    _validate(root, members)
    return {"sha256": digest, "modules": lock["modules"]}


def inspect_catalog_pack(archive: _Path) -> _Record:
    """Verify a catalog ZIP and report its SHA-256 and pins without publishing files."""
    with tempfile.TemporaryDirectory() as tmp:
        return _stage(archive, Path(tmp) / "handoff")


def unpack_catalog(archive: _Path, destination: _Path, *, sha256: str) -> _Record:
    """Check a trusted SHA-256 and publish a new catalog and lock directory."""
    if not isinstance(sha256, str) or not _HASH.fullmatch(sha256):
        raise ModuleError("expected 64 lowercase hex digits for SHA-256")
    dest = _path(destination)
    if os.path.lexists(dest):
        raise ModuleError(f"{dest} already exists")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp) / "handoff"
        result = _stage(archive, staged, sha256)
        _publish(staged, dest)
    return result
