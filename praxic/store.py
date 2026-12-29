"""Copies of the bytes that runs used and produced, named by their SHA-256."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager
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


class Digests:
    """Remembers the digests of files that did not change since. Only a cache, safe to delete."""

    def __init__(self, path, *, read_only=False):
        self.memory = {}
        self.read_only = read_only
        try:
            if read_only:
                path = path.as_uri() + "?mode=ro"
            self.db = sqlite3.connect(path, uri=read_only, timeout=1, isolation_level=None)
            if not read_only:
                self.db.execute("CREATE TABLE IF NOT EXISTS seen (path TEXT PRIMARY KEY, stamp TEXT, digest TEXT)")
        except sqlite3.Error:  # nobody may write here
            self.db = None

    @contextmanager
    def without_writes(self):
        """A preview may read the cache even in a writable study."""
        previous, self.read_only = self.read_only, True
        try:
            yield
        finally:
            self.read_only = previous

    def of(self, path):
        """The digest of the present bytes, or None if there is no file."""
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        key, stamp = str(path), f"{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
        if (known := self.memory.get(key)) and known[0] == stamp:
            return known[1]
        if (known := self._ask("SELECT stamp, digest FROM seen WHERE path = ?", key)) and known[0] == stamp:
            self.memory[key] = known
            return known[1]
        now = time.time()
        value = hash_file(path)
        # A second edit within the clock's resolution would keep the same stamp.
        if now - stat.st_mtime > 2 and now - stat.st_ctime > 2:
            self.memory[key] = stamp, value
            if not self.read_only:
                self._ask("INSERT OR REPLACE INTO seen VALUES (?, ?, ?)", key, stamp, value)
        return value

    def _ask(self, sql, *args):
        try:
            return self.db and self.db.execute(sql, args).fetchone()
        except sqlite3.Error:
            return None

    def close(self):
        if self.db:
            self.db.close()
