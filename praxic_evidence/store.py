"""Immutable, content-addressed project store under ``<project>/.praxic``.

One SQLite transaction appends canonical records and their lookup entries.
Blobs are independently published by hard link. Both use the SHA-256 of their
exact bytes. Only explicit writes may create files or recover a journal.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import itertools
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from . import json_codec

__all__ = ["METADATA", "SCHEMA", "Error", "Store", "canonical", "digest", "parse"]

SCHEMA = 1
METADATA = frozenset({"id", "schema", "kind", "study", "parents"})

_ID = re.compile(r"[0-9a-f]{64}")
_SUBDIRS = ("blobs", "locks", "tmp")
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
    if depth >= json_codec.MAX_DEPTH and isinstance(value, (dict, list)):
        raise Error("invalid_value", "JSON value is nested too deeply")
    if isinstance(value, int) and not -json_codec.INTEGER_BOUND < value < json_codec.INTEGER_BOUND:
        raise Error("invalid_value", f"Integer exceeds {json_codec.MAX_DIGITS} digits")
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
        text = json_codec.dumps(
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
        return json_codec.loads(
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


# Sequence numbers are local publication order. Only content IDs cross stores.
_DATABASE = """
CREATE TABLE records(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    body BLOB NOT NULL,
    archived TEXT
);
CREATE INDEX kinds ON records(kind, id);
CREATE INDEX retired ON records(archived) WHERE archived IS NOT NULL;
CREATE INDEX inventory ON records(id) WHERE kind != 'verdict';
CREATE TABLE links(
    target TEXT NOT NULL, kind TEXT NOT NULL, member INTEGER NOT NULL, role TEXT NOT NULL,
    PRIMARY KEY(target, kind, member)
) WITHOUT ROWID;
CREATE INDEX directions ON links(target, role, member);
CREATE TABLE runs(
    study TEXT NOT NULL, name TEXT NOT NULL, member INTEGER NOT NULL,
    PRIMARY KEY(study, name, member)
) WITHOUT ROWID;
PRAGMA user_version=1;
"""


def _decode(key, data):
    if not isinstance(data, bytes) or digest(data) != key:
        raise Error("corrupt", f"Record content does not match its id: {key}")
    try:
        row = _check_header(parse(data))
        if canonical(row) != data:
            raise Error("corrupt", "Noncanonical encoding")
    except Error as exc:
        raise Error("corrupt", f"Record {key}: {exc}") from None
    row["id"] = key
    return row


@contextlib.contextmanager
def _database_errors():
    try:
        yield
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 255
        if code in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
            sqlite3.SQLITE_READONLY,
            sqlite3.SQLITE_CANTOPEN,
            sqlite3.SQLITE_FULL,
            sqlite3.SQLITE_IOERR,
        ):
            raise Error("io_error", f"Cannot access records.db: {exc}") from exc
        raise Error("corrupt", f"Invalid records.db: {exc}") from exc


def _insert(db, row, data):
    """All secondary lookups, including those rebuilt for verification, come from here."""
    from .graph import archive_kind, links

    kind = row["kind"]
    entries = list(links(row))
    seq = db.execute(
        "INSERT INTO records(id, kind, body, archived) VALUES(?,?,?,?)",
        (row["id"], kind, data, archive_kind(row)),
    ).lastrowid
    db.executemany(
        "INSERT INTO links VALUES(?,?,?,?)", ((target, kind, seq, role) for target, role in entries)
    )
    if kind == "workflow_run" and isinstance(row.get("run_id"), str):
        db.execute("INSERT INTO runs VALUES(?,?,?)", (row["study"], row["run_id"], seq))


# --- Store ------------------------------------------------------------------


def stream_digest(source, destination=None, *, size=None):
    """Hash and optionally copy a binary stream without assembling it in memory."""
    sha = hashlib.sha256()
    count = 0
    while chunk := source.read(1 << 20):
        count += len(chunk)
        if size is not None and count > size:
            raise Error("changed_file", "File grew during capture")
        sha.update(chunk)
        if destination is not None and destination.write(chunk) != len(chunk):
            raise Error("io_error", "Short write copying blob")
    if size is not None and count != size:
        raise Error("changed_file", "File shrank during capture")
    return sha.hexdigest(), count


class BlobStreams:
    """Streaming operations shared by project storage and worker queues."""

    @contextlib.contextmanager
    def _open_blob(self, key):
        _check_id(key)
        folder = self._dir("blobs")
        try:
            fd = os.open(key, _READ_FLAGS, dir_fd=folder)
        except FileNotFoundError:
            raise Error("not_found", f"Missing blob {key}") from None
        except OSError as exc:
            raise _os_error(exc, Path(key)) from None
        finally:
            os.close(folder)
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Error("unsafe_path", f"Not a regular blob: {key}")
            os.set_blocking(fd, True)
            yield source

    def blob_size(self, key):
        """Return the size only after verifying all bytes."""
        return self.copy_blob(key, None)

    def copy_blob(self, key, destination):
        """Write to private staging only. Discard the copy on verification failure."""
        with self._open_blob(key) as source:
            actual, count = stream_digest(source, destination)
        if actual != key:
            raise Error("corrupt", f"blob content does not match its id: {key}")
        return count

    def transfer_blob(self, key, destination):
        """Verify a blob before making it visible in a second store."""
        with self._open_blob(key) as source:
            destination.put_stream(source, expected=key)
            return source.tell()

    def put_stream(self, source, *, expected=None, size=None):
        """Publish a complete file by hard link after hashing its private copy."""
        if expected is not None:
            try:
                self.blob_size(expected)
            except Error as exc:
                if exc.code != "not_found":
                    raise
            else:
                if stream_digest(source, size=size)[0] != expected:
                    raise Error("corrupt", f"blob content does not match its id: {expected}")
                return expected
        temp = ".staging-" + secrets.token_hex(16)
        with contextlib.ExitStack() as cleanup:
            folder = self._dir("blobs")
            cleanup.callback(os.close, folder)
            staging = self._staging_dir()
            cleanup.callback(os.close, staging)
            try:
                return self._publish_stream(source, expected, size, temp, staging, folder)
            except OSError as exc:
                raise _os_error(exc, Path(temp)) from None

    def _publish_stream(self, source, expected, size, temp, staging, folder):
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444, dir_fd=staging)
        try:
            with os.fdopen(fd, "wb") as target:
                key, _ = stream_digest(source, target, size=size)
                if expected is not None and expected != key:
                    raise Error("corrupt", f"blob content does not match its id: {expected}")
                target.flush()
                os.fsync(target.fileno())
            try:
                os.link(temp, key, src_dir_fd=staging, dst_dir_fd=folder, follow_symlinks=False)
            except FileExistsError:
                self.blob_size(key)
            os.fsync(folder)
            return key
        finally:
            os.unlink(temp, dir_fd=staging)


class Store(BlobStreams):
    """A project store. Construction touches nothing; call ``init`` to create it."""

    def __init__(self, root: Path | str):
        self.root = Path(root)
        self.path = self.root / ".praxic"
        self._local = threading.local()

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

    def _database_path(self, base, *, create=False):
        # SQLite opens its own descriptors. Do not open/close a second descriptor
        # on the database inode here: close() could release SQLite's POSIX locks.
        for name in (
            "records",
            "records.db",
            "records.db-journal",
            "records.db-wal",
            "records.db-shm",
        ):
            try:
                # SQLite can unlink the journal during stat(). Check the name
                # again immediately, then back off if the result is still stale.
                for delay in (0, 0, 0.001, 0.002, 0.004, 0.008, 0.016):
                    if delay:
                        time.sleep(delay)
                    info = os.stat(name, dir_fd=base, follow_symlinks=False)
                    if (
                        name != "records.db-journal"
                        or info.st_nlink != 0
                        or not stat.S_ISREG(info.st_mode)
                    ):
                        break
                else:
                    raise Error(
                        "io_error",
                        "Cannot verify records.db-journal. Concurrent writes may be in progress.",
                    )
            except FileNotFoundError:
                if name == "records.db" and not create:
                    raise Error("not_initialized", "Missing records.db") from None
                continue
            if name == "records":
                raise Error(
                    "legacy_store", "Loose records found. Use revision 8b3fae0 or a new project."
                )
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise Error(
                    "unsafe_path", f"Expected a regular file with one link at {self.path / name}"
                )
            if name.endswith(("-wal", "-shm")):
                raise Error("corrupt", "Unexpected WAL files in rollback-journal store")
        return f"file:/proc/self/fd/{base}/records.db"

    def _connect(self, *, write=False, create=False):
        base = self._base()
        try:
            path = self._database_path(base, create=create)
            mode = "rwc" if create else "rw" if write else "ro"
            with _database_errors():
                db = sqlite3.connect(
                    f"{path}?mode={mode}",
                    uri=True,
                    isolation_level=None,
                    timeout=30,
                    check_same_thread=write,
                )
                try:
                    db.execute("PRAGMA trusted_schema=OFF")
                    if not write:
                        # Even mode=ro can create -wal and -shm while checking
                        # a foreign WAL database. Disable shared memory for the
                        # probe, then restore normal locking before reading.
                        db.execute("PRAGMA locking_mode=EXCLUSIVE")
                    if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                        raise Error("corrupt", "Expected a rollback journal")
                    if write:
                        db.execute("PRAGMA synchronous=FULL")
                    else:
                        db.execute("PRAGMA locking_mode=NORMAL")
                    if create:
                        db.executescript("BEGIN IMMEDIATE;" + _DATABASE + "COMMIT;")
                    if db.execute("PRAGMA user_version").fetchone() != (1,):
                        raise Error("corrupt", "Unknown records.db format")
                    return db
                except BaseException:
                    db.close()
                    raise
        except OSError as exc:
            raise _os_error(exc, self.path) from None
        finally:
            os.close(base)

    def init(self) -> None:
        """Create a new store or check an existing one without replacing missing evidence."""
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
            fcntl.flock(base, fcntl.LOCK_EX)
            create = not os.listdir(base)
            self._database_path(base, create=create)
            if create:
                for name in _SUBDIRS:
                    os.mkdir(name, dir_fd=base)
                self._connect(write=True, create=True).close()
                os.fsync(base)
            else:
                os.close(self._dir("blobs"))
                # An explicit init can also recover an interrupted writer.
                if self._local_db is None:
                    self._connect(write=True).close()
        except OSError as exc:
            raise _os_error(exc, self.path) from None
        finally:
            os.close(base)

    def _staging_dir(self):
        return self._work_dir("tmp")

    def _work_dir(self, name: str) -> int:
        """Restore a transient directory on the first write to an exported project."""
        base = self._base()
        try:
            self._database_path(base)
            os.close(self._dir("blobs"))
            try:
                return os.open(name, _DIR_FLAGS, dir_fd=base)
            except FileNotFoundError:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=base)
                return os.open(name, _DIR_FLAGS, dir_fd=base)
        except OSError as exc:
            raise _os_error(exc, self.path / name) from None
        finally:
            os.close(base)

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

    @contextlib.contextmanager
    def connection(self):
        """Use the current batch or a fresh, read-only connection."""
        with _database_errors():
            if self._local_db is not None:
                yield self._local_db
            else:
                with contextlib.closing(self._connect()) as db:
                    yield db

    @property
    def _local_db(self):
        return getattr(self._local, "db", None)

    @property
    def _verified_inventory(self):
        """Only the private, read-only reconstruction has a fixed inventory."""
        return getattr(self._local, "verified_inventory", None)

    @contextlib.contextmanager
    def batch(self):
        """Commit a logical group of records together. Blobs may outlive a rollback."""
        if self._local_db is not None:
            raise Error("nested_batch", "A record transaction is already active")
        os.close(self._dir("blobs"))
        with _database_errors(), contextlib.closing(self._connect(write=True)) as db:
            db.execute("BEGIN IMMEDIATE")
            self._local.db = db
            self._local.parent = None
            try:
                yield
                db.commit()
            finally:
                # Close rolls back on any exception, including an interrupted commit.
                del self._local.db, self._local.parent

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
        record = dict(fields)
        record.update(schema=SCHEMA, kind=kind, study=study, parents=parent_ids)
        data = canonical(record)
        row = parse(data)
        row["id"] = digest(data)
        if self._local_db is None:
            with self.batch():
                self._append(row, data)
        else:
            self._append(row, data)
        return row

    def _append(self, row, data):
        db = self._local_db
        for parent in row["parents"]:
            if parent == self._local.parent:
                continue
            try:
                self.get(parent)
            except Error as exc:
                if exc.code == "not_found":
                    raise Error("missing_parent", f"Parent record not found: {parent}") from None
                raise
            self._local.parent = parent
        existing = db.execute("SELECT body,kind FROM records WHERE id=?", (row["id"],)).fetchone()
        if existing is None:
            _insert(db, row, data)
        elif existing != (data, row["kind"]):
            raise Error("corrupt", f"Existing record differs from its id: {row['id']}")

    def get(self, id: str) -> dict:
        """Check the digest, canonical encoding and header on every fetch."""
        _check_id(id)
        with self.connection() as db:
            result = db.execute("SELECT body FROM records WHERE id=?", (id,)).fetchone()
        if result is None:
            raise Error("not_found", f"Record not found: {id}")
        return _decode(id, result[0])

    def ids(self) -> list[str]:
        """Return the sorted ids of published records. Does not validate them."""
        with self.connection() as db:
            return [key for (key,) in db.execute("SELECT id FROM records ORDER BY id")]

    def scan(self, kind=None):
        """List checked records or individual failures in ID order, using one reader."""
        sql = "SELECT id,body FROM records"
        if kind:
            sql += " WHERE kind=?"
        with self.connection() as db:
            for key, body in db.execute(sql + " ORDER BY id", (kind,) if kind else ()):
                try:
                    row = _decode(key, body)
                except Error as exc:
                    row = {"id": key, "error": exc.code}
                yield row

    @staticmethod
    def _primary_rows(source):
        """Ignore every sender-supplied lookup."""
        return source.execute("SELECT id,body FROM records NOT INDEXED ORDER BY seq")

    def _reconstruct(self, rows, snapshot):
        from .graph import View

        for key, data in rows:
            row = _decode(key, data)
            _insert(self._local_db, row, data)
        view = View(self)
        pin = view.snapshot
        if snapshot is not None and pin != snapshot:
            raise Error("snapshot_mismatch", "Record inventory differs from the requested snapshot")
        missing = self._local_db.execute(
            "SELECT target FROM links WHERE role != 'reference' "
            "AND NOT EXISTS (SELECT 1 FROM records WHERE id=target) LIMIT 1"
        ).fetchone()
        if missing:
            raise Error("corrupt", f"Missing parent: {missing[0]}")
        return view.records.limit, view.records.count, pin

    @contextlib.contextmanager
    def _checked_source(self):
        # A writer can commit while a proof runs. data_version tracks commits on
        # other connections, and the inode catches a replacement of the whole file.
        path = self.path / "records.db"
        # Capture the identity before SQLite opens the file. A replacement
        # immediately after open would otherwise become our baseline.
        base = self._base()
        try:
            original = os.stat("records.db", dir_fd=base, follow_symlinks=False)
        except FileNotFoundError:
            original = None  # Let connection() diagnose a legacy or missing store.
        except OSError as exc:
            raise _os_error(exc, path) from None
        finally:
            os.close(base)
        with self.connection() as source:
            if original is None:
                raise Error("snapshot_mismatch", "Records appeared during verification")
            version = source.execute("PRAGMA data_version").fetchone()
            try:
                yield source
            finally:
                # A failed support gate also carries a complete assessment.
                try:
                    current = path.stat(follow_symlinks=False)
                except FileNotFoundError:
                    raise Error(
                        "snapshot_mismatch", "Records disappeared during verification"
                    ) from None
                if not os.path.samestat(original, current) or (
                    source.execute("PRAGMA data_version").fetchone() != version
                ):
                    raise Error("snapshot_mismatch", "Records changed during verification")

    @contextlib.contextmanager
    def verified(self, snapshot):
        """Rebuild a private, disposable database from the primary table.

        An unnamed temporary database can spill to disk for large inventories.
        No sender-supplied lookup is used to establish support.
        """
        checked = Store(self.root)
        with self._checked_source() as source:
            rows = self._primary_rows(source)
            with checked._verified_rows(rows, snapshot):
                yield checked

    @contextlib.contextmanager
    def _verified_rows(self, rows, snapshot):
        """Use a fresh store and the same reconstruction for either source of canonical rows."""
        with _database_errors(), contextlib.closing(sqlite3.connect("")) as db:
            self._local.db = db
            db.executescript(_DATABASE)
            inventory = self._reconstruct(rows, snapshot)
            db.execute("PRAGMA query_only=ON")
            self._local.verified_inventory = inventory
            yield self

    @contextlib.contextmanager
    def _simulation(self, snapshot):
        """Rebuild the pin for a hypothetical record append. Only the private DB is writable."""
        scratch = Store(self.root)
        with self._checked_source() as source, _database_errors(), contextlib.closing(
            sqlite3.connect("")
        ) as db:
            scratch._local.db = db
            scratch._local.parent = None
            db.executescript(_DATABASE)
            scratch._reconstruct(self._primary_rows(source), snapshot)
            yield scratch

    @contextlib.contextmanager
    def copying(self, target, snapshot):
        """Guard the source through both record reconstruction and blob transfer."""
        with self._checked_source() as source:
            with target.batch():
                if target._local_db.execute("SELECT 1 FROM records LIMIT 1").fetchone():
                    raise Error("destination_exists", "Choose an empty store")
                target._reconstruct(self._primary_rows(source), snapshot)
            yield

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
