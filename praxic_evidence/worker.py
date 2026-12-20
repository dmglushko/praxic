"""Run one workflow attempt in a short-lived local process that outlives its coordinator.

``launch`` writes a durable ``attempt`` and then starts a worker: the trusted
installed copy of this package, loaded by explicit path into an isolated
interpreter (``-I -B``, fixed environment, ``/`` as working directory, stdio on
``/dev/null``, its own session). The coordinator waits for the worker but does
not own its fate: killing the coordinator, or releasing its study lock, does
not stop the worker, which still records the outcome.

The worker claims the attempt once, by creating and exclusively locking a
per-attempt lock file, and holds that lock until it exits. It then records a
``worker`` (pid and start identity), stages the declared code and input blobs
into a fresh private directory, rechecks the executable digest, runs the
command exactly like ``capture.run`` and records one ``execution`` with the
hashes of the declared output files. It writes no artifacts.

An attempt that is never claimed within ``CLAIM_NS`` of its start can no
longer be claimed, so ``state`` can tell a launch in progress (``pending``)
from one that will never report (``unknown_outcome``). A worker killed
outright leaves no execution and is reported as ``unknown_outcome``; nothing
here resubmits work.
"""

from __future__ import annotations

import errno
import fcntl
import functools
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import suppress

from . import capture
from .records import require
from .store import Error, Store, digest

__all__ = ["CLAIM_NS", "STATUSES", "check_paths", "launch", "state"]

PACKAGE = os.path.dirname(os.path.abspath(__file__))
CLAIM_NS = 60_000_000_000  # a worker must claim its attempt this soon after launch
MAX_PATH_BYTES = 4096
MAX_NAME_BYTES = 255
RESERVED = frozenset(capture.STREAMS)
# ``output_error``: the program exited 0 but a stream or declared output is unusable.
# ``worker_error``: the worker itself failed unexpectedly; the program may have run.
STATUSES = (
    "succeeded",
    "failed",
    "timeout",
    "launch_failed",
    "interrupted",
    "output_error",
    "worker_error",
)

EXIT_RECORDED = 0
EXIT_UNREADABLE = 2  # attempt or request unreadable; nothing recorded
EXIT_CLAIMED = 3  # another worker already claimed this attempt
EXIT_EXPIRED = 4  # the claim window has passed; this attempt can never run

_HEX = re.compile(r"[0-9a-f]{64}")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

# Loads this exact package directory, never one found on ``sys.path``.
_BOOTSTRAP = """\
import importlib, importlib.util, os, sys
package, root, attempt = sys.argv[1:4]
spec = importlib.util.spec_from_file_location(
    "praxic_evidence",
    os.path.join(package, "__init__.py"),
    submodule_search_locations=[package],
)
module = importlib.util.module_from_spec(spec)
sys.modules["praxic_evidence"] = module
spec.loader.exec_module(module)
sys.exit(importlib.import_module("praxic_evidence.worker")._main(root, attempt))
"""


# --- Public API ---------------------------------------------------------------


def check_paths(code, inputs, outputs) -> None:
    """Raise ``Error`` unless all names are distinct, safe, relative logical POSIX paths.

    A name may not be absolute, contain empty, ``.`` or ``..`` components,
    control characters or a reserved stream name, and no name may be a
    directory prefix of another, so every file can be staged or captured.
    """
    seen = set()
    for role, names in (("code", code), ("inputs", inputs), ("outputs", outputs)):
        if not isinstance(names, (list, tuple)):
            raise Error("invalid_argument", f"{role} must be a list of paths")
        for name in names:
            _check_name(role, name)
            if name in seen:
                raise Error("path_collision", f"path listed twice: {name}")
            seen.add(name)
    if len(seen) > capture.MAX_FILES:
        raise Error("invalid_argument", f"more than {capture.MAX_FILES} files")
    for name in seen:
        parts = name.split("/")
        for end in range(1, len(parts)):
            prefix = "/".join(parts[:end])
            if prefix in seen:
                raise Error("path_collision", f"{prefix} is both a file and a directory of {name}")


def launch(store: Store, request: dict, timeout_ms: int | None) -> dict:
    """Record an attempt for a stored request, run it in a worker, and return the attempt.

    Blocks until the worker exits; never retries. ``timeout_ms`` may shorten
    the request's own timeout (the attempt records the effective value). The
    outcome is the ``execution`` citing the attempt, or ``state`` when there is
    none. Invalid requests raise before anything is written.
    """
    request = _stored(store, request)
    _check_request(request)
    if request.get("cuda_devices"):
        from .instruments.cuda import collect

        require(
            set(request["cuda_devices"]) <= set(collect()["visible_uuids"]),
            "CUDA device no longer visible to worker",
            "cuda_placement",
        )
    effective = _timeout(request.get("timeout_ms"), timeout_ms)
    python = sys.executable
    require(
        isinstance(python, str) and os.path.isabs(python),
        "the current interpreter has no absolute path",
        "invalid_runtime",
    )
    started = time.time_ns()
    attempt = store.add(
        "attempt",
        request["study"],
        {
            "request": request["id"],
            "started_ns": started,
            "nonce": secrets.token_hex(16),
            "timeout_ms": effective,
            "claim_by_ns": started + CLAIM_NS,
            "worker": {"python": python, "package": PACKAGE},
        },
        parents=[request["id"]],
    )
    try:
        proc = _spawn(store, attempt["id"])
    except OSError as exc:
        # No worker exists, so recording the failure here cannot race one.
        store.add(
            "execution",
            request["study"],
            _fields(store, request, attempt, "launch_failed", error=f"cannot start worker: {exc}"),
            parents=[request["id"], attempt["id"]],
        )
        return attempt
    proc.wait()
    return attempt


def state(view, attempt: dict) -> str:
    """Return ``pending`` or ``unknown_outcome`` for an attempt without an execution.

    ``pending``: a worker holding the attempt is verifiably alive, or the claim
    window is still open. ``unknown_outcome``: no worker is running it and none
    can claim it any more. Raises ``has_outcome`` if an execution cites the
    attempt, including one recorded after ``view`` was taken. Writes nothing.
    """
    from .graph import View

    key = attempt["id"]
    for row in view.related("execution", key):
        if row.get("attempt") == key:
            raise Error("has_outcome", f"attempt {key} has execution {row['id']}")
    deadline = attempt.get("claim_by_ns")
    require(type(deadline) is int, f"attempt {key} was not launched by a worker", "wrong_kind")
    store = view.store
    held = _held(store, key)
    workers = [w for w in view.related("worker", key) if w.get("attempt") == key]
    if held and (not workers or any(_alive(w) for w in workers)):
        return "pending"
    # The worker is gone or not yet started: look past the view for its records.
    current = View(store)
    for row in current.related("execution", key):
        if row.get("attempt") == key:
            raise Error("has_outcome", f"attempt {key} has execution {row['id']} in a newer view")
    workers = [w for w in current.related("worker", key) if w.get("attempt") == key]
    if not held and not workers and time.time_ns() <= deadline:
        return "pending"  # the worker may still claim it
    return "unknown_outcome"


# --- Coordinator side ---------------------------------------------------------


def _spawn(store, attempt_id):
    return subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            _BOOTSTRAP,
            PACKAGE,
            os.path.abspath(store.root),
            attempt_id,
        ],
        cwd="/",
        env=dict(capture.ENVIRONMENT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )


def _stored(store, request):
    if not isinstance(request, dict) or not isinstance(request.get("id"), str):
        raise Error("invalid_record", "request must be a stored request record")
    record = store.get(request["id"])
    require(record["kind"] == "request", f"record {record['id']} is not a request", "wrong_kind")
    require(
        record == request, f"request differs from stored record {record['id']}", "record_mismatch"
    )
    return record


def _timeout(requested, given):
    for value in (requested, given):
        if value is not None and (type(value) is not int or value <= 0):
            raise Error("invalid_argument", "timeout_ms must be a positive integer or None")
    values = [v for v in (requested, given) if v is not None]
    return min(values) if values else None


def _check_request(request, environment=None):
    """Validate a request; ``environment`` replaces the local CUDA-only worker environment."""
    argv = capture._argv(request.get("argv"))
    executable = request.get("executable")
    require(
        isinstance(executable, str) and os.path.isabs(executable) and argv[0] == executable,
        "argv[0] must be the request's absolute executable path",
        "invalid_argument",
    )
    for field in ("executable_target", "executable_digest"):
        require(isinstance(request.get(field), str), f"request lacks {field}")
    if environment is None:
        environment = capture.worker_environment(request.get("cuda_devices"))
    require(
        request.get("environment") == environment,
        "request environment must match the capture environment and declared devices",
    )
    names = {}
    for role in ("code", "inputs"):
        entries = request.get(role)
        require(isinstance(entries, list), f"request {role} must be a list")
        for entry in entries:
            require(
                isinstance(entry, dict)
                and {"path", "blob"} <= entry.keys() <= {"path", "blob", "artifact"}
                and isinstance(entry["blob"], str)
                and _HEX.fullmatch(entry["blob"]) is not None
                and isinstance(entry.get("artifact", ""), str),
                f"request {role} entries must be path and blob (and optional artifact)",
            )
        names[role] = [e["path"] for e in entries]
    outputs = request.get("outputs")
    require(isinstance(outputs, list), "request outputs must be a list")
    check_paths(names["code"], names["inputs"], outputs)
    require(outputs == sorted(outputs), "request outputs must be sorted")
    limit = request.get("output_limit")
    # Earlier local receipts pinned one shared 16 MiB limit in output_limit.
    stream_limit = request.get("stream_limit", limit if limit == 16 << 20 else None)
    require(
        type(stream_limit) is int and stream_limit > 0,
        "invalid diagnostic stream limit",
    )
    require(
        limit is None or (type(limit) is int and limit > 0),
        "output_limit must be a positive integer or null",
    )
    _timeout(request.get("timeout_ms"), None)


def _check_name(role, name):
    if not isinstance(name, str) or not name:
        raise Error("invalid_path", f"{role} entries must be non-empty strings")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise Error("invalid_path", f"control character in {role} path: {name!r}")
    try:
        size = len(name.encode("utf-8"))
    except UnicodeEncodeError:
        raise Error("invalid_path", f"{role} path is not valid UTF-8: {name!r}") from None
    if size > MAX_PATH_BYTES:
        raise Error("invalid_path", f"{role} path exceeds {MAX_PATH_BYTES} bytes")
    if name.startswith("/"):
        raise Error("invalid_path", f"{role} path must be relative: {name}")
    for part in name.split("/"):
        if part in ("", ".", ".."):
            raise Error("invalid_path", f"{role} path has an empty, . or .. component: {name}")
        if len(part.encode("utf-8")) > MAX_NAME_BYTES:
            raise Error("invalid_path", f"{role} path component exceeds {MAX_NAME_BYTES} bytes")
    if name in RESERVED:
        raise Error("invalid_path", f"{name} is reserved for the captured stream")


# --- Liveness -----------------------------------------------------------------


def _lock_name(attempt_id):
    return digest(("worker:" + attempt_id).encode()) + ".lock"


def _held(store, attempt_id):
    """Return whether some process holds the attempt's exclusive worker lock."""
    folder = store._dir("locks")
    try:
        fd = os.open(
            _lock_name(attempt_id), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder
        )
    except FileNotFoundError:
        return False
    finally:
        os.close(folder)
    try:
        # Shared probes never block each other, only the worker's exclusive hold.
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _identity(pid):
    """Return the boot and start time that distinguish ``pid`` from a later reuse."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as handle:
            boot = handle.read().strip()
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
            fields = handle.read().rpartition(")")[2].split()
        return {"boot_id": boot, "start_ticks": int(fields[19]), "state": fields[0]}
    except (OSError, ValueError, IndexError):
        return None


def _alive(worker):
    now = _identity(worker.get("pid"))
    return (
        now is not None
        and now["state"] not in ("Z", "X")
        and now["boot_id"] == worker.get("boot_id")
        and now["start_ticks"] == worker.get("start_ticks")
    )


# --- Worker side ----------------------------------------------------------------


class _Stop(BaseException):
    """A termination signal reached the worker."""


def _stop(signum, frame):
    raise _Stop(f"worker received signal {signum}")


def _block_signals():
    signal.pthread_sigmask(signal.SIG_BLOCK, _STOP_SIGNALS)


def _main(root, attempt_id):
    for signum in _STOP_SIGNALS:
        signal.signal(signum, _stop)
    try:
        store = Store(root)
        attempt = store.get(attempt_id)
        request = store.get(attempt.get("request"))
        if attempt["kind"] != "attempt" or request["kind"] != "request":
            return EXIT_UNREADABLE
        if request["id"] not in attempt["parents"]:
            return EXIT_UNREADABLE
    except (Error, TypeError, _Stop):
        return EXIT_UNREADABLE
    try:
        fd, refusal = _claim(store, attempt)
    except (Error, OSError, _Stop):
        return EXIT_UNREADABLE
    if fd is None:
        return refusal
    try:
        me = _identity(os.getpid()) or {}
        worker = store.add(
            "worker",
            attempt["study"],
            {
                "attempt": attempt_id,
                "request": request["id"],
                "pid": os.getpid(),
                "boot_id": me.get("boot_id"),
                "start_ticks": me.get("start_ticks"),
                "claimed_ns": time.time_ns(),
                "python": sys.executable,
                "package": PACKAGE,
            },
            parents=[attempt_id],
        )
        try:
            fields = _execute(store, request, attempt)
        except BaseException as exc:  # noqa: BLE001 - recorded, never silently lost
            _block_signals()
            status = "interrupted" if isinstance(exc, _Stop) else "worker_error"
            fields = _fields(store, request, attempt, status, error=_describe(exc))
        _block_signals()
        # A portable producer trace must reach the process that claimed this attempt.
        fields["worker"] = worker["id"]
        store.add(
            "execution",
            attempt["study"],
            fields,
            parents=[request["id"], attempt_id, worker["id"]],
        )
        return EXIT_RECORDED
    finally:
        os.close(fd)


def _claim(store, attempt):
    """Return ``(held lock descriptor, None)``, or ``(None, exit code)`` if this worker may not run."""
    folder = store._dir("locks")
    try:
        fd = os.open(
            _lock_name(attempt["id"]),
            os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o644,
            dir_fd=folder,
        )
    except FileExistsError:
        return None, EXIT_CLAIMED
    finally:
        os.close(folder)
    # O_EXCL already excludes other workers; this waits only for momentary ``state`` probes.
    fcntl.flock(fd, fcntl.LOCK_EX)
    # Checked while holding the lock: ``state`` never sees an expired, unheld claim revive.
    deadline = attempt.get("claim_by_ns")
    if type(deadline) is not int or time.time_ns() > deadline:
        os.close(fd)
        return None, EXIT_EXPIRED
    return fd, None


def _execute(
    store,
    request,
    attempt,
    *,
    environment=None,
    settle=None,
    staging_root=None,
    command=None,
    limits=None,
    grace_ns=None,
):
    """Stage, run and capture one request; ``store`` needs only ``blob`` and ``put_blob``.

    ``environment`` is the exact environment the request must carry (see
    ``_check_request``). ``settle`` runs after the program ends and before the
    staging directory is removed. ``staging_root`` holds the staging directory.
    ``command(staging)`` can return the ``(argv, executable, env)`` of a
    trusted launcher that runs the request itself, for example on other nodes.
    A fourth element, ``stop()``, runs with stop signals blocked before an
    interrupted launcher is killed, so it can end work the launcher started.
    Optional limits provide a nonblocking timeout update and authorize output
    sizes before capture. The blob transport does not participate in scheduling.
    """
    staging = None
    launcher = None
    try:
        try:
            _check_request(request, environment)
            target, executable_digest = capture._executable(request["executable"])
            if (target, executable_digest) != (
                request["executable_target"],
                request["executable_digest"],
            ):
                raise Error("executable_changed", f"executable changed: {request['executable']}")
            staging = tempfile.mkdtemp(prefix="praxic-step-", dir=staging_root)
            _stage(store, staging, request)
            if command is not None:
                launcher = command(staging)
        except (Error, OSError) as exc:
            _block_signals()
            return _fields(store, request, attempt, "launch_failed", error=_describe(exc))
        return _run(store, request, attempt, staging, launcher, limits=limits, grace_ns=grace_ns)
    finally:
        try:
            if settle is not None:
                settle()
        finally:
            if staging is not None:
                _remove(staging)


def _stage(store, staging, request):
    root = os.open(staging, _DIR_FLAGS)
    try:
        for entry in request["code"] + request["inputs"]:
            *dirs, name = entry["path"].split("/")
            folder = _descend(root, dirs, create=True)
            try:
                fd = os.open(
                    name,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o644,
                    dir_fd=folder,
                )
                with os.fdopen(fd, "wb") as handle:
                    store.copy_blob(entry["blob"], handle)
            finally:
                os.close(folder)
    finally:
        os.close(root)


def _descend(root, dirs, *, create):
    """Return a new descriptor for ``root/dirs`` without following symbolic links."""
    current = os.dup(root)
    try:
        for part in dirs:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=current)
            following = os.open(part, _DIR_FLAGS, dir_fd=current)
            os.close(current)
            current = following
    except BaseException:
        os.close(current)
        raise
    return current


def _libc():
    try:
        import ctypes

        return ctypes.CDLL(None, use_errno=True)
    except (ImportError, OSError):
        return None


def _child_setup(libc, worker):
    """In the forked program: die with the worker so a killed worker leaves no orphan."""
    if libc is not None:
        libc.prctl(1, signal.SIGKILL, 0, 0, 0)  # PR_SET_PDEATHSIG
    if os.getppid() != worker:
        os._exit(127)  # the worker died before the request took effect


def _run(store, request, attempt, staging, launcher=None, *, limits=None, grace_ns=None):
    stream_limit = request.get("stream_limit", request.get("output_limit"))
    output = {name: [bytearray(), 0] for name in capture.STREAMS}
    setup = functools.partial(_child_setup, _libc(), os.getpid())
    argv, executable, env, *stop = launcher or (
        request["argv"],
        request["executable"],
        request["environment"],
    )
    start = time.monotonic_ns()
    try:
        proc = subprocess.Popen(
            argv,
            executable=executable,
            cwd=staging,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            close_fds=True,
            preexec_fn=setup,  # noqa: PLW1509 - the worker is single-threaded
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _block_signals()
        return _fields(
            store,
            request,
            attempt,
            "launch_failed",
            error=_describe(exc),
            elapsed_ns=time.monotonic_ns() - start,
        )

    def stop_launcher():
        _block_signals()
        if stop:
            with suppress(Exception):
                stop[0]()

    reserve = limits.reserve if limits is not None else None
    try:
        try:
            timed_out = capture._collect(
                proc,
                attempt["timeout_ms"],
                output,
                limit=stream_limit,
                grace_ns=grace_ns,
                update_timeout=limits.update_timeout if limits is not None else None,
                on_timeout=stop_launcher if stop else None,
            )
        except BaseException as exc:  # noqa: BLE001 - recorded as interrupted
            stop_launcher()
            capture._kill(proc)
            proc.wait()
            elapsed = time.monotonic_ns() - start
            error = _describe(exc)
            if reserve is not None:
                try:
                    reserve(sum(len(kept) for kept, _ in output.values()))
                except Error as denied:
                    if denied.code != "storage_budget":
                        raise
                    # The interruption still needs investigation even if
                    # the study cannot afford to keep the diagnostics.
                    output = None
                    error += f". Diagnostics omitted ({_describe(denied)})"
            return _fields(
                store,
                request,
                attempt,
                "interrupted",
                output=output,
                error=error,
                elapsed_ns=elapsed,
            )
    finally:
        proc.stdout.close()
        proc.stderr.close()
    elapsed = time.monotonic_ns() - start
    _block_signals()
    code = proc.returncode
    status = "timeout" if timed_out else "succeeded" if code == 0 else "failed"
    outputs, error = {}, None
    truncated = [n for n in capture.STREAMS if output[n][1] > len(output[n][0])]
    sizes = None
    if status == "succeeded" and not truncated and (reserve or len(request["outputs"]) > 1):
        # Preflight the entire set before copying a prefix. A known-incomplete
        # set can only contribute diagnostics to the storage budget.
        sizes, error = _capture(None, staging, request)
    if reserve is not None:
        reserve(sum((sizes or {}).values()) + sum(len(kept) for kept, _ in output.values()))
    if status == "succeeded":
        if truncated:
            error = f"{' and '.join(truncated)} exceeded {stream_limit} bytes"
        elif error is None:
            outputs, error = _capture(store, staging, request, sizes=sizes)
        if error is not None:
            status = "output_error"
    fields = _fields(
        store,
        request,
        attempt,
        status,
        output=output,
        exit_code=code if code >= 0 else None,
        signum=-code if code < 0 else None,
        error=error,
        elapsed_ns=elapsed,
        outputs=outputs,
    )
    fields["started_monotonic_ns"] = start
    return fields


def _capture(store, staging, request, *, sizes=None):
    """Validate all outputs, returning no entries on error.

    With no store, return sizes for a single reservation. The capture pass
    checks those sizes again before copying each file to the store.
    """
    limit = request.get("output_limit")
    result = {}
    root = os.open(staging, _DIR_FLAGS)
    try:
        for name in request["outputs"]:
            *dirs, leaf = name.split("/")
            try:
                folder = _descend(root, dirs, create=False)
            except FileNotFoundError:
                return {}, f"missing output: {name}"
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    return {}, f"output is under a symbolic link or file: {name}"
                return {}, f"cannot read output {name}: {exc.strerror or exc}"
            try:
                fd = os.open(
                    leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=folder
                )
            except FileNotFoundError:
                return {}, f"missing output: {name}"
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    return {}, f"output is a symbolic link: {name}"
                return {}, f"cannot read output {name}: {exc.strerror or exc}"
            finally:
                os.close(folder)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                os.close(fd)
                return {}, f"output is not a regular file: {name}"
            os.set_blocking(fd, True)
            with os.fdopen(fd, "rb") as handle:
                size = os.fstat(handle.fileno()).st_size
                if sizes is not None and sizes.get(name) != size:
                    return {}, f"output size changed before capture: {name}"
                if limit is not None and size > limit:
                    return {}, f"output exceeds {limit} bytes: {name}"
                if store is None:
                    result[name] = size
                    continue
                try:
                    result[name] = store.put_stream(handle, size=size)
                except Error as exc:
                    if exc.code != "changed_file":
                        raise
                    return {}, f"output {name}: {exc}"
    finally:
        os.close(root)
    return result, None


def _fields(
    store,
    request,
    attempt,
    status,
    *,
    output=None,
    exit_code=None,
    signum=None,
    error=None,
    elapsed_ns=None,
    outputs=None,
):
    """Return execution fields: those of ``capture._record`` plus ``outputs``."""
    fields = {
        "request": request["id"],
        "attempt": attempt["id"],
        "status": status,
        "exit_code": exit_code,
        "signal": signum,
        "error": error,
        "elapsed_ns": elapsed_ns,
        "finished_ns": time.time_ns() if elapsed_ns is not None else None,
        "outputs": dict(outputs or {}),
    }
    for name in capture.STREAMS:
        kept, seen = output[name] if output else (None, None)
        fields[name + "_blob"] = None if kept is None else store.put_blob(bytes(kept))
        fields[name + "_bytes"] = seen
        fields[name + "_truncated"] = None if kept is None else seen > len(kept)
    return fields


def _describe(exc):
    if isinstance(exc, Error):
        return f"{exc.code}: {exc}"
    if isinstance(exc, OSError):
        return f"{type(exc).__name__}: {exc.strerror or exc}"
    return f"{type(exc).__name__}: {exc}"


def _remove(path):
    """Delete the staging directory, even if the program removed its permissions."""
    try:
        shutil.rmtree(path)
    except OSError:
        with suppress(OSError):
            os.chmod(path, 0o700)
        for folder, dirs, _ in os.walk(path):
            for name in dirs:
                child = os.path.join(folder, name)
                if not os.path.islink(child):
                    with suppress(OSError):
                        os.chmod(child, 0o700)
        shutil.rmtree(path, ignore_errors=True)
