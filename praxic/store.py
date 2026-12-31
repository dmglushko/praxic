"""Copies of the bytes that runs used and produced, named by their SHA-256."""

import errno
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from . import machine

_CHUNK = 1 << 20
_ARGUMENT = 128 * 1024 - 1  # the longest argument Linux accepts


class Error(ValueError):
    """Something the caller can fix. The message says what."""


class Conflict(Error):
    """Someone else changed the study first. Nothing was written, so trying again is safe."""


class Unclear(Error):
    """The change was saved or may have been, so look at the study before you try again."""


def block(method):
    """Like contextmanager, but finish cleanup even if Ctrl-C interrupts contextlib itself."""
    @wraps(method)
    def enter(*args, **kwargs):
        return _Block(method(*args, **kwargs))
    return enter


class _Block:
    _manage = staticmethod(contextmanager(lambda body: body))

    def __init__(self, body):
        self.body = body
        self.manager = self._manage(body)

    def __enter__(self):
        try:
            return self.manager.__enter__()
        except BaseException:
            self.body.close()
            raise

    def __exit__(self, *error):
        # Protect the first line too. A separate try line can itself be interrupted.
        try: return self.manager.__exit__(*error)  # noqa: E701
        finally:
            # A prompt can keep the traceback alive until the middle of the next edit.
            # Close the generator now, while its transaction and counters are still ours.
            self.body.close()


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


def copy_file(source, target, expected):
    """Write a copy under this name, but only if it has the ``expected`` digest. Returns the digest found."""
    target = Path(os.path.realpath(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".new-{secrets.token_hex(8)}")
    sha = hashlib.sha256()
    try:
        with open(source, "rb") as data, temp.open("xb") as out:
            while chunk := data.read(_CHUNK):
                sha.update(chunk)
                out.write(chunk)
        if (found := sha.hexdigest()) == expected:
            os.replace(temp, target)
        return found
    except FileNotFoundError as exc:
        raise Error(f"Cannot save {target}: {exc}") from None
    finally:
        temp.unlink(missing_ok=True)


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

    def publish(self, *, before=lambda: None):
        # Until publication finishes, staging can still clean up every temporary name.
        for key, temp in self.staged.items():
            before()
            os.replace(temp, self.directory / key)
        self.staged.clear()

    def has(self, key, *, sure=False):
        """Whether the copy is there. ``sure`` opens it, as a network filesystem may remember a deleted name."""
        path = self.path(key)
        if not sure:
            return path.exists()
        try:
            os.close(os.open(path, os.O_RDONLY))
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ESTALE):
                return False
            raise
        return True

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
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ESTALE):
                raise
            raise Error(f"The bytes of {key[:12]} were deleted. Run the operation again") from None
        if digest(data) != key:
            raise Error(f"Stored copy {key[:12]} is damaged. Delete it and run again")
        return data


class Digests:
    """Remembers the digests of files that did not change since. Only a cache, safe to delete.

    One file that is replaced as a whole, so writers on two machines can at worst forget something.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.memory = None
        self.pending = {}
        self.seen = {}  # {(path, stamp): when we first saw it, by a clock that nobody sets}

    def _read(self):
        try:
            known = json.loads(self.path.read_bytes())
            return {k: (str(stamp), str(value)) for k, (stamp, value) in known.items()}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def of(self, path):
        """The digest of the present bytes, or None if there is no file."""
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        if self.memory is None:
            self.memory = self._read()
        key, stamp = str(path), f"{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
        if (known := self.memory.get(key)) and known[0] == stamp:
            return known[1]
        started = time.monotonic()
        first = self.seen.setdefault((key, stamp), started)
        # A second edit within the clock's resolution would keep the same stamp. On a network
        # filesystem that clock is the server's. It can differ from ours, but hardly by an hour.
        margin = 2 if machine.local_disk(str(path.parent)) else 3600
        settled = started - first > 2 or time.time() - max(stat.st_mtime, stat.st_ctime) > margin
        value = hash_file(path)
        if settled:
            self.memory[key] = self.pending[key] = stamp, value
        return value

    def save(self):
        """Only batch creation writes the cache, even on a writable copy of a study."""
        if not self.pending:
            return
        temp = self.path.with_name(f".{self.path.name}-{secrets.token_hex(4)}")
        try:
            temp.write_text(json.dumps({**self._read(), **self.pending}))
            os.replace(temp, self.path)
        except OSError:  # nobody may write here
            temp.unlink(missing_ok=True)
        self.pending.clear()
