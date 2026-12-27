"""Copies of the bytes that runs used and produced, named by their SHA-256."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

_CHUNK = 1 << 20
_ARGUMENT = 128 * 1024 - 1  # the longest argument Linux accepts


class Error(ValueError):
    """Something the caller can fix. The message says what."""


def dumps(value):
    """One text per JSON value, so equal values always have equal digests."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except (TypeError, ValueError) as exc:
        raise Error(f"Expected a JSON value: {exc}") from None


def argument(data, name):
    """Contents as text for a command line, without the line break that ends most files."""
    if len(data) > _ARGUMENT:
        raise Error(f"{name!r} is too large to pass as a value. Pass it as a path")
    try:
        text = data.decode()
    except UnicodeDecodeError:
        text = "\0"
    if "\0" in text:
        raise Error(f"{name!r} is not text, so it cannot be passed as a value. Pass it as a path")
    return text.removesuffix("\n").removesuffix("\r")


def digest(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def hash_file(path):
    with open(path, "rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


class Blobs:
    """A flat directory of read-only files. Safe for several writers on a shared filesystem."""

    def __init__(self, directory):
        self.directory = Path(directory)

    def path(self, key):
        if not re.fullmatch("[0-9a-f]{64}", key):
            raise Error(f"Invalid digest {key!r}")
        return self.directory / key

    def has(self, key):
        return self.path(key).exists()

    def put(self, data):
        return self._publish(iter([data.encode() if isinstance(data, str) else data]))

    def put_file(self, path):
        """Hash the copy we keep, so a file edited meanwhile cannot get the wrong digest."""
        with open(path, "rb") as source:
            return self._publish(iter(lambda: source.read(_CHUNK), b""))

    def _publish(self, chunks):
        self.directory.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256()
        fd, temp = tempfile.mkstemp(dir=self.directory, prefix=".new-")
        try:
            with os.fdopen(fd, "wb") as target:
                for chunk in chunks:
                    sha.update(chunk)
                    target.write(chunk)
                os.fchmod(target.fileno(), 0o444)
            key = sha.hexdigest()
            os.replace(temp, self.path(key))
            return key
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise

    def checked(self, key):
        """The path of a stored copy, after reading it once in small parts."""
        path = self.path(key)
        if not path.exists():
            raise Error(f"The bytes of {key[:12]} were deleted. Run the operation again")
        if hash_file(path) != key:
            raise Error(f"Stored copy {key[:12]} is damaged. Delete it and run again")
        return path

    def read(self, key):
        try:
            data = self.path(key).read_bytes()
        except FileNotFoundError:
            raise Error(f"The bytes of {key[:12]} were deleted. Run the operation again") from None
        if digest(data) != key:
            raise Error(f"Stored copy {key[:12]} is damaged. Delete it and run again")
        return data
