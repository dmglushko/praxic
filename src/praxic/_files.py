"""Descriptor-based access to local Praxic documents on POSIX."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO


@contextmanager
def descend(fd: int, parts: Iterable[str]) -> Iterator[int]:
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
def directory(path: Path, *, writing: bool = False) -> Iterator[int]:
    if os.name != "posix":
        raise RuntimeError("This operation requires POSIX directory descriptors")
    first = os.open(path.anchor or ".", os.O_RDONLY | os.O_DIRECTORY)
    with descend(first, path.parts[1:] if path.anchor else path.parts) as fd:
        if writing:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd


@contextmanager
def read_file(root: int, path: str) -> Iterator[BinaryIO]:
    """Open one regular file below the root without following links."""
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError("Expected a relative file path without dot components")
    with descend(os.dup(root), parts[:-1]) as parent:
        mode = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False).st_mode
        if not stat.S_ISREG(mode):
            raise ValueError(f"Expected regular file {path!r}")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], flags, dir_fd=parent), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError(f"Expected regular file {path!r}")
            yield stream
