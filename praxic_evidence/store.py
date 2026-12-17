"""Immutable, content-addressed project store under ``<project>/.praxic``.

Records are flat JSON objects published as ``.praxic/records/<id>.json``.
Blobs are raw bytes published as ``.praxic/blobs/<id>``. Every ID is the
lowercase SHA-256 hex digest of the stored bytes, so a file can never change
without its ID changing. Files are written to ``.praxic/tmp`` first, synced
and then hard-linked into place, so readers never see a partial file and an
existing file is never replaced. Paths inside ``.praxic`` are opened relative
to directory descriptors with ``O_NOFOLLOW``, so symbolic links are rejected
rather than followed. Reading never creates or modifies anything.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import itertools
import json
import os
import re
import secrets
import stat
import threading
from collections.abc import Iterator
from pathlib import Path

__all__ = ["METADATA", "SCHEMA", "Error", "Store", "canonical", "digest", "parse"]

SCHEMA = 1
METADATA = frozenset({"id", "schema", "kind", "study", "parents"})

_ID = re.compile(r"[0-9a-f]{64}")
_RECORD_NAME = re.compile(r"([0-9a-f]{64})\.json")
_SUBDIRS = ("records", "blobs", "locks", "tmp")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
_held = threading.local()


class Error(ValueError):
    """A structured failure: ``code`` is stable, ``str(error)`` is the message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# --- Canonical JSON ---------------------------------------------------------


def _check_value(value: object, depth: int = 0) -> None:
    if depth > 256:
        raise Error("invalid_value", "JSON value is nested too deeply")
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        raise Error("invalid_value", "floating-point numbers are not allowed")
    if isinstance(value, list):
        for item in value:
            _check_value(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise Error("invalid_value", f"object key must be a string: {key!r}")
            _check_value(item, depth + 1)
        return
    raise Error("invalid_value", f"unsupported JSON type: {type(value).__name__}")


def canonical(value: object) -> bytes:
    """Encode as compact UTF-8 JSON with keys sorted by code point.

    Accepts only dict (string keys), list, str, int, bool and None.
    """
    _check_value(value)
    try:
        text = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        return text.encode("utf-8")
    except (ValueError, UnicodeEncodeError) as exc:
        raise Error("invalid_value", f"cannot encode JSON: {exc}") from None


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise Error("invalid_json", f"duplicate key: {key!r}")
        result[key] = value
    return result


def _reject_float(text: str) -> object:
    raise Error("invalid_json", f"floating-point number not allowed: {text}")


def _reject_constant(text: str) -> object:
    raise Error("invalid_json", f"non-standard constant not allowed: {text}")


def parse(data: bytes | str) -> object:
    """Parse one strict JSON document: UTF-8, no floats, no duplicate keys."""
    if isinstance(data, (bytes, bytearray, memoryview)):
        try:
            data = bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Error("invalid_json", f"not valid UTF-8: {exc}") from None
    elif not isinstance(data, str):
        raise Error("invalid_json", "JSON input must be bytes or str")
    try:
        return json.loads(
            data,
            object_pairs_hook=_no_duplicates,
            parse_float=_reject_float,
            parse_constant=_reject_constant,
        )
    except Error:
        raise
    except (ValueError, RecursionError) as exc:
        raise Error("invalid_json", f"invalid JSON: {exc}") from None


def digest(data: bytes) -> str:
    """Return the lowercase SHA-256 hex digest of ``data``."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise Error("invalid_value", "digest requires bytes")
    return hashlib.sha256(data).hexdigest()


def _check_id(value: object, what: str = "id") -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise Error("invalid_id", f"{what} must be 64 lowercase hex characters: {value!r}")
    return value


def _check_text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise Error("invalid_record", f"{what} must be a non-empty string")
    return value


def _check_header(record: object) -> dict:
    if not isinstance(record, dict):
        raise Error("corrupt", "record is not a JSON object")
    if "id" in record:
        raise Error("corrupt", "stored record must not contain an id")
    if type(record.get("schema")) is not int or record["schema"] != SCHEMA:
        raise Error("corrupt", f"unsupported record schema: {record.get('schema')!r}")
    for name in ("kind", "study"):
        value = record.get(name)
        if not isinstance(value, str) or not value:
            raise Error("corrupt", f"record {name} must be a non-empty string")
    parents = record.get("parents")
    if not isinstance(parents, list):
        raise Error("corrupt", "record parents must be a list")
    for parent in parents:
        if not isinstance(parent, str) or not _ID.fullmatch(parent):
            raise Error("corrupt", f"invalid parent id: {parent!r}")
    if any(a >= b for a, b in itertools.pairwise(parents)):
        raise Error("corrupt", "record parents must be sorted and unique")
    return record


# --- Store ------------------------------------------------------------------


class Store:
    """A project store. Construction touches nothing; call ``init`` to create it."""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.path = self.root / ".praxic"

    def __repr__(self) -> str:
        return f"Store({str(self.root)!r})"

    # Directory access ---------------------------------------------------

    def _base(self) -> int:
        try:
            return os.open(self.path, _DIR_FLAGS)
        except FileNotFoundError:
            raise Error("not_initialized", f"no store at {self.path}") from None
        except OSError as exc:
            raise _os_error(exc, self.path) from None

    def _dir(self, name: str) -> int:
        base = self._base()
        try:
            return os.open(name, _DIR_FLAGS, dir_fd=base)
        except FileNotFoundError:
            raise Error("not_initialized", f"store directory missing: {self.path / name}") from None
        except OSError as exc:
            raise _os_error(exc, self.path / name) from None
        finally:
            os.close(base)

    def init(self) -> None:
        """Create the store directories. Idempotent; refuses symbolic links."""
        try:
            os.mkdir(self.path)
        except FileExistsError:
            pass
        except FileNotFoundError:
            raise Error("not_found", f"project directory does not exist: {self.root}") from None
        except OSError as exc:
            raise _os_error(exc, self.path) from None
        base = self._base()
        try:
            for name in _SUBDIRS:
                try:
                    os.mkdir(name, dir_fd=base)
                except FileExistsError:
                    pass
                os.close(os.open(name, _DIR_FLAGS, dir_fd=base))
            os.fsync(base)
        except OSError as exc:
            raise _os_error(exc, self.path) from None
        finally:
            os.close(base)

    def _work_dir(self, name: str) -> int:
        """Restore transient directories on the first write to an exported project."""
        try:
            return self._dir(name)
        except Error as exc:
            if exc.code != "not_initialized":
                raise
        # A handoff carries both persistent directories. Never create an
        # absent project or replace a missing evidence directory on write.
        for existing in ("records", "blobs"):
            os.close(self._dir(existing))
        self.init()
        return self._dir(name)

    # Files --------------------------------------------------------------

    def _read(self, sub: str, name: str) -> bytes:
        where = self.path / sub / name
        folder = self._dir(sub)
        try:
            fd = os.open(name, _READ_FLAGS, dir_fd=folder)
        except FileNotFoundError:
            raise Error("not_found", f"not found: {where}") from None
        except OSError as exc:
            raise _os_error(exc, where) from None
        finally:
            os.close(folder)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Error("unsafe_path", f"not a regular file: {where}")
            os.set_blocking(fd, True)
            with os.fdopen(fd, "rb") as handle:
                fd = -1
                return handle.read()
        except OSError as exc:
            raise _os_error(exc, where) from None
        finally:
            if fd >= 0:
                os.close(fd)

    def _publish(self, sub: str, name: str, data: bytes) -> None:
        """Publish ``data`` at ``sub/name`` once; never overwrite or expose a partial file."""
        try:
            existing = self._read(sub, name)
        except Error as exc:
            if exc.code != "not_found":
                raise
        else:
            if existing != data:
                raise Error(
                    "corrupt", f"existing file differs from its id: {self.path / sub / name}"
                )
            return
        tmp, folder = self._work_dir("tmp"), None
        temp = secrets.token_hex(16) + ".tmp"
        try:
            folder = self._dir(sub)
            fd = os.open(
                temp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o444,
                dir_fd=tmp,
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temp, name, src_dir_fd=tmp, dst_dir_fd=folder, follow_symlinks=False)
            except FileExistsError:
                if self._read(sub, name) != data:
                    raise Error(
                        "corrupt", f"existing file differs from its id: {self.path / sub / name}"
                    ) from None
            os.fsync(folder)
        except OSError as exc:
            raise _os_error(exc, self.path / sub / name) from None
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temp, dir_fd=tmp)
            os.close(tmp)
            if folder is not None:
                os.close(folder)

    # Blobs --------------------------------------------------------------

    def put_blob(self, data: bytes) -> str:
        """Store bytes and return their SHA-256 id."""
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise Error("invalid_value", "blob data must be bytes")
        data = bytes(data)
        blob_id = digest(data)
        self._publish("blobs", blob_id, data)
        return blob_id

    def blob(self, id: str) -> bytes:
        """Return the bytes of a blob after checking them against ``id``."""
        _check_id(id)
        data = self._read("blobs", id)
        if digest(data) != id:
            raise Error("corrupt", f"blob content does not match its id: {id}")
        return data

    def blob_present(self, id: str) -> bool:
        """Check for a regular file without reading its contents or following links."""
        _check_id(id)
        folder = self._dir("blobs")
        try:
            return stat.S_ISREG(os.stat(id, dir_fd=folder, follow_symlinks=False).st_mode)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise _os_error(exc, self.path / "blobs" / id) from None
        finally:
            os.close(folder)

    # Records ------------------------------------------------------------

    def add(self, kind: str, study: str, fields: dict, *, parents=()) -> dict:
        """Publish a record and return it, including its ``id``.

        Adds ``schema``, ``kind``, ``study`` and sorted unique ``parents``.
        Every parent must be an existing, valid record. Identical input
        yields the same record and id.
        """
        _check_text(kind, "kind")
        _check_text(study, "study")
        if not isinstance(fields, dict):
            raise Error("invalid_record", "fields must be a dict")
        clash = sorted(METADATA.intersection(fields))
        if clash:
            raise Error("invalid_record", f"fields cannot set metadata: {', '.join(clash)}")
        if isinstance(parents, (str, bytes)):
            raise Error("invalid_record", "parents must be a collection of ids, not a string")
        try:
            parent_ids = sorted({_check_id(p, "parent") for p in parents})
        except TypeError:
            raise Error("invalid_record", "parents must be a collection of ids") from None
        for parent in parent_ids:
            try:
                self.get(parent)
            except Error as exc:
                if exc.code == "not_found":
                    raise Error("missing_parent", f"parent record not found: {parent}") from None
                raise
        record = dict(fields)
        record.update(schema=SCHEMA, kind=kind, study=study, parents=parent_ids)
        data = canonical(record)
        record_id = digest(data)
        self._publish("records", record_id + ".json", data)
        result = parse(data)
        result["id"] = record_id
        return result

    def get(self, id: str) -> dict:
        """Return a record with its ``id`` after checking hash, encoding and header."""
        _check_id(id)
        data = self._read("records", id + ".json")
        if digest(data) != id:
            raise Error("corrupt", f"record content does not match its id: {id}")
        try:
            record = _check_header(parse(data))
        except Error as exc:
            raise Error("corrupt", f"record {id}: {exc}") from None
        if canonical(record) != data:
            raise Error("corrupt", f"record {id} is not canonically encoded")
        record["id"] = id
        return record

    def ids(self) -> list[str]:
        """Return the sorted ids of published records. Does not validate them."""
        folder = self._dir("records")
        try:
            names = os.listdir(folder)
        except OSError as exc:
            raise _os_error(exc, self.path / "records") from None
        finally:
            os.close(folder)
        return sorted(m.group(1) for m in map(_RECORD_NAME.fullmatch, names) if m)

    # Locking ------------------------------------------------------------

    @contextlib.contextmanager
    def lock(self, key: str) -> Iterator[None]:
        """Hold an exclusive advisory lock for ``key`` (blocking).

        Excludes other processes and threads using the same store and key.
        A thread may hold only one store lock at a time.
        """
        if not isinstance(key, str) or not key:
            raise Error("invalid_value", "lock key must be a non-empty string")
        try:
            name = digest(key.encode("utf-8")) + ".lock"
        except UnicodeEncodeError:
            raise Error("invalid_value", "lock key is not valid Unicode") from None
        if getattr(_held, "active", False):
            raise Error("nested_lock", "a store lock is already held by this thread")
        folder = self._work_dir("locks")
        try:
            fd = os.open(
                name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=folder
            )
        except OSError as exc:
            raise _os_error(exc, self.path / "locks" / name) from None
        finally:
            os.close(folder)
        _held.active = True
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            _held.active = False
            os.close(fd)


def _os_error(exc: OSError, path: Path) -> Error:
    if exc.errno in (errno.ELOOP, errno.ENOTDIR):
        return Error("unsafe_path", f"symbolic link or non-directory in store path: {path}")
    return Error("io_error", f"{exc.strerror or exc}: {path}")
