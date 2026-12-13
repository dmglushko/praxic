"""Edit one declared module source without running the module."""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import stat
from codecs import BOM_UTF8
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import NamedTuple

from .module_draft import _diagnose
from .modules import MANIFEST, ModuleError, _path_problem, _validate_manifest

_LIMIT = 2 * 1024 * 1024
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029\ufdd0\ufdd1]")


def _check_text(text: str) -> None:
    if not isinstance(text, str) or _UNSAFE.search(text) or text.startswith("\ufeff"):
        raise ModuleError("expected UTF-8 source with LF line breaks and no binary controls or extra BOM")


class _Identity(NamedTuple):
    device: int
    inode: int
    mode: int
    uid: int
    gid: int


class _Revision(NamedTuple):
    raw: bytes
    identity: _Identity
    ctime_ns: int


def _identity(info: os.stat_result) -> _Identity:
    return _Identity(info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid)


@contextmanager
def _directories(root: Path, relative: Path, lock: int):
    """Pin each directory and lock the same inode as ModuleDraft."""
    with ExitStack() as stack:
        fd = None
        chain = []
        for part in (*root.parts, *relative.parent.parts):
            fd = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            stack.callback(os.close, fd)
            if len(chain) + 1 == len(root.parts):
                directory = fd
                fcntl.flock(directory, lock)
            chain.append(_identity(os.fstat(fd)))
        yield directory, fd, chain


def _snapshot(parent: int, name: str) -> _Revision:
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ModuleError(f"{name} must be a regular file without links")
    if info.st_size > _LIMIT:
        raise ModuleError(f"{name} exceeds 2 MiB")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ModuleError(f"{name} changed on disk")
        raw = stream.read(_LIMIT + 1)
        if len(raw) != info.st_size or info.st_ctime_ns != os.fstat(fd).st_ctime_ns:
            raise ModuleError(f"{name} changed on disk")
    return _Revision(raw, _identity(info), info.st_ctime_ns)


class ModuleSource:
    """An LF text buffer tied to a source file and its manifest revision."""

    @classmethod
    def open(cls, module_path: str | os.PathLike[str], relative_name: str) -> ModuleSource:
        with _diagnose(module_path):
            path = Path(module_path).absolute()
            root = path.parent if path.name == MANIFEST and not path.is_dir() else path
            if (not isinstance(relative_name, str) or _path_problem(relative_name)
                    or relative_name.casefold() == MANIFEST):
                raise ModuleError("expected an exact relative entry or code name")
            relative = Path(relative_name)
            with _directories(root, relative, fcntl.LOCK_SH) as (directory, parent, chain):
                manifest = _snapshot(directory, MANIFEST)
                # Check membership before reading source, and bound the read before
                # full validation parses Python files.
                data = json.loads(manifest.raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ModuleError("module.json must hold an object")
                code = data.get("code", [])
                if relative_name != data.get("entry") and not (isinstance(code, list) and relative_name in code):
                    raise ModuleError(f"{relative_name!r} is not a declared entry or code file")
                revision = _snapshot(parent, relative.name)
                _validate_manifest(root, root / MANIFEST, manifest.raw)
                return cls(root, relative, chain, manifest, revision)

    def __init__(self, root, relative, chain, manifest, revision):
        self._root = root
        self._relative = relative
        self._chain = chain
        self._manifest = manifest
        self._revision = revision
        raw, identity, _ = revision
        if stat.S_IMODE(identity.mode) & ~0o777:
            raise ModuleError("cannot edit a file with special mode bits")
        self._bom = BOM_UTF8 if raw.startswith(BOM_UTF8) else b""
        self._newline = "\r\n" if b"\r\n" in raw else "\n"
        text = raw.removeprefix(self._bom).decode("utf-8")
        if self._newline == "\r\n" and "\n" in text.replace("\r\n", ""):
            raise ModuleError("mixed LF and CRLF line endings")
        self.text = self._baseline = text.replace("\r\n", "\n")
        _check_text(self.text)

    @property
    def path(self) -> Path:
        return self._root / self._relative

    @property
    def dirty(self) -> bool:
        return self.text != self._baseline

    def _check(self, directory, parent):
        if _snapshot(directory, MANIFEST) != self._manifest:
            raise ModuleError("module.json changed on disk")
        if _snapshot(parent, self.path.name) != self._revision:
            raise ModuleError(f"{self.path} changed on disk")
        for path, expected in zip(reversed(self.path.parents), self._chain, strict=True):
            if _identity(path.lstat()) != expected:
                raise ModuleError(f"directory changed on disk: {path}")

    def save(self) -> Path:
        """Publish the current buffer if the opened revisions still match."""
        with _diagnose(self.path):
            text = self.text
            _check_text(text)
            raw = self._bom + text.replace("\n", self._newline).encode("utf-8")
            if len(raw) > _LIMIT:
                raise ModuleError("source exceeds 2 MiB")
            with _directories(self._root, self._relative, fcntl.LOCK_EX) as (directory, parent, chain):
                if chain != self._chain:
                    raise ModuleError("module or source directory changed on disk")
                self._check(directory, parent)
                if raw != self._revision.raw:
                    self._publish(directory, parent, raw)
                    self._baseline = text
        return self.path

    def _publish(self, directory, parent, raw):
        _, _, mode, uid, gid = self._revision.identity
        if not mode & stat.S_IWUSR or uid != os.geteuid():
            raise ModuleError("source must be owned and writable by the current user")
        temp = f".source-{secrets.token_hex(12)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        with os.fdopen(fd, "wb") as stream:
            created = os.fstat(fd)
            try:
                stream.write(raw)
                stream.flush()
                if created.st_gid != gid:
                    os.fchown(fd, -1, gid)
                os.fchmod(fd, stat.S_IMODE(mode))
                staged = os.fstat(fd)
                if (staged.st_mode, staged.st_uid, staged.st_gid) != (mode, uid, gid):
                    raise ModuleError("cannot preserve source permissions")
                self._check(directory, parent)
                current = os.stat(temp, dir_fd=parent, follow_symlinks=False)
                if not os.path.samestat(staged, current) or current.st_ctime_ns != staged.st_ctime_ns or current.st_nlink != 1:
                    raise ModuleError("temporary file changed on disk")
                os.replace(temp, self.path.name, src_dir_fd=parent, dst_dir_fd=parent)
            except BaseException:
                try:
                    if os.path.samestat(created, os.stat(temp, dir_fd=parent, follow_symlinks=False)):
                        os.unlink(temp, dir_fd=parent)
                except FileNotFoundError:
                    pass
                raise
            saved = os.fstat(fd)
            self._revision = _Revision(raw, _identity(saved), saved.st_ctime_ns)
