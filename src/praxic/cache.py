"""Two-layer content-addressed stage cache with flock leases, atomic writes, and LRU eviction."""

from __future__ import annotations

import contextlib
import datetime as dt
import errno
from enum import Enum
import fcntl
import json
import os
import random
import re
import shutil
import signal
import socket
import stat
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path, PosixPath
from typing import TYPE_CHECKING, Any, Iterable, Iterator, Mapping

from ._format import _OBJECT_NAME_RE, _validate_hex64
from .hashing import blake3_file, blake3_json, normalize_integral_floats, setting_text


if TYPE_CHECKING:
    from ._local import InputValue
    from .stages import Stage


class LockMode(str, Enum):
    """Cross-process cache locking strategy.

    - `FLOCK`: POSIX `fcntl.flock` (default on local Linux/WSL; auto-falls back to `LOCKFILE`
      if the filesystem reports ENOSYS/EOPNOTSUPP/ENOLCK).
    - `LOCKFILE`: Atomic `O_CREAT | O_EXCL` lockfile + stale-age recovery (safe across nodes
      on Lustre/GPFS/NFSv4 shared `/scratch`).
    - `NONE`: Lock-free reads/writes using unique temp files + atomic `os.replace`. Requires
      `max_bytes=None` (no mid-run eviction); run `cache clean --max-gb` between sweeps.
    """

    FLOCK = "flock"
    LOCKFILE = "lockfile"
    NONE = "none"


def normalize_lock_mode(value: LockMode | str) -> LockMode:
    if isinstance(value, LockMode):
        return value
    if isinstance(value, str):
        try:
            return LockMode(value.strip().lower())
        except ValueError:
            pass
    valid = ", ".join(m.value for m in LockMode)
    raise ValueError(f"Invalid lock mode {value!r}; expected one of: {valid}")


_FLOCK_UNSUPPORTED_ERRNOS = frozenset({errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOLCK})


class CacheMode(str, Enum):
    """2x2 read/write cache policy for stage execution."""

    USE = "use"             # Read cache if present; write cache on miss (default)
    READ_ONLY = "read_only" # Read cache if present; do not write cache on miss
    REFRESH = "refresh"     # Ignore existing cache; force run and overwrite cache
    OFF = "off"             # Do not read or write cache

    @property
    def reads(self) -> bool:
        return self in (CacheMode.USE, CacheMode.READ_ONLY)

    @property
    def writes(self) -> bool:
        return self in (CacheMode.USE, CacheMode.REFRESH)


def normalize_cache_mode(value: CacheMode | str | bool) -> CacheMode:
    """Convert a CacheMode, mode string, or bool (`True` -> USE, `False` -> OFF) to CacheMode."""
    if isinstance(value, CacheMode):
        return value
    if isinstance(value, bool):
        return CacheMode.USE if value else CacheMode.OFF
    if isinstance(value, str):
        try:
            return CacheMode(value)
        except ValueError:
            pass
    valid = ", ".join(m.value for m in CacheMode)
    raise ValueError(f"Invalid cache mode {value!r}; expected one of: {valid} (or True/False)")

_SAFE_EXT_RE = re.compile(r"^\.[A-Za-z0-9._-]{1,32}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Names the cache itself creates. Cleanup and eviction delete only entries whose names match these
# patterns, so a directory that is not a cache (or a stray file someone put in one) is never wiped.
_REQUEST_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}\.json$")  # <request_key>.json
_REQUEST_TEMP_RE = re.compile(r"^\.[A-Za-z0-9_-]{1,128}\.[0-9a-f]{32}\.tmp$")  # see `_publish_record`
# `<host>_<pid>_<uuid hex><suffix>` from `make_temp_path` / `make_ephemeral_path`. The host may
# itself contain `_`, so the owner is matched up to the first `_<pid>_<32 hex>`.
_OWNED_ENTRY_RE = re.compile(r"^(?P<host>.+?)_(?P<pid>\d+)_[0-9a-f]{32}")

# Top-level entries of a cache root. A non-empty directory without a valid `.lock_mode` is adopted
# as a cache (an older cache, or one another process is creating right now) only if every entry in
# it is one of these; anything else means the path is not a cache and is refused.
_LAYOUT_DIRS = ("objects", "requests", "tmp", "ephemeral", "leases", "pools", "stats")
_LAYOUT_FILES = (".lock_mode", ".cache.lock", ".cache.lock.excl")
_LAYOUT_FILE_PREFIXES = (".cache.lock.tmp.", ".cache.lock.stale.", ".cache.lock.reclaim.")


_STAT_HASH_MEMO_MAX = 4096  # file digests remembered per Cache; the oldest unused are dropped

# Quota estimate (`stats/quota.json`): bytes of all objects as of the last full scan plus
# what stores added since. A store skips the scan only while the estimate stays this fraction
# below the limit, `objects/` looks unchanged since the estimate was written, and neither the
# store budget nor the time below has run out. Anything else scans, as every store used to.
_QUOTA_STATE_VERSION = 1
_QUOTA_HEADROOM_DIVISOR = 16  # keep max_bytes // 16 free before trusting the estimate
_QUOTA_RECONCILE_S = 60.0  # rescan at least this often while stores keep arriving
_QUOTA_MIN_STORES_PER_SCAN = 32  # and after max(32, objects // 4) stores


def _dir_signature(path: Path) -> list[int] | None:
    """What changes when an entry is added to, removed from or renamed in `path`. The device is
    left out so hosts sharing a network cache agree."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


class InvalidCacheError(ValueError):
    """The path exists but is not a cache that is safe to open (unrelated files, corrupt marker)."""
_LINK_UNSUPPORTED_ERRNOS = frozenset({errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK, errno.ENOSYS})
_TRANSIENT_FS_ERRNOS = frozenset(
    e for e in (errno.EBUSY, errno.EAGAIN, getattr(errno, "ESTALE", None)) if e is not None
)


def _retry_fs_op(fn: Any, *args: Any, max_attempts: int = 10) -> None:
    """Retry a metadata syscall (`os.replace`, `os.link`) on transient parallel-FS errors (EBUSY/ESTALE)."""
    delay = 0.02
    for attempt in range(max_attempts):
        try:
            fn(*args)
            return
        except OSError as exc:
            if exc.errno not in _TRANSIENT_FS_ERRNOS or attempt + 1 >= max_attempts:
                raise
            time.sleep(delay * (0.5 + random.random()))
            delay = min(delay * 1.6, 0.5)


@contextlib.contextmanager
def _defer_sigterm() -> Iterator[None]:
    """Block SIGTERM across a brief syscall+state-flag transition so finally cleanup is always armed."""
    if not hasattr(signal, "pthread_sigmask"):
        yield
        return
    prev = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        yield
    finally:
        if signal.SIGTERM not in prev:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})


def _entry_latest_mtime(path: Path) -> float:
    """Latest mtime of a file, or of a directory and any files inside it."""
    latest = path.stat().st_mtime
    if path.is_dir():
        for root, _, files in os.walk(path):
            root_path = Path(root)
            try:
                mt = root_path.stat().st_mtime
                if mt > latest:
                    latest = mt
            except OSError:
                pass
            for name in files:
                try:
                    mt = (root_path / name).stat().st_mtime
                    if mt > latest:
                        latest = mt
                except OSError:
                    pass
    return latest


def _count_files_in_entry(path: Path) -> int:
    if path.is_dir() and not path.is_symlink():
        count = 0
        for _, _, files in os.walk(path):
            count += len(files)
        return max(1, count)
    return 1


def _remove_entry(path: Path) -> None:
    """Remove a file or a real directory tree. A symlink is unlinked, never followed."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _is_regular_file(path: Path) -> bool:
    """True for a regular file that is not a symlink (`Path.is_file` follows links)."""
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _is_layout_entry(name: str) -> bool:
    return name in _LAYOUT_DIRS or name in _LAYOUT_FILES or name.startswith(_LAYOUT_FILE_PREFIXES)


def _read_lock_mode_file(marker: Path) -> LockMode | None:
    """The lock mode recorded in `marker`, or None if there is no marker.

    A marker that exists but does not name a mode raises `InvalidCacheError` instead of being
    ignored: guessing a mode would let processes sharing the cache disagree on locking. An empty
    marker gets a moment to fill in, because the `O_EXCL` fallback of `_publish_exclusive_file`
    creates the file before it writes the mode."""
    deadline = time.monotonic() + 2.0
    while True:
        try:
            text = marker.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError) as exc:
            raise InvalidCacheError(f"Cannot read cache marker {marker}: {exc}") from exc
        if text.strip() or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    try:
        return normalize_lock_mode(text)
    except ValueError:
        raise InvalidCacheError(
            f"Cache marker {marker} is corrupt ({text[:40]!r}). Drain every process using this cache, "
            f"then write the lock mode it was created with (flock, lockfile or none) into the marker."
        ) from None


def _inspect_cache_root(root: Path, *, require_existing: bool) -> LockMode | None:
    """Check that `root` is safe to use as a cache and return the lock mode it records.

    Accepted:
      - a missing or empty directory: a new cache (refused with `require_existing=True`);
      - a directory with a valid `.lock_mode` marker: a cache, whatever else it holds;
      - a directory without the marker whose entries are all cache layout names: a cache from
        before the marker existed, or one another process is creating right now (it makes the
        layout directories first and publishes `.lock_mode` last). With `require_existing=True`
        it must also have `objects/` and `requests/`.

    Refused with `InvalidCacheError`: a non-directory, a corrupt marker, a directory holding
    anything else (a project folder, a saved run, a typo'd path), and layout directories that are
    symlinks or files. Cleanup deletes inside `tmp/`, `ephemeral/`, `objects/`, `requests/` and
    `pools/`, so a symlinked layout directory would let it delete files outside the cache.
    Missing roots raise `FileNotFoundError` with `require_existing=True`."""
    if not root.exists():
        if require_existing:
            raise FileNotFoundError(f"No cache at {root}")
        return None
    if not root.is_dir():
        raise InvalidCacheError(f"Cache root {root} is not a directory")
    for name in _LAYOUT_DIRS:
        sub = root / name
        if sub.is_symlink() or (sub.exists() and not sub.is_dir()):
            raise InvalidCacheError(
                f"Cache directory {sub} is a symlink or not a directory; refusing to use {root} as a cache "
                f"because cleaning it could delete files elsewhere. Symlink the cache root instead."
            )
    mode = _read_lock_mode_file(root / ".lock_mode")
    if mode is not None:
        return mode
    with os.scandir(root) as it:
        unknown = sorted(e.name for e in it if not _is_layout_entry(e.name))
    if unknown:
        shown = ", ".join(unknown[:5]) + (", ..." if len(unknown) > 5 else "")
        raise InvalidCacheError(
            f"{root} is not a cache: it has no .lock_mode marker and holds other files ({shown}). "
            f"Refusing to use it, since cache cleanup could delete files in it. "
            f"Pass a new or empty directory, or the right cache directory."
        )
    if require_existing and not ((root / "objects").is_dir() and (root / "requests").is_dir()):
        raise InvalidCacheError(f"{root} is not an initialized cache (no .lock_mode, objects/ or requests/)")
    return None


def _validate_ext(ext: str) -> str:
    if not isinstance(ext, str) or not _SAFE_EXT_RE.match(ext) or ".." in ext:
        raise ValueError(f"Unsafe or invalid output file extension: {ext!r}")
    return ext


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


FileSignature = tuple[str, int, int, int, int]


def file_signature(path: str | os.PathLike[str]) -> FileSignature:
    """Return `(resolved_path, st_ino, st_size, st_mtime_ns, st_ctime_ns)` for drift detection."""
    p = Path(path).resolve()
    st = p.stat()
    return (str(p), st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


class DryRunPlaceholderError(RuntimeError):
    """Raised when user code reads a dry-run placeholder artifact's file, info, or execution."""

    def __init__(self, stage: str, output: str, *, field: str | None = None) -> None:
        self.stage = stage
        self.output = output
        self.field = field
        what = f"output '{output}' .{field}" if field else f"output '{output}'"
        self.summary = f"read of '{stage}' {what}"
        super().__init__(
            f"Stage '{stage}' {what} is a dry-run placeholder (no file yet); this happens in --count, "
            "dry_run=True, and branch discovery for select=/cores=N/pool runs. Guard output reads with `if not run.dry_run:`."
        )


_BASE_PATH_TYPE: type[Path] = PosixPath if os.name == "posix" else type(Path())


class _PlaceholderPath(_BASE_PATH_TYPE):  # type: ignore[valid-type, misc]
    """Path for a dry-run placeholder output: string/name operations work, filesystem access raises."""

    def _identity(self) -> tuple[str, str]:
        parts = self.parts
        if len(parts) >= 3 and parts[0] == "<dry-run>":
            return parts[1], "/".join(parts[2:])
        if len(parts) == 2 and parts[0] == "<dry-run>":
            return parts[1], "<dir>"
        return "?", str(self)

    def __fspath__(self) -> str:
        stage, output = self._identity()
        raise DryRunPlaceholderError(stage, output)


class _PlaceholderMapping(Mapping[str, Any]):
    """Read-only mapping for dry-run placeholder `info`/`execution` that raises on any access."""

    def __init__(self, stage: str, output: str, field_name: str) -> None:
        self._stage = stage
        self._output = output
        self._field = field_name

    def _raise(self) -> Any:
        raise DryRunPlaceholderError(self._stage, self._output, field=self._field)

    def __getitem__(self, key: str) -> Any:
        return self._raise()

    def get(self, key: str, default: Any = None) -> Any:
        return self._raise()

    def __contains__(self, key: object) -> bool:
        return bool(self._raise())

    def __iter__(self) -> Iterator[str]:
        return self._raise()

    def __len__(self) -> int:
        return int(self._raise())

    def __repr__(self) -> str:
        return f"<dry-run {self._field} placeholder for {self._stage}:{self._output}>"


@dataclass(frozen=True)
class Artifact:
    """Reference to an immutable file on disk identified by its BLAKE3 content hash."""

    path: Path
    content_id: str
    name: str = "out"
    stage: str = "input"
    request_key: str | None = None
    cached: bool = False
    size_bytes: int = 0
    info: Mapping[str, Any] = field(default_factory=dict)
    execution: Mapping[str, Any] = field(default_factory=dict)
    ext: str | None = None


@dataclass(frozen=True)
class CacheStats:
    """Summary of disk usage and contents in a Cache directory."""

    root: Path
    object_count: int
    request_count: int
    object_bytes: int
    metadata_bytes: int
    temp_count: int
    max_bytes: int | None
    ephemeral_count: int = 0
    ephemeral_bytes: int = 0
    shared_count: int = 0
    shared_bytes: int = 0


def _matches_request(record: Any, key: str) -> bool:
    return (isinstance(record, dict) and type(record.get("v")) is int
            and record["v"] == 2 and record.get("request_key") == key)


def _write_all(fd: int, data: bytes) -> None:
    """Finish a private metadata file before publishing it, even on a short write."""
    remaining = memoryview(data)
    while remaining:
        written = os.write(fd, remaining)
        if written <= 0:
            raise OSError(errno.EIO, "No progress writing metadata")
        remaining = remaining[written:]


def _append_line(path: Path, line: str) -> None:
    """Append one complete `\n`-terminated line with a single `write()` (`O_APPEND`)."""
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def read_pin_log(path: Path) -> dict[str, float]:
    """Object name -> latest use time from a pin log (`<unix time> <name>` lines).

    Partial or malformed lines (a writer killed mid-line) are skipped."""
    out: dict[str, float] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        t, sep, name = line.strip().partition(" ")
        if not sep or not name:
            continue
        try:
            when = float(t)
        except ValueError:
            continue
        if when > out.get(name, -1.0):
            out[name] = when
    return out


class CacheLease:
    """Cross-process lease protecting active cache objects from eviction.

    The lease is two files in `<root>/leases/`: `<id>.lease` (owner host, pid and lock mode,
    written once and held with `flock` or refreshed as a heartbeat) and `<id>.pins`, an
    append-only log of `<unix time> <object name>` lines. Pinning appends only names not yet in
    the log, so a long run costs O(1) per pin instead of rewriting the whole set.

    Thread-safe: the branches of a parallel local run share one lease. Its own lock guards the
    pin set and the pin log and may be taken with or without the cache lock held."""

    def __init__(self, cache: Cache) -> None:
        self._cache = cache
        self._host = socket.gethostname().replace("/", "_")
        stem = f"{self._host}_{os.getpid()}_{uuid.uuid4().hex}"
        self._path = cache.leases_dir / f"{stem}.lease"
        self._pins_path = cache.leases_dir / f"{stem}.pins"
        self._fp: Any = None
        self._active = False
        self._uses_flock = False
        self._object_names: set[str] = set()
        self._replace_on_next_pin = False
        self._stop_heartbeat: threading.Event | None = None
        self._heartbeat_thread: threading.Thread | None = None
        self._lock = threading.RLock()

    def _start_heartbeat(self) -> None:
        interval = max(0.05, self._cache.lock_stale_s / 3.0)
        stop_ev = threading.Event()
        self._stop_heartbeat = stop_ev

        def _beat() -> None:
            while not stop_ev.wait(interval):
                try:
                    now = time.time()
                    os.utime(self._path, (now, now))
                except OSError:
                    break

        t = threading.Thread(target=_beat, name="praxic-cache-lease-heartbeat", daemon=True)
        self._heartbeat_thread = t
        t.start()

    def __enter__(self) -> CacheLease:
        if self._cache.lock_mode == LockMode.NONE:
            return self
        try:
            with self._cache._locked():
                self._cache.leases_dir.mkdir(parents=True, exist_ok=True)
                with _defer_sigterm():
                    self._fp = open(self._path, "w+", encoding="utf-8")
                if self._cache.lock_mode == LockMode.FLOCK:
                    try:
                        fcntl.flock(self._fp.fileno(), fcntl.LOCK_EX)
                        self._uses_flock = True
                    except OSError as exc:
                        if exc.errno not in _FLOCK_UNSUPPORTED_ERRNOS:
                            raise
                        self._uses_flock = False
                json.dump(
                    {"host": self._host, "pid": os.getpid(), "mode": "flock" if self._uses_flock else "lockfile"},
                    self._fp,
                )
                self._fp.flush()
                with self._lock:
                    self._active = True
                    self._write_pins(sorted(self._object_names), truncate=True)
            if not self._uses_flock:
                self._start_heartbeat()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def begin_ephemeral_scope(self) -> None:
        """Replace pinned objects on the next `pin()` call instead of accumulating across branches."""
        with self._lock:
            self._replace_on_next_pin = True

    def pin(self, object_names: Iterable[str], *, _locked: bool = False) -> None:
        """Add objects to the lease; returns once they are in the pin log. `_locked` is accepted
        for callers holding the cache lock (pinning no longer needs it)."""
        names = list(object_names)
        with self._lock:
            if self._replace_on_next_pin:
                self._replace_on_next_pin = False
                self._object_names = set(names)
                self._write_pins(sorted(self._object_names), truncate=True)
                return
            new = [n for n in dict.fromkeys(names) if n not in self._object_names]
            if not new:
                return
            self._object_names.update(new)
            self._write_pins(new, truncate=False)

    def _write_pins(self, names: list[str], *, truncate: bool) -> None:
        """Append (or rewrite) pin lines (caller holds `self._lock`); an inactive lease writes nothing."""
        if not self._active or self._fp is None:
            return
        stamp = f"{time.time():.3f}"
        payload = "".join(f"{stamp} {n}\n" for n in names)
        if truncate:
            tmp = self._pins_path.with_name(self._pins_path.name + f".tmp.{uuid.uuid4().hex}")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self._pins_path)
        elif payload:
            _append_line(self._pins_path, payload)

    @property
    def object_names(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._object_names)

    def close(self) -> None:
        with self._lock:
            self._active = False
        if self._stop_heartbeat is not None:
            self._stop_heartbeat.set()
            if self._heartbeat_thread is not None:
                self._heartbeat_thread.join(timeout=1.0)
            self._stop_heartbeat = None
            self._heartbeat_thread = None
        with self._lock:
            if self._fp is not None:
                try:
                    self._pins_path.unlink(missing_ok=True)
                    self._path.unlink(missing_ok=True)
                finally:
                    try:
                        if self._uses_flock:
                            fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
                    finally:
                        self._fp.close()
                        self._fp = None
                        self._uses_flock = False


@dataclass
class _PoolMode:
    """Lock-free cache access of one pool worker (see `Cache.enter_pool`)."""

    run_id: str
    wid: str
    pin_log: Path
    names: set[str] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)


POOL_STALE_S = 300.0  # a pool whose worker heartbeats are all older than this no longer blocks eviction


class Cache:
    """Content-addressed disk cache backed by BLAKE3.

    Layout:
      <root>/objects/<content_id><ext>   -- deterministic data files (deduplicated by content)
      <root>/requests/<request_key>.json -- provenance, output content IDs, stage Info & metrics
      <root>/tmp/<host>_<pid>_<uuid>...  -- in-progress staging files (atomically moved on success)
      <root>/ephemeral/...               -- outputs of `use_cache=False` runs (never pruned as tmp)
      <root>/leases/<id>.lease|.pins     -- live leases: owner file + append-only pin log
      <root>/pools/<run_id>/...          -- pool runs (`pool.py`); `live` blocks eviction
      <root>/stats/memory/<stage>.jsonl  -- peak memory / wall time history per stage (scheduling)
      <root>/stats/quota.json            -- advisory byte estimate that spares stores below
                                            `max_bytes` a scan of objects/ (rebuilt when stale)
      <root>/.cache.lock                 -- cross-process lock coordinating lookup/publish/eviction

    Publishing is the same in every mode: the staged output is fsynced, made read-only and
    hard-linked to its object name (an existing object of the same size is kept), then the
    request record is written to a temp file, fsynced and renamed into place. A pool worker
    (`enter_pool`) looks up and publishes without the lock and records the objects it uses in its
    own pin log instead of touching them.
    """

    env_prefix = "PRAXIC_CACHE_"
    default_root = ".praxic_cache"
    default_extension = ".bin"

    def __init__(
        self,
        root: Path | str | None = None,
        max_bytes: int | None = None,
        *,
        verify_hashes: bool = False,
        lock_mode: LockMode | str | None = None,
        lock_timeout_s: float = 300.0,
        lock_stale_s: float = 60.0,
    ) -> None:
        """Open (creating if needed) the cache at `root` (default: `PRAXIC_CACHE_DIR` or `.praxic_cache`).

        Lock mode is fixed when a cache is initialized and recorded in `.lock_mode`. For a new
        cache, precedence is: `lock_mode=` > `PRAXIC_CACHE_LOCK_MODE` > `"lockfile"` inside a
        SLURM job (`SLURM_JOB_ID` set) > `"flock"`. Reopening an existing cache adopts its
        `.lock_mode` and refuses a conflicting mode so concurrent processes never split locking.

        `lock_stale_s` is the age after which a lockfile or lease whose owner can't be checked
        (another host) counts as abandoned; owners refresh theirs every `lock_stale_s / 3`.
        `lock_timeout_s` is how long to wait for the lockfile and must exceed `lock_stale_s`, so a
        waiter outlives a lock left behind by a killed job and can reclaim it.

        A non-empty `root` that is not recognizably a cache is refused with `InvalidCacheError`
        before anything is created in it (see `_inspect_cache_root`). Use `open_existing` to open
        a cache without creating one.
        """
        self.root = self._resolve_root(root)

        if max_bytes is None:
            env_gb = os.environ.get(self.env_prefix + "MAX_GB")
            if env_gb:
                max_bytes = int(float(env_gb) * (1024**3))
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("max_bytes must be non-negative or None")
        self.max_bytes = max_bytes
        self.verify_hashes = verify_hashes

        self._lock_mode_marker = self.root / ".lock_mode"
        requested_lock_mode: LockMode | None = None
        if lock_mode is not None:
            requested_lock_mode = normalize_lock_mode(lock_mode)
        else:
            env_lock = os.environ.get(self.env_prefix + "LOCK_MODE")
            if env_lock:
                requested_lock_mode = normalize_lock_mode(env_lock)

        self.objects_dir = self.root / "objects"
        self.requests_dir = self.root / "requests"
        self.tmp_dir = self.root / "tmp"
        self.ephemeral_dir = self.root / "ephemeral"
        self.leases_dir = self.root / "leases"
        self.pools_dir = self.root / "pools"
        self.stats_dir = self.root / "stats"
        self._pool: _PoolMode | None = None
        self._history_memo: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._lock_path = self.root / ".cache.lock"
        self._excl_lock_path = self.root / ".cache.lock.excl"

        existing_mode = _inspect_cache_root(self.root, require_existing=False)
        if existing_mode is not None:
            self.lock_mode = self._validate_existing_lock_mode(existing_mode, requested_lock_mode)
        else:
            desired_mode = (
                requested_lock_mode
                if requested_lock_mode is not None
                else (LockMode.LOCKFILE if os.environ.get("SLURM_JOB_ID") else LockMode.FLOCK)
            )
            self.lock_mode = desired_mode

        if self.lock_mode == LockMode.NONE and self.max_bytes is not None:
            raise ValueError(
                "max_bytes auto-eviction cannot be combined with lock_mode='none'; "
                "use lock_mode='lockfile' (or 'flock') or run `cache clean --max-gb` between sweeps"
            )
        if lock_timeout_s <= 0:
            raise ValueError("lock_timeout_s must be positive")
        if lock_stale_s <= 0:
            raise ValueError("lock_stale_s must be positive")
        if lock_timeout_s <= lock_stale_s:
            raise ValueError(
                f"lock_timeout_s ({lock_timeout_s}) must exceed lock_stale_s ({lock_stale_s}); otherwise "
                "waiters give up before a lock left by a killed process counts as abandoned"
            )
        self.lock_timeout_s = float(lock_timeout_s)
        self.lock_stale_s = float(lock_stale_s)

        for d in (self.objects_dir, self.requests_dir, self.tmp_dir, self.ephemeral_dir, self.leases_dir):
            d.mkdir(parents=True, exist_ok=True)

        if existing_mode is None:
            marker_bytes = (self.lock_mode.value + "\n").encode("utf-8")
            if not self._publish_exclusive_file(self._lock_mode_marker, marker_bytes):
                winner = self._read_lock_mode_marker()
                if winner is not None:
                    self.lock_mode = self._validate_existing_lock_mode(winner, requested_lock_mode)
                    if self.lock_mode == LockMode.NONE and self.max_bytes is not None:
                        raise ValueError(
                            "max_bytes auto-eviction cannot be combined with lock_mode='none'; "
                            "use lock_mode='lockfile' (or 'flock') or run `cache clean --max-gb` between sweeps"
                        )

        # In-process memoization keyed by (resolved_path, st_ino, st_size, st_mtime_ns, st_ctime_ns).
        self._stat_hash_memo: OrderedDict[tuple[str, int, int, int, int], str] = OrderedDict()
        self._quota_state_path = self.stats_dir / "quota.json"
        self._memo_lock = threading.Lock()
        # Serializes the threads of this process (a parallel local run) before they take the
        # cross-process lock: `lock_mode="none"` has no lock at all, and a lockfile's
        # same-pid ownership checks are not meant to arbitrate between threads.
        self._thread_lock = threading.RLock()
        self._lock_depth = 0

    @classmethod
    def _resolve_root(cls, root: Path | str | None) -> Path:
        if root is None:
            root = os.environ.get(cls.env_prefix + "DIR", cls.default_root)
        return Path(root).resolve()

    @classmethod
    def open_existing(cls, root: Path | str | None = None, *, lock_mode: LockMode | str | None = None) -> Cache:
        """Open the cache at `root` (default: `<env_prefix>DIR` or `default_root`) without creating one.

        For commands that only make sense on an existing cache (status, clean): a typo'd path must
        fail rather than produce a fresh empty cache. Raises `FileNotFoundError` if `root` does not
        exist and `InvalidCacheError` if it is not a cache (empty, unrelated files, corrupt marker).
        A cache from before the `.lock_mode` marker is adopted, which writes the marker."""
        path = cls._resolve_root(root)
        _inspect_cache_root(path, require_existing=True)
        return cls(path, lock_mode=lock_mode)

    def _read_lock_mode_marker(self) -> LockMode | None:
        return _read_lock_mode_file(self._lock_mode_marker)

    def _validate_existing_lock_mode(self, existing: LockMode, requested: LockMode | None) -> LockMode:
        if requested is not None and requested != existing:
            raise ValueError(
                f"Cache at {self.root} is already initialized with lock_mode={existing.value!r}, "
                f"which conflicts with requested lock_mode={requested.value!r}. Switching lock modes "
                f"while a cache is in use breaks mutual exclusion; drain all processes using this cache "
                f"and remove {self._lock_mode_marker} (or use a separate cache directory) before switching."
            )
        if requested is None and existing == LockMode.FLOCK and os.environ.get("SLURM_JOB_ID"):
            raise ValueError(
                f"Cache at {self.root} is initialized with lock_mode='flock', which is not safe across "
                f"SLURM nodes. Drain any processes using this cache and remove {self._lock_mode_marker} "
                f"(or use a new cache directory initialized with lock_mode='lockfile') before running SLURM jobs."
            )
        return existing

    def _publish_exclusive_file(self, target: Path, payload: bytes) -> bool:
        """Atomically publish `payload` at `target` iff `target` does not yet exist."""
        tmp = self.root / f".cache.lock.tmp.{uuid.uuid4().hex}"
        try:
            tmp.write_bytes(payload)
            try:
                os.link(tmp, target)
                return True
            except FileExistsError:
                return False
            except OSError as exc:
                if exc.errno not in _LINK_UNSUPPORTED_ERRNOS:
                    raise
                try:
                    fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                except FileExistsError:
                    return False
                try:
                    os.write(fd, payload)
                finally:
                    os.close(fd)
                return True
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _read_lock_meta(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _is_lockfile_stale(self, path: Path, st: os.stat_result, meta: dict[str, Any] | None) -> bool:
        if (time.time() - st.st_mtime) >= self.lock_stale_s:
            return True
        local_host = socket.gethostname().replace("/", "_")
        if (
            meta is not None
            and meta.get("host") == local_host
            and isinstance(meta.get("pid"), int)
            and not _pid_is_alive(meta["pid"])
        ):
            return True
        return False

    def _try_break_stale_lockfile(self) -> bool:
        """Fenced reclamation of an abandoned `.cache.lock.excl` without risking a live owner's lock."""
        try:
            st = self._excl_lock_path.stat()
        except FileNotFoundError:
            return True
        except OSError:
            return False

        meta = self._read_lock_meta(self._excl_lock_path)
        if not self._is_lockfile_stale(self._excl_lock_path, st, meta):
            return False

        inspected_ino = st.st_ino
        inspected_token = meta.get("token") if meta is not None and isinstance(meta.get("token"), str) else None
        if inspected_token is not None and _SAFE_TOKEN_RE.match(inspected_token):
            reclaim_key = f"tok_{inspected_token}"
        else:
            reclaim_key = f"ino_{st.st_ino}_{st.st_ctime_ns}"

        fence_path = self.root / f".cache.lock.reclaim.{reclaim_key}"
        fence_token = uuid.uuid4().hex
        fence_payload = json.dumps(
            {
                "host": socket.gethostname().replace("/", "_"),
                "pid": os.getpid(),
                "token": fence_token,
            }
        ).encode("utf-8")

        fence_acquired = False
        tmp_fence = self.root / f".cache.lock.tmp.{fence_token}"
        try:
            tmp_fence.write_bytes(fence_payload)
            with _defer_sigterm():
                try:
                    os.link(tmp_fence, fence_path)
                    fence_acquired = True
                except FileExistsError:
                    pass
                except OSError as exc:
                    if exc.errno in _LINK_UNSUPPORTED_ERRNOS:
                        try:
                            fd = os.open(str(fence_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                        except FileExistsError:
                            pass
                        else:
                            fence_acquired = True
                            try:
                                os.write(fd, fence_payload)
                            finally:
                                os.close(fd)
                    else:
                        raise
            tmp_fence.unlink(missing_ok=True)

            if not fence_acquired:
                # Another waiter is reclaiming this exact victim; clean up the fence only if abandoned.
                try:
                    fst = fence_path.stat()
                except OSError:
                    return False
                fmeta = self._read_lock_meta(fence_path)
                if self._is_lockfile_stale(fence_path, fst, fmeta):
                    stale_fence = self.root / f".cache.lock.stale.{uuid.uuid4().hex}"
                    try:
                        os.rename(fence_path, stale_fence)
                    except OSError:
                        pass
                    else:
                        stale_fence.unlink(missing_ok=True)
                return False

            # Re-verify the lockfile is still the exact stale instance we inspected before renaming.
            try:
                st2 = self._excl_lock_path.stat()
            except FileNotFoundError:
                return True
            except OSError:
                return False
            meta2 = self._read_lock_meta(self._excl_lock_path)
            token2 = meta2.get("token") if meta2 is not None and isinstance(meta2.get("token"), str) else None
            if st2.st_ino != inspected_ino or token2 != inspected_token:
                return False

            reclaim_path = self.root / f".cache.lock.stale.{uuid.uuid4().hex}"
            try:
                os.rename(self._excl_lock_path, reclaim_path)
            except FileNotFoundError:
                return True
            except OSError:
                return False
            reclaim_path.unlink(missing_ok=True)
            return True
        finally:
            tmp_fence.unlink(missing_ok=True)
            if fence_acquired:
                self._release_owned_file(fence_path, fence_token)

    def _release_owned_file(self, path: Path, token: str) -> None:
        meta = self._read_lock_meta(path)
        if meta is not None and meta.get("token") == token:
            path.unlink(missing_ok=True)

    @contextlib.contextmanager
    def _locked_lockfile(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        payload = json.dumps(
            {
                "host": socket.gethostname().replace("/", "_"),
                "pid": os.getpid(),
                "token": token,
            }
        ).encode("utf-8")

        deadline = time.monotonic() + self.lock_timeout_s
        backoff = 0.005
        acquired = False
        lock_ino: int | None = None
        tmp_lock = self.root / f".cache.lock.tmp.{token}"
        stop_beat = threading.Event()
        beat_thread: threading.Thread | None = None
        beat_interval = max(0.05, self.lock_stale_s / 3.0)

        def _beat_lock() -> None:
            while not stop_beat.wait(beat_interval):
                try:
                    st = self._excl_lock_path.stat()
                    if lock_ino is not None and st.st_ino != lock_ino:
                        break
                    now = time.time()
                    os.utime(self._excl_lock_path, (now, now))
                except OSError:
                    break

        try:
            tmp_lock.write_bytes(payload)
            while True:
                with _defer_sigterm():
                    try:
                        os.link(tmp_lock, self._excl_lock_path)
                        acquired = True
                    except FileExistsError:
                        pass
                    except OSError as exc:
                        if exc.errno in _LINK_UNSUPPORTED_ERRNOS:
                            try:
                                fd = os.open(
                                    str(self._excl_lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644
                                )
                            except FileExistsError:
                                pass
                            else:
                                acquired = True
                                try:
                                    os.write(fd, payload)
                                finally:
                                    os.close(fd)
                        else:
                            raise
                if acquired:
                    try:
                        lock_ino = self._excl_lock_path.stat().st_ino
                    except OSError:
                        lock_ino = None
                    tmp_lock.unlink(missing_ok=True)
                    break
                if self._try_break_stale_lockfile():
                    continue
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Timed out waiting for cache lockfile {self._excl_lock_path} after {self.lock_timeout_s:.1f}s"
                    )
                time.sleep(backoff)
                backoff = min(backoff * 1.5, 0.2)

            beat_thread = threading.Thread(target=_beat_lock, name="praxic-cache-lock-heartbeat", daemon=True)
            beat_thread.start()
            yield
        finally:
            stop_beat.set()
            if beat_thread is not None:
                beat_thread.join(timeout=1.0)
            tmp_lock.unlink(missing_ok=True)
            if acquired:
                with _defer_sigterm():
                    self._release_owned_file(self._excl_lock_path, token)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        with self._thread_lock:
            if self._lock_depth > 0:
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
                return
            with self._locked_across_processes():
                self._lock_depth = 1
                try:
                    yield
                finally:
                    self._lock_depth = 0

    @contextlib.contextmanager
    def _locked_across_processes(self) -> Iterator[None]:
        if self.lock_mode == LockMode.NONE:
            yield
            return
        if self.lock_mode == LockMode.LOCKFILE:
            with self._locked_lockfile():
                yield
            return

        self.root.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+", encoding="utf-8") as lock_fp:
            try:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
            except OSError as exc:
                if exc.errno in _FLOCK_UNSUPPORTED_ERRNOS:
                    # Fallback transparently on filesystems without flock support (e.g. Lustre without -o flock).
                    with self._locked_lockfile():
                        yield
                    return
                raise
            try:
                yield
            finally:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)

    def lease(self) -> CacheLease:
        """Create a cross-process flock lease protecting artifacts used during an active run."""
        return CacheLease(self)

    def hash_file(self, path: str | os.PathLike[str]) -> str:
        """Hash a file with BLAKE3, memoized by `(path, inode, size, mtime_ns, ctime_ns)`."""
        return self._hash_with_signature(path)[0]

    def _hash_with_signature(self, path: str | os.PathLike[str]) -> tuple[str, FileSignature]:
        """Bind the digest to the signature used for subsequent drift checks."""
        sig = file_signature(path)
        with self._memo_lock:
            cached = self._stat_hash_memo.get(sig)
            if cached is not None:
                self._stat_hash_memo.move_to_end(sig)
        if cached is not None:
            return cached, sig
        digest = blake3_file(sig[0])  # outside the lock: two threads may hash one file, both get the same digest
        if file_signature(path) != sig:
            raise RuntimeError(f"File '{path}' changed while hashing")
        with self._memo_lock:
            self._stat_hash_memo[sig] = digest
            self._stat_hash_memo.move_to_end(sig)
            while len(self._stat_hash_memo) > _STAT_HASH_MEMO_MAX:
                self._stat_hash_memo.popitem(last=False)
        return digest, sig

    def raw_file(self, path: str | os.PathLike[str], *, name: str = "file") -> Artifact:
        """Record a file's content ID. A stage refuses the handle if the bytes have changed."""
        return self._raw_file(path, name)[0]

    def _raw_file(self, path: str | os.PathLike[str], name: str) -> tuple[Artifact, FileSignature]:
        digest, sig = self._hash_with_signature(path)
        return Artifact(
            path=Path(sig[0]),
            content_id=digest,
            name=name,
            stage="input",
            request_key=None,
            cached=True,
            size_bytes=sig[2],
        ), sig

    def run(
        self,
        executable: Stage | str | os.PathLike[str],
        *,
        inputs: Mapping[str, InputValue] | None = None,
        settings: Mapping[str, Any] | None = None,
        outputs: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
        threads: int | None = None,
        cpu_limit: int | None = None,
        mode: CacheMode | str | bool | None = None,
        repeats: int = 1,
        warmup: int = 0,
        require_cached: bool = False,
    ) -> Artifact | dict[str, Artifact]:
        """Run one cached stage. Pass a Stage or a program taking named long options.

        With a program, each key becomes a literal `--key` option. Inputs are
        files, settings are scalar values, and outputs map names to extensions
        (default `{"out": ".bin"}`). Use Stage.from_cli for positional paths,
        script dependencies, versioning or other argument conventions.
        """
        from ._local import run_cached
        from .stages import Stage

        if isinstance(executable, Stage):
            if outputs is not None:
                raise ValueError("A Stage already declares its outputs")
            stage = executable
        else:
            keys = [*(inputs or {}), *(settings or {}), *({"out": ".bin"} if outputs is None else outputs)]
            if any(not isinstance(k, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", k) for k in keys):
                raise ValueError("Use simple long option names or pass an explicit Stage")
            if len(set(keys)) != len(keys):
                raise ValueError("Input, setting and output option names must be distinct")
            stage = Stage.from_cli(
                Path(executable).name,
                binary=executable,
                input_flags={k: f"--{k}" for k in inputs or {}},
                setting_flags={k: f"--{k}" for k in settings or {}},
                output_specs=outputs,
            )
        return run_cached(
            self, stage, inputs=inputs or {}, settings=settings, env=env, threads=threads,
            mode=mode, repeats=repeats, warmup=warmup, require_cached=require_cached, cpu_limit=cpu_limit,
        )

    def make_temp_path(self, suffix: str = "") -> Path:
        """Allocate a collision-free temporary staging path inside `<root>/tmp`."""
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        host = socket.gethostname().replace("/", "_")
        return self.tmp_dir / f"{host}_{os.getpid()}_{uuid.uuid4().hex}{suffix}"

    def make_temp_dir(self, suffix: str = "") -> Path:
        """Create a runner-owned staging directory inside `<root>/tmp` for one stage execution."""
        path = self.make_temp_path(suffix)
        path.mkdir(parents=True, exist_ok=False)
        return path

    def make_ephemeral_path(self, suffix: str = "") -> Path:
        """Allocate an untracked output path inside `<root>/ephemeral` (for `use_cache=False`)."""
        self.ephemeral_dir.mkdir(parents=True, exist_ok=True)
        host = socket.gethostname().replace("/", "_")
        return self.ephemeral_dir / f"{host}_{os.getpid()}_{uuid.uuid4().hex}{suffix}"

    def make_ephemeral_dir(self, suffix: str = "") -> Path:
        """Create a per-execution directory inside `<root>/ephemeral` (for `use_cache=False`)."""
        path = self.make_ephemeral_path(suffix)
        path.mkdir(parents=True, exist_ok=False)
        return path

    @classmethod
    def compute_request_key(
        cls,
        stage_name: str,
        code_hash: str,
        inputs: dict[str, Any],
        settings: dict[str, Any],
        output_specs: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
        *,
        normalize_settings: bool = False,
    ) -> str:
        """Compute the BLAKE3 request key for a stage invocation.

        Set `normalize_settings=True` only when executing with integral floats
        converted to integers. Ambiguous v2 keys get a new key even for integers.
        """
        if normalize_settings:
            settings = normalize_integral_floats(settings)
        spellings = setting_text(settings)
        payload: dict[str, Any] = {
            "v": 3 if spellings else 2,
            "stage": stage_name,
            "code_hash": code_hash,
            "inputs": inputs,
            "settings": settings,
            "output_specs": dict(output_specs) if output_specs is not None else {"out": cls.default_extension},
        }
        if spellings:
            payload["setting_text"] = spellings
        if env:
            payload["env"] = dict(env)
        return blake3_json(payload)

    def _request_path(self, request_key: str) -> Path:
        if not isinstance(request_key, str) or not _REQUEST_NAME_RE.fullmatch(f"{request_key}.json"):
            raise ValueError(f"Invalid request key: {request_key!r}")
        return self.requests_dir / f"{request_key}.json"

    def _object_path(self, content_id: str, ext: str) -> Path:
        _validate_ext(ext)
        if not _validate_hex64(content_id):
            raise ValueError(f"Invalid content_id: {content_id!r}")
        return self.objects_dir / f"{content_id}{ext}"

    @staticmethod
    def _touch(path: Path) -> None:
        try:
            now = time.time()
            os.utime(path, (now, now))
        except OSError:
            pass

    def _active_leases_unlocked(self) -> tuple[set[str], set[tuple[str, int]], bool]:
        """Inspect `<root>/leases` and collect pinned objects plus `(host, pid)` of live leases.

        Returns `(leased_names, live_owners, all_readable)`. If any live lease cannot be parsed,
        `all_readable` is False so callers can conservatively skip eviction and remote cleanup.
        """
        leased: set[str] = set()
        live_owners: set[tuple[str, int]] = set()
        all_readable = True
        if not self.leases_dir.is_dir():
            return leased, live_owners, all_readable
        local_host = socket.gethostname().replace("/", "_")
        now = time.time()

        def _record_live(data: Any, lease_path: Path) -> None:
            nonlocal all_readable
            if isinstance(data, dict) and isinstance(data.get("host"), str):
                for item in data.get("objects") or ():  # leases written before pin logs
                    if isinstance(item, str):
                        leased.add(item)
                leased.update(read_pin_log(lease_path.with_suffix(".pins")))
                if isinstance(data.get("pid"), int):
                    live_owners.add((data["host"], data["pid"]))
            else:
                all_readable = False

        for lease_path in list(self.leases_dir.glob("*.lease")):
            if not _OWNED_ENTRY_RE.fullmatch(lease_path.stem) or not _is_regular_file(lease_path):
                continue
            try:
                fp = open(lease_path, "r+", encoding="utf-8")
            except OSError:
                continue
            try:
                data: Any = None
                try:
                    fp.seek(0)
                    data = json.load(fp)
                except (OSError, ValueError):
                    data = None

                lease_mode = data.get("mode", "flock") if isinstance(data, dict) else "flock"
                if self.lock_mode == LockMode.FLOCK and lease_mode == "flock":
                    try:
                        # If we can acquire LOCK_EX non-blockingly, the owning process is gone -> stale lease.
                        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        # Live flock lease held by an active process.
                        _record_live(data, lease_path)
                        continue
                    except OSError as exc:
                        if exc.errno in _FLOCK_UNSUPPORTED_ERRNOS:
                            lease_mode = "lockfile"
                        else:
                            all_readable = False
                            continue
                    else:
                        # Stale lease from a crashed process -> remove it.
                        lease_path.with_suffix(".pins").unlink(missing_ok=True)
                        lease_path.unlink(missing_ok=True)
                        fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
                        continue

                if self.lock_mode != LockMode.FLOCK or lease_mode != "flock":
                    # Lockfile / non-flock lease: live if same-host PID is alive or file is younger than lock_stale_s.
                    try:
                        st = lease_path.stat()
                    except OSError:
                        continue
                    is_live = False
                    if isinstance(data, dict) and data.get("host") == local_host and isinstance(data.get("pid"), int):
                        is_live = _pid_is_alive(data["pid"])
                    elif (now - st.st_mtime) < self.lock_stale_s:
                        is_live = True

                    if is_live:
                        _record_live(data, lease_path)
                    else:
                        lease_path.with_suffix(".pins").unlink(missing_ok=True)
                        lease_path.unlink(missing_ok=True)
            finally:
                fp.close()
        return leased, live_owners, all_readable

    def _active_leased_objects(self) -> tuple[set[str], bool]:
        leased, _, all_readable = self._active_leases_unlocked()
        return leased, all_readable

    # ------------------------------------------------------------------ pool mode

    def enter_pool(self, run_id: str, wid: str) -> None:
        """Switch this cache object to lock-free pool access for worker `wid` of pool `run_id`.

        Lookups and publishes then take no lock and touch nothing; used objects go to
        `pools/<run_id>/pins/<wid>.log`. Eviction is refused while the pool is live (see
        `pool.py`, which registers it under the lock), so `max_bytes` is turned off."""
        if self.max_bytes is not None:
            self.max_bytes = None
        log = self.pools_dir / run_id / "pins" / f"{wid}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        self._pool = _PoolMode(run_id=run_id, wid=wid, pin_log=log)

    def register_pool(self, run_id: str, *, worker: str | None = None) -> Path:
        """Mark pool `run_id` live (`pools/<run_id>/live`) and, with `worker`, write that worker's
        first heartbeat, both under the cache lock: a `cache clean` or LRU eviction that holds the
        lock either finishes before the pool exists or sees it. Returns the pool directory."""
        pool = self.pools_dir / run_id
        with self._locked():
            (pool / "workers").mkdir(parents=True, exist_ok=True)
            live = pool / "live"
            if not live.exists():
                live.write_text(f"{time.time():.3f}\n", encoding="utf-8")
            if worker is not None:
                hb = pool / "workers" / f"{worker}.hb"
                hb.write_text(f"{time.time():.3f}\n", encoding="utf-8")
        return pool

    @property
    def pool_mode(self) -> bool:
        return self._pool is not None

    def _pool_pin(self, names: Iterable[str]) -> None:
        pool = self._pool
        if pool is None:
            return
        with pool.lock:
            new = [n for n in dict.fromkeys(names) if n not in pool.names]
            if not new:
                return
            pool.names.update(new)
            stamp = f"{time.time():.3f}"
            _append_line(pool.pin_log, "".join(f"{stamp} {n}\n" for n in new))

    def live_pools_unlocked(self, *, stale_s: float = POOL_STALE_S) -> list[str]:
        """Run ids of pools that block eviction: a `live` marker and a worker heartbeat (or the
        marker itself, before any worker wrote one) younger than `stale_s`."""
        out: list[str] = []
        if not self.pools_dir.is_dir():
            return out
        now = time.time()
        for pool in sorted(self.pools_dir.iterdir()):
            live = pool / "live"
            try:
                live_mtime = live.stat().st_mtime
            except OSError:
                continue
            if (pool / "control" / "complete").exists():
                continue
            beats = []
            workers = pool / "workers"
            if workers.is_dir():
                for hb in workers.glob("*.hb"):
                    try:
                        beats.append(hb.stat().st_mtime)
                    except OSError:
                        continue
            newest = max(beats) if beats else live_mtime
            if now - newest < stale_s:
                out.append(pool.name)
        return out

    def _pin_times_unlocked(self) -> dict[str, float]:
        """Latest use time per object from every pin log (leases and pool workers)."""
        times: dict[str, float] = {}
        logs: list[Path] = []
        if self.leases_dir.is_dir():
            logs.extend(self.leases_dir.glob("*.pins"))
        if self.pools_dir.is_dir():
            logs.extend(self.pools_dir.glob("*/pins/*.log"))
        for log in logs:
            for name, t in read_pin_log(log).items():
                if t > times.get(name, -1.0):
                    times[name] = t
        return times

    # ------------------------------------------------------------------ history

    def record_history(self, stage_name: str, row: Mapping[str, Any]) -> None:
        """Append one execution's peak memory / wall time to `stats/memory/<stage>.jsonl`."""
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stage_name).strip("._") or "stage"
        path = self.stats_dir / "memory" / f"{safe}.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _append_line(path, json.dumps(dict(row), sort_keys=True) + "\n")
        except OSError:
            pass

    def stage_history(self, stage_name: str, *, limit: int = 200) -> list[dict[str, Any]]:
        """The last `limit` history rows of a stage (partial or corrupt lines skipped)."""
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stage_name).strip("._") or "stage"
        path = self.stats_dir / "memory" / f"{safe}.jsonl"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return []
        memo = self._history_memo.get(stage_name)
        if memo is not None and memo[0] == mtime:
            return list(memo[1])
        rows: list[dict[str, Any]] = []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
        except OSError:
            return []
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                rows.append(row)
        self._history_memo[stage_name] = (mtime, rows)
        return list(rows)

    # ------------------------------------------------------------------ lookup / publish

    def lookup(
        self,
        request_key: str,
        *,
        expected_outputs: Mapping[str, str] | None = None,
        lease: CacheLease | None = None,
    ) -> dict[str, Artifact] | None:
        """Look up a cached request. Validates metadata shape, expected outputs, size, and optional digest.

        In pool mode (`enter_pool`) the lookup takes no lock and touches nothing."""
        if self._pool is not None:
            return self._lookup(request_key, expected_outputs, lock_free=True)
        return self._lookup(request_key, expected_outputs, lease=lease)

    def probe(
        self, request_key: str, *, expected_outputs: Mapping[str, str] | None = None,
    ) -> dict[str, Artifact] | None:
        """Check for a hit without changing cache metadata, pinning files, or discarding entries."""
        try:
            return self._lookup(request_key, expected_outputs, read_only=True)
        except (OSError, UnicodeError):
            # An unpinned object can disappear while a count is in progress.
            return None

    def _move_request_aside(self, req_path: Path, ino: int | None) -> None:
        """Idempotently move a stale request record out of the way (pool mode, no lock): only the
        record that was read (same inode), so a fresh one published meanwhile stays."""
        try:
            if ino is not None and req_path.stat().st_ino != ino:
                return
            os.rename(req_path, req_path.with_name(f"{req_path.name}.stale-{uuid.uuid4().hex[:12]}"))
        except OSError:
            pass

    def _lookup(
        self,
        request_key: str,
        expected_outputs: Mapping[str, str] | None,
        *,
        lease: CacheLease | None = None,
        read_only: bool = False,
        lock_free: bool = False,
    ) -> dict[str, Artifact] | None:
        req_ino: int | None = None
        req_path = self._request_path(request_key)

        def discard(*paths: Path) -> None:
            if read_only:
                return
            if lock_free:  # never delete under other workers' feet: move the record aside
                self._move_request_aside(req_path, req_ino)
                return
            for path in paths:
                path.unlink(missing_ok=True)

        with contextlib.nullcontext() if (read_only or lock_free) else self._locked():
            try:
                req_ino = req_path.stat().st_ino
            except OSError:
                return None

            try:
                record = json.loads(req_path.read_text(encoding="utf-8"))
            except OSError:  # unreadable right now (gone, permissions, I/O): a miss, keep the record
                return None
            except ValueError:  # JSONDecodeError or UnicodeDecodeError: a damaged record
                discard(req_path)
                return None

            if not _matches_request(record, request_key):
                discard(req_path)
                return None

            outputs_meta = record.get("outputs")
            if not isinstance(outputs_meta, dict) or not outputs_meta:
                discard(req_path)
                return None

            if expected_outputs is not None and set(outputs_meta.keys()) != set(expected_outputs.keys()):
                return None

            info = record.get("info")
            execution = record.get("execution")
            if not isinstance(info, dict):
                info = {}
            if not isinstance(execution, dict):
                execution = {}
            stage_name = str(record.get("stage", ""))

            artifacts: dict[str, Artifact] = {}
            leased_names: list[str] = []

            for out_name, meta in outputs_meta.items():
                if not isinstance(out_name, str) or not isinstance(meta, dict):
                    discard(req_path)
                    return None
                content_id = meta.get("content_id")
                ext = meta.get("ext")
                recorded_size = meta.get("size_bytes")
                if not _validate_hex64(content_id) or not isinstance(ext, str):
                    discard(req_path)
                    return None
                try:
                    _validate_ext(ext)
                except ValueError:
                    discard(req_path)
                    return None
                if expected_outputs is not None and expected_outputs.get(out_name) != ext:
                    return None
                if not isinstance(recorded_size, int) or isinstance(recorded_size, bool) or recorded_size < 0:
                    discard(req_path)
                    return None

                obj_path = self._object_path(content_id, ext)
                try:
                    actual_size = obj_path.stat().st_size
                except OSError:
                    discard(req_path)
                    return None
                if actual_size != recorded_size:
                    # Truncated or damaged cached object -> purge both object and stale request.
                    discard(obj_path, req_path)
                    return None

                if self.verify_hashes:
                    if blake3_file(obj_path) != content_id:
                        discard(obj_path, req_path)
                        return None

                leased_names.append(obj_path.name)
                artifacts[out_name] = Artifact(
                    path=obj_path,
                    content_id=content_id,
                    name=out_name,
                    stage=stage_name,
                    request_key=request_key,
                    cached=True,
                    size_bytes=actual_size,
                    info=info,
                    execution=execution,
                    ext=ext,
                )

            if lock_free:
                self._pool_pin(leased_names)
                return artifacts

            if lease is not None:
                lease.pin(leased_names, _locked=True)

            if not read_only:
                self._touch(req_path)
                for art in artifacts.values():
                    self._touch(art.path)

            return artifacts

    def _publish_object(self, tmp_path: Path, obj_path: Path) -> None:
        """Make `tmp_path` the object `obj_path`: fsync, close, read-only, hard link (an existing
        object of the same size is kept), unlink the temp file. Falls back to `os.replace` where
        hard links are unsupported, or to replace a damaged object of another size."""
        fd = os.open(str(tmp_path), os.O_RDONLY)
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)
        try:
            os.chmod(tmp_path, 0o444)
        except OSError:
            pass
        try:
            _retry_fs_op(os.link, tmp_path, obj_path)
        except FileExistsError:
            # Same name = same content: keep the first writer's object. A different size means
            # the existing object is damaged; with `verify_hashes` its bytes are checked as well.
            try:
                same = obj_path.stat().st_size == tmp_path.stat().st_size
                if same and self.verify_hashes:
                    same = blake3_file(obj_path) == obj_path.name.split(".", 1)[0]
            except OSError:
                same = False
            if not same:
                _retry_fs_op(os.replace, tmp_path, obj_path)
        except OSError as exc:
            if exc.errno not in _LINK_UNSUPPORTED_ERRNOS:
                raise
            _retry_fs_op(os.replace, tmp_path, obj_path)
        tmp_path.unlink(missing_ok=True)

    def _publish_record(self, request_key: str, record: Mapping[str, Any]) -> None:
        dst = self._request_path(request_key)
        req_tmp = dst.parent / f".{request_key}.{uuid.uuid4().hex}.tmp"
        fd = os.open(str(req_tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            try:
                _write_all(fd, (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8"))
                try:
                    os.fsync(fd)
                except OSError:
                    pass
            finally:
                os.close(fd)
            _retry_fs_op(os.replace, req_tmp, dst)
        except BaseException:
            req_tmp.unlink(missing_ok=True)
            raise

    def store(
        self,
        *,
        request_key: str,
        stage_name: str,
        code_hash: str,
        inputs_spec: dict[str, Any],
        settings: dict[str, Any],
        temp_outputs: dict[str, tuple[Path, str]],
        info: dict[str, Any],
        execution: dict[str, Any],
        lease: CacheLease | None = None,
        history: Mapping[str, Any] | None = None,
    ) -> dict[str, Artifact]:
        """Atomically publish stage outputs, pin them in `lease`, and enforce the LRU cap.

        Pool mode publishes without the lock (the protocol is safe without it) and never evicts.
        `history` (e.g. `{"in_bytes": ...}`) adds a row to the stage's memory/time history."""
        self._request_path(request_key)  # Validate the key before moving any outputs.
        # Hash outputs before acquiring the cache lock so slow disk reads don't stall other processes.
        hashed_outputs: dict[str, tuple[Path, str, str]] = {}
        for out_name, (tmp_path, ext) in temp_outputs.items():
            _validate_ext(ext)
            if not tmp_path.is_file():
                raise RuntimeError(f"Stage '{stage_name}' did not produce expected output '{out_name}' at {tmp_path}")
            content_id = blake3_file(tmp_path)
            hashed_outputs[out_name] = (tmp_path, ext, content_id)

        pooled = self._pool is not None
        with contextlib.nullcontext() if pooled else self._locked():
            outputs_meta: dict[str, dict[str, Any]] = {}
            artifacts: dict[str, Artifact] = {}
            newly_stored_names: set[str] = set()
            quota_plan = None
            if not pooled and self.max_bytes is not None:
                quota_plan = self._quota_plan_unlocked(
                    {self._object_path(cid, ext).name for _, ext, cid in hashed_outputs.values()}
                )

            for out_name, (tmp_path, ext, content_id) in hashed_outputs.items():
                obj_path = self._object_path(content_id, ext)
                newly_stored_names.add(obj_path.name)
                self._publish_object(tmp_path, obj_path)
                if not pooled:
                    self._touch(obj_path)
                size_bytes = obj_path.stat().st_size
                outputs_meta[out_name] = {
                    "content_id": content_id,
                    "ext": ext,
                    "size_bytes": size_bytes,
                }
                artifacts[out_name] = Artifact(
                    path=obj_path,
                    content_id=content_id,
                    name=out_name,
                    stage=stage_name,
                    request_key=request_key,
                    cached=False,
                    size_bytes=size_bytes,
                    info=info,
                    execution=execution,
                    ext=ext,
                )

            if pooled:
                self._pool_pin(newly_stored_names)
            elif lease is not None:
                lease.pin(newly_stored_names, _locked=True)

            record = {
                "v": 2,
                "request_key": request_key,
                "stage": stage_name,
                "code_hash": code_hash,
                "inputs": inputs_spec,
                "settings": settings,
                "outputs": outputs_meta,
                "info": info,
                "execution": {
                    **execution,
                    "stored_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                },
            }
            self._publish_record(request_key, record)

            if not pooled and self.max_bytes is not None:
                self._enforce_quota_unlocked(quota_plan, max_bytes=self.max_bytes, stored_names=newly_stored_names)

        if history is not None:
            rss_kb = execution.get("max_rss_kb")
            env = execution.get("environment")
            placement = env.get("placement") if isinstance(env, dict) else None
            peak = placement.get("peak_rss_bytes") if isinstance(placement, dict) else None
            if isinstance(peak, int) and peak > 0:
                rss_kb = max(int(rss_kb or 0), peak // 1024)
            row = {"rss_kb": rss_kb, "wall_s": execution.get("wall_time_s"), **dict(history)}
            if isinstance(rss_kb, (int, float)) or isinstance(row.get("wall_s"), (int, float)):
                self.record_history(stage_name, row)
        return artifacts

    # ------------------------------------------------------------------ quota

    def _object_bytes(self, name: str) -> int:
        """Include shared objects in the estimate in case a saved run drops its link."""
        if not _OBJECT_NAME_RE.match(name):
            return 0
        try:
            st = (self.objects_dir / name).lstat()
        except OSError:
            return 0
        if not stat.S_ISREG(st.st_mode):
            return 0
        return st.st_size

    @contextlib.contextmanager
    def _quota_file(self, flags: int) -> Iterator[int]:
        """Open only a private regular file, even when repairing damaged metadata."""
        parent = os.open(self.stats_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(self._quota_state_path.name, flags | os.O_NOFOLLOW | os.O_NONBLOCK,
                         0o644, dir_fd=parent)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise OSError("Expected an unshared quota file")
                yield fd
            finally:
                os.close(fd)
        finally:
            os.close(parent)

    def _read_quota_state_unlocked(self) -> dict[str, Any] | None:
        """The recorded quota estimate, or None if missing, damaged or from another version."""
        try:
            with self._quota_file(os.O_RDONLY) as fd:
                size = os.fstat(fd).st_size
                if not 0 < size <= 4096:
                    return None
                raw = os.read(fd, size)
                if len(raw) != size:
                    return None
            state = json.loads(raw)
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(state, dict) or type(state.get("v")) is not int or state["v"] != _QUOTA_STATE_VERSION:
            return None
        counts = (state.get("bytes"), state.get("objects"), state.get("stores"))
        sig = state.get("dir")
        scanned_at = state.get("scanned_at")
        if not (
            all(type(n) is int and n >= 0 for n in counts)
            and isinstance(sig, list) and len(sig) == 4 and all(type(n) is int for n in sig)
            and type(scanned_at) in (int, float) and 0 <= scanned_at <= 2**63
        ):
            return None
        return state

    def _write_quota_state_unlocked(self, *, total: int, objects: int, stores: int, scanned_at: float) -> None:
        """Record the estimate with the current signature of `objects/`. Best effort: a missing,
        stale or damaged record only makes the next store scan."""
        sig = _dir_signature(self.objects_dir)
        if sig is None:
            return
        payload = json.dumps(
            {"v": _QUOTA_STATE_VERSION, "bytes": total, "objects": objects, "stores": stores,
             "scanned_at": scanned_at, "dir": sig},
            sort_keys=True,
        ).encode("utf-8")
        try:
            self.stats_dir.mkdir(exist_ok=True)
            with self._quota_file(os.O_WRONLY | os.O_CREAT) as fd:
                # The cache lock serializes writers. An interrupted write leaves invalid JSON.
                os.ftruncate(fd, 0)
                _write_all(fd, payload)
        except OSError:
            pass  # The estimate is optional. Missing or stale state forces a scan.

    def _quota_plan_unlocked(self, names: set[str]) -> tuple[dict[str, Any], dict[str, int]] | None:
        """Before a store publishes `names`: the estimate it may extend and the bytes those names
        count for now, or None when the store has to scan."""
        if self.lock_mode == LockMode.NONE:
            return None  # nothing keeps another writer from interleaving with the estimate
        state = self._read_quota_state_unlocked()
        if state is None or state["dir"] != _dir_signature(self.objects_dir):
            return None  # first use, damaged, or `objects/` changed without updating the estimate
        max_bytes = self.max_bytes
        if max_bytes is None or state["bytes"] > max_bytes - max_bytes // _QUOTA_HEADROOM_DIVISOR:
            return None  # a cache kept full scans anyway
        if self.live_pools_unlocked():
            return None  # pool workers publish without the lock
        return state, {name: self._object_bytes(name) for name in names}

    def _enforce_quota_unlocked(
        self,
        plan: tuple[dict[str, Any], dict[str, int]] | None,
        *,
        max_bytes: int,
        stored_names: set[str],
    ) -> int:
        """After a store: extend the estimate while it is trustworthy and comfortably below
        `max_bytes`, otherwise scan `objects/` and evict exactly as `_evict_lru_unlocked` does.

        Growth is counted from each object's own size before and after publication, so an object
        that already existed adds nothing and a shrinking one is never subtracted (the estimate
        can only run high). A periodic scan reconciles other writers' changes after
        `_QUOTA_RECONCILE_S` seconds or
        `max(_QUOTA_MIN_STORES_PER_SCAN, objects // 4)` stores, whichever comes first."""
        if plan is not None and not self.live_pools_unlocked():
            state, before = plan
            added_bytes = added_objects = 0
            for name in stored_names:
                was, now = before.get(name, 0), self._object_bytes(name)
                added_bytes += max(0, now - was)
                added_objects += bool(now and not was)
            total = state["bytes"] + added_bytes
            stores = state["stores"] + 1
            age = time.time() - state["scanned_at"]
            if (
                total <= max_bytes - max_bytes // _QUOTA_HEADROOM_DIVISOR
                and stores <= max(_QUOTA_MIN_STORES_PER_SCAN, state["objects"] // 4)
                and 0 <= age < _QUOTA_RECONCILE_S
            ):
                self._write_quota_state_unlocked(
                    total=total, objects=state["objects"] + added_objects, stores=stores,
                    scanned_at=state["scanned_at"],
                )
                return 0
        return self._evict_lru_unlocked(max_bytes=max_bytes, extra_protected_names=stored_names)

    def _evict_lru_unlocked(
        self,
        *,
        max_bytes: int,
        extra_protected_names: Iterable[str] = (),
    ) -> int:
        """Scan `objects/`, record the quota estimate, and evict LRU unleased objects above `max_bytes`."""
        if max_bytes < 0:
            raise ValueError(f"max_bytes must be non-negative, got {max_bytes}")
        if self.live_pools_unlocked():
            return 0  # a live pool reads objects without the lock: never evict under it
        scanned_at = time.time()
        found: list[tuple[float, int, str, Path]] = []
        total_bytes = shared_bytes = shared_objects = 0
        record = self.lock_mode != LockMode.NONE
        for p in self.objects_dir.iterdir():
            if not _OBJECT_NAME_RE.match(p.name):
                continue  # not an object the cache wrote: never evicted
            try:
                st = p.lstat()
            except OSError:
                record = False
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            # Hard-linked objects shared with saved runs cost no extra disk to keep in the cache,
            # and unlinking them frees 0 bytes while losing cache hits.
            if st.st_nlink > 1:
                shared_bytes += st.st_size
                shared_objects += 1
                continue
            total_bytes += st.st_size
            found.append((st.st_mtime, st.st_size, p.name, p))

        def remember(evicted: int = 0) -> None:
            if record:
                self._write_quota_state_unlocked(
                    total=total_bytes + shared_bytes, objects=len(found) + shared_objects - evicted,
                    stores=0, scanned_at=scanned_at,
                )

        if total_bytes <= max_bytes:
            remember()
            return 0

        active_leased, all_readable = self._active_leased_objects()
        if not all_readable:
            remember()
            return 0
        protected = set(extra_protected_names) | active_leased
        used = self._pin_times_unlocked()
        entries = sorted(
            ((max(mtime, used.get(name, 0.0)), size, name, p) for mtime, size, name, p in found),
            key=lambda item: item[0],
        )
        evicted_names: set[str] = set()
        for _, size, obj_name, p in entries:
            if total_bytes <= max_bytes:
                break
            if obj_name in protected:
                continue
            try:
                p.unlink()
            except OSError:
                continue
            total_bytes -= size
            evicted_names.add(obj_name)

        remember(len(evicted_names))
        if evicted_names:
            self._prune_stale_requests_unlocked(evicted_names)

        return len(evicted_names)

    def evict_lru(
        self,
        *,
        max_bytes: int,
        protected_object_names: Iterable[str] = (),
    ) -> int:
        """Evict least-recently-used unleased objects until total bytes <= max_bytes."""
        if max_bytes < 0:
            raise ValueError(f"max_bytes must be non-negative, got {max_bytes}")
        with self._locked():
            return self._evict_lru_unlocked(max_bytes=max_bytes, extra_protected_names=protected_object_names)

    def _request_records(self) -> list[Path]:
        """Request records the cache may delete: regular files named `<request_key>.json`."""
        if not self.requests_dir.is_dir():
            return []
        records = []
        for p in self.requests_dir.iterdir():
            if not _REQUEST_NAME_RE.fullmatch(p.name) or not _is_regular_file(p):
                continue
            if not _validate_hex64(p.stem):
                # Callers can store short keys. Require a matching record before
                # deleting one, since ordinary JSON files have the same names.
                try:
                    record = json.loads(p.read_bytes())
                except (OSError, ValueError):
                    continue
                if not _matches_request(record, p.stem) or "outputs" not in record:
                    continue
            records.append(p)
        return records

    def _prune_stale_requests_unlocked(self, missing_object_names: set[str] | None = None) -> int:
        """Delete request records that are corrupt or point at a missing object. A record that
        cannot be read right now (permissions, I/O error) is kept: it may be fine."""
        removed = 0
        for req_path in self._request_records():
            try:
                record = json.loads(req_path.read_text(encoding="utf-8"))
            except OSError:
                continue
            except ValueError:  # JSONDecodeError or UnicodeDecodeError: damaged record
                req_path.unlink(missing_ok=True)
                removed += 1
                continue

            if not _matches_request(record, req_path.stem):
                req_path.unlink(missing_ok=True)
                removed += 1
                continue

            outputs = record.get("outputs")
            if not isinstance(outputs, dict) or not outputs:
                req_path.unlink(missing_ok=True)
                removed += 1
                continue

            stale = False
            for meta in outputs.values():
                if not isinstance(meta, dict):
                    stale = True
                    break
                cid = meta.get("content_id")
                ext = meta.get("ext")
                if not _validate_hex64(cid) or not isinstance(ext, str):
                    stale = True
                    break
                try:
                    _validate_ext(ext)
                except ValueError:
                    stale = True
                    break
                obj_name = f"{cid}{ext}"
                if missing_object_names is not None:
                    if obj_name in missing_object_names:
                        stale = True
                        break
                elif not (self.objects_dir / obj_name).is_file():
                    stale = True
                    break

            if stale:
                req_path.unlink(missing_ok=True)
                removed += 1
        return removed

    def _clean_owned_dir_unlocked(
        self,
        directory: Path,
        *,
        force: bool = False,
        live_owners: set[tuple[str, int]] | None = None,
        all_readable: bool = True,
        count_files: bool = False,
    ) -> int:
        if not directory.is_dir():
            return 0
        if not force and live_owners is None:
            _, live_owners, all_readable = self._active_leases_unlocked()
        owners = live_owners if live_owners is not None else set()
        local_host = socket.gethostname().replace("/", "_")
        now = time.time()
        removed = 0
        for p in list(directory.iterdir()):
            # Only `<host>_<pid>_<uuid>...` entries from `make_temp_path`/`make_ephemeral_path`;
            # anything else was not written by the cache and is left alone, even with `force`.
            m = _OWNED_ENTRY_RE.match(p.name)
            if m is None or not (p.is_file() or p.is_dir() or p.is_symlink()):
                continue
            if not force:
                owner = (m.group("host"), int(m.group("pid")))
                if owner[0] == local_host and _pid_is_alive(owner[1]):
                    continue
                if owner in owners:
                    continue
                if owner[0] != local_host:
                    if not all_readable:
                        continue
                    try:
                        if now - _entry_latest_mtime(p) < 3600:
                            continue
                    except OSError:
                        continue
            delta = _count_files_in_entry(p) if count_files else 1
            _remove_entry(p)
            removed += delta
        return removed

    def _clean_abandoned_tmp_unlocked(
        self,
        *,
        force: bool = False,
        live_owners: set[tuple[str, int]] | None = None,
        all_readable: bool = True,
    ) -> int:
        removed = self._clean_owned_dir_unlocked(
            self.tmp_dir,
            force=force,
            live_owners=live_owners,
            all_readable=all_readable,
            count_files=False,
        )
        return removed + self._clean_abandoned_request_temps_unlocked()

    def _clean_abandoned_request_temps_unlocked(self) -> int:
        """Remove `requests/.<key>.<uuid>.tmp` files that `_publish_record` left behind when its
        process was killed between writing and renaming. A live publish renames its file within
        moments, so anything an hour old is abandoned, whether or not a pool run is live."""
        now = time.time()
        removed = 0
        for p in self.requests_dir.glob(".*.tmp"):
            if not _REQUEST_TEMP_RE.match(p.name):
                continue
            try:
                if now - p.lstat().st_mtime < 3600:
                    continue
            except OSError:
                continue
            p.unlink(missing_ok=True)
            removed += 1
        # Pool workers rename a damaged record while other processes may still read it.
        for p in self.requests_dir.glob("*.json.stale-*"):
            if re.fullmatch(r"[0-9a-f]{64}\.json\.stale-[0-9a-f]{12}", p.name) and _is_regular_file(p):
                try:
                    if now - p.stat().st_mtime >= 3600:
                        p.unlink()
                        removed += 1
                except FileNotFoundError:
                    pass
        return removed

    def _clean_ephemeral_unlocked(
        self,
        *,
        force: bool = False,
        live_owners: set[tuple[str, int]] | None = None,
        all_readable: bool = True,
    ) -> int:
        return self._clean_owned_dir_unlocked(
            self.ephemeral_dir,
            force=force,
            live_owners=live_owners,
            all_readable=all_readable,
            count_files=True,
        )

    def _clean_stale_lock_helpers_unlocked(self) -> None:
        for pattern in (".cache.lock.tmp.*", ".cache.lock.stale.*", ".cache.lock.reclaim.*"):
            for p in self.root.glob(pattern):
                try:
                    st = p.stat()
                except OSError:
                    continue
                meta = self._read_lock_meta(p)
                if self._is_lockfile_stale(p, st, meta):
                    p.unlink(missing_ok=True)

    def stats(self) -> CacheStats:
        object_count = 0
        object_bytes = 0
        shared_count = 0
        shared_bytes = 0
        for p in self.objects_dir.iterdir():
            if not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            object_count += 1
            object_bytes += st.st_size
            if st.st_nlink > 1:
                shared_count += 1
                shared_bytes += st.st_size

        request_count = 0
        metadata_bytes = 0
        for p in self.requests_dir.glob("*.json"):
            if not p.is_file():
                continue
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            request_count += 1
            metadata_bytes += sz

        temp_count = 0
        if self.tmp_dir.is_dir():
            for _, _, files in os.walk(self.tmp_dir):
                temp_count += len(files)
        ephemeral_count = 0
        ephemeral_bytes = 0
        if self.ephemeral_dir.is_dir():
            for root, _, files in os.walk(self.ephemeral_dir):
                root_path = Path(root)
                for name in files:
                    try:
                        sz = (root_path / name).stat().st_size
                    except OSError:
                        continue
                    ephemeral_count += 1
                    ephemeral_bytes += sz
        return CacheStats(
            root=self.root,
            object_count=object_count,
            request_count=request_count,
            object_bytes=object_bytes,
            metadata_bytes=metadata_bytes,
            temp_count=temp_count,
            max_bytes=self.max_bytes,
            ephemeral_count=ephemeral_count,
            ephemeral_bytes=ephemeral_bytes,
            shared_count=shared_count,
            shared_bytes=shared_bytes,
        )

    def _gc_pools_unlocked(self, live: list[str], *, keep_s: float = 86400.0, abandon_s: float = 7 * 86400.0) -> int:
        """Remove finished pools (complete for `keep_s`, or untouched for `abandon_s`), first
        carrying their pin logs' use times over to the objects' mtimes so LRU keeps them."""
        if not self.pools_dir.is_dir():
            return 0
        now = time.time()
        removed = 0
        for pool in list(self.pools_dir.iterdir()):
            if pool.name in live or pool.name.startswith(".") or pool.is_symlink() or not pool.is_dir():
                continue
            complete = pool / "control" / "complete"
            if not (_is_regular_file(pool / "manifest.json") or _is_regular_file(complete)):
                continue
            try:
                latest = _entry_latest_mtime(pool)
            except OSError:
                continue
            done = complete.exists() and now - complete.stat().st_mtime >= keep_s
            if not (done or now - latest >= abandon_s):
                continue
            for log in pool.glob("pins/*.log"):
                for name, t in read_pin_log(log).items():
                    if not _OBJECT_NAME_RE.match(name):
                        continue
                    obj = self.objects_dir / name
                    try:
                        if obj.stat().st_mtime < t:
                            os.utime(obj, (t, t))
                    except OSError:
                        continue
            shutil.rmtree(pool, ignore_errors=True)
            removed += 1
        return removed

    def clean(self, *, max_bytes: int | None = None, all_entries: bool = False) -> dict[str, int]:
        """Clean abandoned temp/ephemeral files and either wipe unleased entries or trim via LRU.

        While a pool run is live (`pools/<run_id>/live` with a fresh worker heartbeat), objects
        and requests are left alone and other hosts' staging files are kept."""
        if max_bytes is not None and max_bytes < 0:
            raise ValueError(f"max_bytes must be non-negative, got {max_bytes}")
        with self._locked():
            self._clean_stale_lock_helpers_unlocked()
            live_pools = self.live_pools_unlocked()
            removed_pools = self._gc_pools_unlocked(live_pools)
            protected, live_owners, all_readable = self._active_leases_unlocked()
            for stray in self.leases_dir.glob("*.pins"):  # pin logs whose lease is gone
                if _OWNED_ENTRY_RE.fullmatch(stray.stem) and not stray.with_suffix(".lease").exists():
                    try:
                        if time.time() - stray.stat().st_mtime >= self.lock_stale_s:
                            stray.unlink(missing_ok=True)
                    except OSError:
                        pass
            if live_pools:
                all_readable = False  # keeps remote tmp/ephemeral entries and every object
            force = all_entries and not live_pools
            removed_tmp = self._clean_abandoned_tmp_unlocked(
                force=force, live_owners=live_owners, all_readable=all_readable
            )
            removed_ephemeral = self._clean_ephemeral_unlocked(
                force=force, live_owners=live_owners, all_readable=all_readable
            )

            if all_entries:
                removed_objects = 0
                if all_readable:
                    for p in self.objects_dir.iterdir():
                        if _OBJECT_NAME_RE.match(p.name) and _is_regular_file(p) and p.name not in protected:
                            p.unlink(missing_ok=True)
                            removed_objects += 1
                removed_requests = 0 if live_pools else self._prune_stale_requests_unlocked()
                if all_readable and not protected:
                    for p in self._request_records():
                        p.unlink(missing_ok=True)
                        removed_requests += 1
                with self._memo_lock:
                    self._stat_hash_memo.clear()
                return {
                    "removed_objects": removed_objects,
                    "removed_requests": removed_requests,
                    "removed_tmp": removed_tmp,
                    "removed_ephemeral": removed_ephemeral,
                    "removed_pools": removed_pools,
                    "live_pools": len(live_pools),
                }

            removed_objects = 0
            if max_bytes is not None:
                removed_objects = self._evict_lru_unlocked(max_bytes=max_bytes)
            removed_requests = 0 if live_pools else self._prune_stale_requests_unlocked()
            return {
                "removed_objects": removed_objects,
                "removed_requests": removed_requests,
                "removed_tmp": removed_tmp,
                "removed_ephemeral": removed_ephemeral,
                "removed_pools": removed_pools,
                "live_pools": len(live_pools),
            }

    def inspect(self, prefix: str = "") -> list[dict[str, Any]]:
        """List request metadata records whose request_key or output content_id starts with `prefix`."""
        matches: list[dict[str, Any]] = []
        for req_path in sorted(self.requests_dir.glob("*.json")):
            try:
                record = json.loads(req_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not _matches_request(record, req_path.stem):
                continue
            if not prefix:
                matches.append(record)
                continue
            rk = str(record.get("request_key", ""))
            outputs = record.get("outputs")
            out_cids = (
                [str(m.get("content_id", "")) for m in outputs.values() if isinstance(m, dict)]
                if isinstance(outputs, dict)
                else []
            )
            if rk.startswith(prefix) or any(cid.startswith(prefix) for cid in out_cids):
                matches.append(record)
        return matches
