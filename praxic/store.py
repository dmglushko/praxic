"""Copies of the bytes that runs used and produced, named by their SHA-256."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

_CHUNK = 1 << 20
_ARGUMENT = 128 * 1024 - 1  # the longest argument Linux accepts


class Error(ValueError):
    """Something the caller can fix. The message says what."""


def report_read_errors(query):
    """Report which file prevented a listing or table from being read."""
    @wraps(query)
    def read(*args, **kwargs):
        try:
            return query(*args, **kwargs)
        except OSError as exc:
            raise Error(f"Cannot read study data: {exc}") from None
    return read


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
        self.staged = None

    def path(self, key):
        if not re.fullmatch("[0-9a-f]{64}", key):
            raise Error(f"Invalid digest {key!r}")
        return (self.staged or {}).get(key) or self.directory / key

    @contextmanager
    def staging(self):
        """Only this object sees copies made in the block, until ``publish``. Otherwise they are gone after it."""
        self.staged = {}
        try:
            yield
        finally:
            for temp in self.staged.values():
                temp.unlink(missing_ok=True)
            self.staged = None

    def publish(self):
        while self.staged:
            key, temp = self.staged.popitem()
            os.replace(temp, self.directory / key)

    def has(self, key):
        return self.path(key).exists()

    def put(self, data):
        return self._publish(iter([data.encode() if isinstance(data, str) else data]))

    def put_file(self, path, expected=None):
        """Hash the copy we keep, so a file edited meanwhile cannot get the wrong digest.

        Returns the digest. Bytes other than the ``expected`` ones are not kept.
        """
        with open(path, "rb") as source:
            return self._publish(iter(lambda: source.read(_CHUNK), b""), expected)

    def _publish(self, chunks, expected=None):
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
            if expected not in (None, key) or key in (self.staged or ()):
                os.unlink(temp)
            elif self.staged is None:
                os.replace(temp, self.path(key))
            else:
                self.staged[key] = Path(temp)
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

    def __init__(self, path, *, create=True, read_only=False):
        self.memory = {}
        self.pending = {}
        self.db = None
        try:
            mode = "ro" if read_only else "rwc" if create else "rw"
            self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=" + mode,
                                      uri=True, timeout=1, isolation_level=None)
            if create:
                self.db.execute("CREATE TABLE IF NOT EXISTS seen (path TEXT PRIMARY KEY, stamp TEXT, digest TEXT)")
        except sqlite3.Error:  # nobody may write here
            self.db = None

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
            self.pending[key] = stamp, value
        return value

    def save(self):
        """Only batch creation writes the cache, even on a writable copy of a study."""
        for key, (stamp, value) in self.pending.items():
            self._ask("INSERT OR REPLACE INTO seen VALUES (?, ?, ?)", key, stamp, value)
        self.pending.clear()

    def _ask(self, sql, *args):
        try:
            return self.db and self.db.execute(sql, args).fetchone()
        except sqlite3.Error:
            return None

    def close(self):
        if self.db:
            self.db.close()
