"""Edit an existing module manifest without importing or running its program."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .modules import MANIFEST, Module, ModuleError, _locate, _read_regular, _validate_manifest


@contextmanager
def _diagnose(path):
    try:
        yield
    except ModuleError:
        raise
    except (OSError, ValueError, TypeError, OverflowError, RuntimeError) as exc:
        raise ModuleError(str(exc), where=str(path)) from exc


def _check_json(value):
    # json.dumps silently turns tuples into lists and integer keys into strings.
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ModuleError("JSON object keys must be strings")
            _check_json(item)
    elif type(value) is list:
        for item in value:
            _check_json(item)
    elif value is not None and type(value) not in (str, bool, int, float):
        raise ModuleError("expected a JSON value")


def _encode(data) -> bytes:
    if type(data) is not dict:
        raise ModuleError("expected a JSON object")
    _check_json(data)
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()


class ModuleDraft:
    """A mutable manifest with a byte revision for optimistic concurrency."""

    def __init__(self, root: Path, data: dict[str, Any], revision: bytes):
        self._root = root
        self._directory = root.stat()
        self.data = data
        self._revision = revision
        self._baseline = _encode(data)

    @property
    def root(self) -> Path:
        return self._root

    @property
    def path(self) -> Path:
        return self.root / MANIFEST

    @classmethod
    def open(cls, path: str | os.PathLike[str]) -> ModuleDraft:
        """Open a valid module folder or its module.json."""
        file = Path(path)
        with _diagnose(file):
            if any(part.is_symlink() for part in (file, *file.parents)):
                raise ModuleError(f"cannot edit through a symbolic link: {file}")
            root, manifest = _locate(file)
            raw = _read_regular(manifest, what="manifest")
            data, _ = _validate_manifest(root, manifest, raw)
            return cls(root, data, raw)

    @property
    def dirty(self) -> bool:
        """Include changes to JSON types and declaration order."""
        with _diagnose(self.path):
            return _encode(self.data) != self._baseline

    def replace(self, data: dict[str, Any]) -> None:
        """Copy a JSON object. Defer manifest and file checks until validate or save."""
        with _diagnose(self.path):
            self.data = json.loads(_encode(data))

    def _check_root(self):
        if self.root.resolve() != self.root or not os.path.samestat(self._directory, self.root.stat()):
            raise ModuleError("module directory changed on disk")

    def _snapshot(self) -> bytes:
        encoded = _encode(self.data)
        return self._revision if encoded == self._baseline else encoded

    def validate(self) -> Module:
        """Return a checked, detached snapshot with the digest of the proposed file."""
        with _diagnose(self.path):
            self._check_root()
            return _validate_manifest(self.root, self.path, self._snapshot())[1]

    def save(self) -> Path:
        """Validate and atomically replace the opened revision under a directory lock."""
        with _diagnose(self.path):
            directory = os.open(self.root, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX)
                self._check_root()
                if not os.path.samestat(self._directory, os.fstat(directory)):
                    raise ModuleError("module directory changed on disk")
                raw = self._snapshot()
                _validate_manifest(self.root, self.path, raw)
                mode = self._check_revision(directory)
                if raw != self._revision:
                    self._publish(directory, raw, mode)
                    self._revision = self._baseline = raw
            finally:
                os.close(directory)
        return self.path

    def _check_revision(self, directory: int) -> int:
        try:
            current = os.stat(MANIFEST, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            raise ModuleError("module.json was removed from disk") from None
        if not stat.S_ISREG(current.st_mode):
            raise ModuleError("module.json must be a regular file, not a symbolic link or special file")
        fd = os.open(MANIFEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            mode = os.fstat(fd).st_mode
            if not stat.S_ISREG(mode) or stream.read() != self._revision:
                raise ModuleError("module.json changed on disk; reopen it before saving")
            return mode & 0o777

    def _publish(self, directory: int, raw: bytes, mode: int) -> None:
        temp = f".module-{secrets.token_hex(12)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fchmod(fd, mode)
            self._check_revision(directory)
            os.replace(temp, MANIFEST, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(temp, dir_fd=directory)
            raise
