"""Record explicit program executions and imported files as evidence.

A run is recorded as four kinds of immutable record:

* ``request``: what the caller asked to run, written before anything starts.
* ``attempt``: a unique start event, written immediately before launch.
* ``execution``: how the attempt ended, with references to captured output blobs.
* ``artifact``: one captured stream or imported file, citing its blob.

Parents link records only (``request <- attempt <- execution <- artifact``,
plus ``retry_of``); blobs are referenced by fields. An attempt without an
execution means the recorder stopped before it could record the outcome.

The program runs without a shell, with stdin closed, in its own session and
with the fixed ``ENVIRONMENT`` below; nothing from the caller's environment is
passed or recorded. ``argv[0]`` must be an explicit path, so the runtime is
never chosen by a ``PATH`` search. Code and input files are read and stored
before launch; Praxic does not sandbox the program or prove that it read
those files, and a file changed during the run is not detected.
"""

from __future__ import annotations

import errno
import math
import os
import re
import secrets
import selectors
import signal
import stat
import subprocess
import tempfile
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from .store import Error, Store, canonical, digest, stream_digest

__all__ = [
    "ENVIRONMENT",
    "PINNED",
    "STREAMS",
    "import_file",
    "prepare",
    "read_artifact",
    "run",
]

MAX_STREAM_BYTES = 16 << 20  # kept per stream; the rest is counted and discarded
_PIPE_CHUNK = 1 << 16
MAX_TOKEN_LENGTH = 256
GRACE_NS = 2_000_000_000  # wait for descendants holding the pipes, and after a kill
POLL_SECONDS = 0.05

ENVIRONMENT = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}
_DEVICE = re.compile(r"GPU-[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


def worker_environment(cuda_devices=None):
    """The staged worker accepts only the base environment and explicit CUDA UUIDs."""
    env = dict(ENVIRONMENT)
    if cuda_devices is not None:
        if not (
            isinstance(cuda_devices, list)
            and all(isinstance(d, str) and _DEVICE.fullmatch(d) for d in cuda_devices)
            and len(set(cuda_devices)) == len(cuda_devices)
        ):
            raise Error("cuda_placement", "Use distinct full CUDA device UUIDs")
        env["CUDA_VISIBLE_DEVICES"] = ",".join(cuda_devices) or "-1"
    return env


STREAMS = ("stdout", "stderr")
# Request fields fixed by what runs; ``token``, ``nonce`` and ``retry_of`` vary.
PINNED = (
    "argv",
    "cwd",
    "executable",
    "executable_target",
    "executable_digest",
    "environment",
    "code",
    "inputs",
    "conditions",
    "timeout_ms",
    "output_limit",
    "stream_limit",
)


# --- Public API ---------------------------------------------------------------


def prepare(
    store: Store | None,
    argv: list[str],
    *,
    cwd: Path,
    code=(),
    inputs=(),
    conditions=None,
    timeout=None,
) -> dict:
    """Validate a command and return its ``PINNED`` request fields.

    Hashes the executable and stores the code and input files as blobs, so
    two preparations are equal exactly when the same bytes would run the same
    way. Pass None to hash files without storing them.
    """
    cwd = _directory(cwd)
    argv = _argv(argv)
    executable = os.path.join(cwd, argv[0])
    target, executable_digest = _executable(executable)
    if conditions is not None:
        if not isinstance(conditions, dict):
            raise Error("invalid_argument", "conditions must be a JSON object or None")
        canonical(conditions)
    timeout_ms = _timeout(timeout)
    files = _read_files(store, cwd, code, inputs)
    return {
        "argv": argv,
        "cwd": cwd,
        "executable": executable,
        "executable_target": target,
        "executable_digest": executable_digest,
        "environment": dict(ENVIRONMENT),
        "code": [{"path": p, "blob": d} for p, d in files["code"]],
        "inputs": [{"path": p, "blob": d} for p, d in files["inputs"]],
        "conditions": conditions,
        "timeout_ms": timeout_ms,
        "output_limit": None,
        "stream_limit": MAX_STREAM_BYTES,
    }


def run(
    store: Store,
    study: str,
    argv: list[str],
    *,
    cwd: Path,
    code=(),
    inputs=(),
    conditions=None,
    token=None,
    retry_of=None,
    timeout=None,
) -> dict:
    """Run ``argv`` once and record it. Return the run result described in ``_result``.

    Without ``token`` every call is a new execution. With ``token`` the call is
    a submission: the same token and request return the recorded result
    (``duplicate`` true) without running again, and the same token with a
    different request raises ``token_conflict``. A submission whose earlier
    attempt never recorded an outcome is marked ``unknown_outcome`` rather than
    run again. ``retry_of`` names an earlier execution this one deliberately
    repeats.
    """
    fields = prepare(
        store, argv, cwd=cwd, code=code, inputs=inputs, conditions=conditions, timeout=timeout
    )
    if retry_of is not None:
        _expect(store, retry_of, "execution")
    token_digest = _token(token)
    fields.update(
        token=token_digest,
        retry_of=retry_of,
        nonce=None if token is not None else secrets.token_hex(16),
    )
    parents = [retry_of] if retry_of is not None else []
    if token_digest is None:
        return _execute(store, study, store.add("request", study, fields, parents=parents))
    with store.lock("token:" + token_digest):
        return _submit(store, study, fields, parents, token_digest)


def import_file(store: Store, study: str, path: Path) -> dict:
    """Store a regular file as an imported artifact and return the artifact record."""
    source = os.path.abspath(os.fspath(path))
    blob = snapshot_file(store, source)
    return store.add(
        "artifact",
        study,
        {
            "origin": "imported",
            "blob": blob,
            "execution": None,
            "stream": None,
            "truncated": False,
            "source": source,
            "imported_ns": time.time_ns(),
        },
    )


def read_artifact(store: Store, artifact: dict, *, diagnostic: bool = False) -> bytes:
    """Return an artifact's bytes after checking that it can serve as evidence.

    The record must match the store, a captured artifact must be the complete
    output of a succeeded execution that recorded the same blob, and the blob
    must match its hash. Diagnostic reads additionally permit the recorded
    portion of stdout or stderr from a failed or truncated process. Evidence
    extractors always use the stricter default.
    """
    return store.blob(_artifact_key(store, artifact, diagnostic=diagnostic))


def copy_artifact(store, artifact, destination, *, diagnostic=False):
    """Stream into private scratch. Use the copy only after verification succeeds."""
    key = _artifact_key(store, artifact, diagnostic=diagnostic)
    return store.copy_blob(key, destination)


def verify_artifact(store, artifact):
    """Check provenance and the complete blob without retaining its bytes."""
    return store.blob_size(_artifact_key(store, artifact))


def _artifact_key(store, artifact, *, diagnostic=False):
    if not isinstance(artifact, dict):
        raise Error("invalid_record", "artifact must be a record dict")
    record = _expect(store, artifact.get("id"), "artifact")
    if record != artifact:
        raise Error("record_mismatch", f"artifact differs from stored record {record['id']}")
    origin, stream = record.get("origin"), record.get("stream")
    if diagnostic and (origin != "captured" or stream not in STREAMS):
        raise Error("invalid_record", "Diagnostic reads require captured stdout or stderr")
    if origin == "imported":
        if record.get("execution") is not None or stream is not None:
            raise Error("invalid_record", "imported artifact must not cite an execution or stream")
    elif origin == "reused":
        hit = _expect(store, record.get("hit"), "cache_hit")
        original = _expect(store, record.get("original"), "artifact")
        binding = _expect(store, hit["binding"], "cache_binding")
        name = original["source"] if stream == "file" else stream
        if (
            original["origin"] != "captured"
            or original["id"] not in record["parents"]
            or hit["id"] not in record["parents"]
            or original["execution"] != hit["execution"]
            or hit["execution"] != binding["execution"]
            or hit["artifacts"] != binding["artifacts"]
            or hit["artifacts"].get(name) != original["id"]
            or any(record.get(k) != original[k] for k in ("blob", "execution", "stream", "source"))
        ):
            raise Error("invalid_record", "Reused artifact does not match its producer")
        _expect(store, hit["request"], "request")
        return _artifact_key(store, original)
    elif origin == "captured":
        if stream not in (*STREAMS, "file"):
            raise Error("invalid_record", f"captured artifact has invalid stream: {stream!r}")
        execution = _expect(store, record.get("execution"), "execution")
        expected = (
            execution.get("outputs", {}).get(record["source"])
            if stream == "file"
            else execution.get(stream + "_blob")
        )
        if execution["id"] not in record["parents"] or expected != record.get("blob"):
            raise Error("invalid_record", "captured artifact does not match its execution's output")
        attempt = _expect(store, execution.get("attempt"), "attempt")
        _expect(store, execution.get("request"), "request")
        if attempt.get("request") != execution.get("request"):
            raise Error("invalid_record", "execution attempt belongs to a different request")
        if diagnostic:
            if record.get("truncated") is not execution.get(stream + "_truncated"):
                raise Error("invalid_record", "Inconsistent stream truncation flag")
            return record["blob"]
        if execution.get("status") != "succeeded":
            raise Error(
                "unsuccessful_execution",
                f"execution {execution['id']} ended with status {execution.get('status')!r}",
            )
        if (stream != "file" and execution.get(stream + "_truncated") is not False) or record.get(
            "truncated"
        ) is not False:
            raise Error(
                "truncated_output", f"{stream} of execution {execution['id']} was truncated"
            )
    else:
        raise Error("invalid_record", f"unknown artifact origin: {origin!r}")
    return record["blob"]


# --- Submission and execution ---------------------------------------------------


def _submit(store, study, fields, parents, token_digest):
    """Under the token lock: reuse, close or start the token's single request."""
    from .graph import View

    view = View(store)
    view.require_complete()
    claimed = [r for r in view.by_kind["request"] if r.get("token") == token_digest]
    if not claimed:
        return _execute(store, study, store.add("request", study, fields, parents=parents))
    request = claimed[0]
    same = (
        len(claimed) == 1
        and request["study"] == study
        and request["parents"] == sorted(set(parents))
        and canonical({k: request.get(k) for k in fields}) == canonical(fields)
    )
    if not same:
        raise Error(
            "token_conflict", f"token was already used for a different request {request['id']}"
        )

    def receipts(kind):
        return [r for r in view.related(kind, request["id"]) if r["request"] == request["id"]]

    executions = receipts("execution")
    attempts = receipts("attempt")
    if executions:
        execution = executions[0]
    elif attempts:
        execution = _record(
            store,
            study,
            request,
            attempts[0],
            "unknown_outcome",
            error="The recorder stopped. Check for a surviving child before an explicit retry.",
        )
    else:
        return _execute(store, study, request)
    existing = {
        r["stream"]: r
        for r in view.related("artifact", execution["id"])
        if r.get("execution") == execution["id"]
    }
    return _result(
        request, execution, _artifacts(store, study, execution, existing), duplicate=True
    )


def _execute(store, study, request):
    attempt = store.add(
        "attempt",
        study,
        {
            "request": request["id"],
            "started_ns": time.time_ns(),
            "nonce": secrets.token_hex(16),
        },
        parents=[request["id"]],
    )
    with _diagnostics() as output:
        return _launch(store, study, request, attempt, output)


def _launch(store, study, request, attempt, output):
    start = time.monotonic_ns()
    try:
        proc = subprocess.Popen(
            request["argv"],
            executable=request["executable"],
            cwd=request["cwd"],
            env=request["environment"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            close_fds=True,
        )
    except OSError as exc:
        execution = _record(
            store,
            study,
            request,
            attempt,
            "launch_failed",
            error=_os_error(exc),
            elapsed_ns=time.monotonic_ns() - start,
        )
        return _result(request, execution, _artifacts(store, study, execution, {}), duplicate=False)
    try:
        timed_out = _collect(proc, request["timeout_ms"], output, limit=request["stream_limit"])
    except BaseException:
        _kill(proc)
        proc.wait()
        # If publication fails, the start record still documents the interruption.
        with suppress(Error, OSError):
            _record(
                store,
                study,
                request,
                attempt,
                "interrupted",
                output=output,
                error="the recorder was interrupted during the run",
                elapsed_ns=time.monotonic_ns() - start,
            )
        raise
    finally:
        proc.stdout.close()
        proc.stderr.close()
    code = proc.returncode
    status = "timeout" if timed_out else "succeeded" if code == 0 else "failed"
    execution = _record(
        store,
        study,
        request,
        attempt,
        status,
        output=output,
        exit_code=code if code >= 0 else None,
        signum=-code if code < 0 else None,
        elapsed_ns=time.monotonic_ns() - start,
    )
    return _result(request, execution, _artifacts(store, study, execution, {}), duplicate=False)


def _record(
    store,
    study,
    request,
    attempt,
    status,
    *,
    output=None,
    exit_code=None,
    signum=None,
    error=None,
    elapsed_ns=None,
):
    fields = {
        "request": request["id"],
        "attempt": attempt["id"],
        "status": status,
        "exit_code": exit_code,
        "signal": signum,
        "error": error,
        "elapsed_ns": elapsed_ns,
        "finished_ns": time.time_ns() if elapsed_ns is not None else None,
    }
    fields.update(_stream_fields(store, output))
    return store.add("execution", study, fields, parents=[request["id"], attempt["id"]])


def _artifacts(store, study, execution, existing):
    """Return ``{stream: artifact id or None}``, adding any missing artifact."""
    result = {}
    for name in STREAMS:
        if name in existing:
            result[name] = existing[name]["id"]
        elif execution.get(name + "_blob") is None:
            result[name] = None
        else:
            result[name] = store.add(
                "artifact",
                study,
                {
                    "origin": "captured",
                    "blob": execution[name + "_blob"],
                    "execution": execution["id"],
                    "stream": name,
                    "truncated": execution[name + "_truncated"],
                    "source": None,
                    "imported_ns": None,
                },
                parents=[execution["id"]],
            )["id"]
    return result


def _result(request, execution, artifacts, *, duplicate):
    return {
        "request": request["id"],
        "attempt": execution["attempt"],
        "execution": execution["id"],
        "stdout": artifacts["stdout"],
        "stderr": artifacts["stderr"],
        "exit_code": execution["exit_code"],
        "status": execution["status"],
        "duplicate": duplicate,
    }


def _os_error(exc):
    if exc.errno == errno.E2BIG:
        return (
            "E2BIG: Linux rejected the argument or environment size "
            f"(ARG_MAX={os.sysconf('SC_ARG_MAX')} bytes, "
            f"per string={32 * os.sysconf('SC_PAGE_SIZE')} bytes including NUL). "
            "Pass large data through a staged file."
        )
    return f"{type(exc).__name__}: {exc.strerror or exc}"


@contextmanager
def _diagnostics():
    # Keep one pipe read in RAM per stream. Larger prefixes use scratch
    # until the worker knows the combined size for its storage grant.
    with ExitStack() as stack:
        yield {
            name: [stack.enter_context(tempfile.SpooledTemporaryFile(max_size=_PIPE_CHUNK)), 0]
            for name in STREAMS
        }


def _stream_fields(store, output):
    fields = {}
    for name in STREAMS:
        blob = seen = truncated = None
        if output is not None:
            kept, seen = output[name]
            size = kept.tell()
            truncated = seen > size
            kept.seek(0)
            blob = (
                store.put_blob(kept.read())
                if size <= _PIPE_CHUNK
                else store.put_stream(kept, size=size)
            )
        fields[name + "_blob"] = blob
        fields[name + "_bytes"] = seen
        fields[name + "_truncated"] = truncated
    return fields


def _collect(
    proc, timeout_ms, output, *, limit=None, grace_ns=None, update_timeout=None, on_timeout=None
):
    """Drain both pipes up to the request's per-stream limit. Return True on timeout."""
    now = time.monotonic_ns
    if limit is None:
        limit = MAX_STREAM_BYTES
    if grace_ns is None:
        grace_ns = GRACE_NS
    started = now()
    deadline = None if timeout_ms is None else started + timeout_ms * 1_000_000

    def expired(moment):
        nonlocal deadline
        if deadline is None or moment < deadline:
            return False
        # The optional callback reads updates already available locally. Never
        # wait on another process or on a filesystem while draining pipes.
        if update_timeout is not None:
            renewed = update_timeout()
            if renewed is not None:
                deadline = max(deadline, started + renewed * 1_000_000)
        return moment >= deadline

    exited = killed = None
    timed_out = False
    with selectors.DefaultSelector() as selector:
        for name in STREAMS:
            pipe = getattr(proc, name)
            os.set_blocking(pipe.fileno(), False)
            selector.register(pipe, selectors.EVENT_READ, name)
        while selector.get_map():
            moment = now()
            if killed is not None:
                if moment - killed > grace_ns:
                    break  # a descendant left the process group but holds a pipe open
            elif expired(moment):
                timed_out = True
                if on_timeout is not None:
                    on_timeout()
                _kill(proc)
                # Remote cancellation can outlast the entire pipe grace period.
                killed = now()
            elif exited is None:
                if proc.poll() is not None:
                    exited = moment
            elif moment - exited > grace_ns:
                killed = moment  # the program exited; stop descendants still holding its pipes
                _kill(proc)
            wait = POLL_SECONDS
            if killed is None and deadline is not None:
                wait = min(wait, max(0, deadline - now()) / 1e9)
            for key, _ in selector.select(wait):
                try:
                    chunk = os.read(key.fd, _PIPE_CHUNK)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                kept = output[key.data]
                kept[0].write(chunk[: max(0, limit - kept[0].tell())])
                kept[1] += len(chunk)
    while killed is None and deadline is not None:
        try:
            proc.wait(timeout=max(0, deadline - now()) / 1e9)
            break
        except subprocess.TimeoutExpired:
            if not expired(now()):
                continue
            timed_out = True
            if on_timeout is not None:
                on_timeout()
            _kill(proc)
            break
    proc.wait()
    return timed_out


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


# --- Validation and bounded reads ---------------------------------------------


def _expect(store, record_id, kind):
    if not isinstance(record_id, str):
        raise Error("invalid_record", f"expected a {kind} id, got {record_id!r}")
    record = store.get(record_id)
    if record["kind"] != kind:
        raise Error("wrong_kind", f"record {record_id} is a {record['kind']}, not a {kind}")
    return record


def _directory(cwd):
    try:
        path = os.path.abspath(os.fspath(cwd))
    except TypeError:
        raise Error("invalid_argument", "cwd must be a path") from None
    if not os.path.isdir(path):
        raise Error("invalid_path", f"working directory does not exist: {path}")
    return path


def _argv(argv):
    if isinstance(argv, (str, bytes)) or not isinstance(argv, (list, tuple)) or not argv:
        raise Error("invalid_argument", "argv must be a non-empty list of strings")
    if not all(isinstance(a, str) and "\0" not in a for a in argv):
        raise Error("invalid_argument", "argv items must be strings without NUL characters")
    if "/" not in argv[0]:
        raise Error(
            "invalid_argument",
            f"argv[0] must be an explicit path to the runtime, not a PATH search: {argv[0]!r}",
        )
    return list(argv)


def _executable(path):
    """Return the resolved target and SHA-256 of an executable regular file."""
    target = os.path.realpath(path)
    fd = _open(target)
    if not os.access(target, os.X_OK):
        os.close(fd)
        raise Error("not_executable", f"not an executable file: {path}")
    with os.fdopen(fd, "rb") as handle:
        if handle.peek(2).startswith(b"#!"):
            raise Error(
                "implicit_runtime", "Pass an explicit interpreter path followed by the script"
            )
        return target, stream_digest(handle)[0]


def snapshot_file(store, path):
    """Pin one regular input, or just compute its digest during preview."""
    with os.fdopen(_open(path), "rb") as handle:
        return stream_digest(handle)[0] if store is None else store.put_stream(handle)


def _read_files(store, cwd, code, inputs):
    result, seen = {}, set()
    for role, names in (("code", code), ("inputs", inputs)):
        if isinstance(names, (str, bytes, os.PathLike)):
            raise Error("invalid_argument", f"{role} must be a list of paths")
        result[role] = []
        for name in names:
            try:
                label = os.fspath(name)
            except TypeError:
                raise Error("invalid_argument", f"{role} entries must be paths: {name!r}") from None
            if not isinstance(label, str) or not label or "\0" in label:
                raise Error("invalid_argument", f"{role} entries must be non-empty text paths")
            if label in seen:
                raise Error("invalid_argument", f"path listed twice: {label}")
            seen.add(label)
            result[role].append(label)
    return {
        role: [(label, snapshot_file(store, os.path.join(cwd, label))) for label in labels]
        for role, labels in result.items()
    }


def _open(path):
    """Open a regular file without following a final symbolic link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        raise Error("not_found", f"file not found: {path}") from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Error("unsafe_path", f"refusing symbolic link: {path}") from None
        raise Error("io_error", f"{exc.strerror or exc}: {path}") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Error("unsafe_path", f"not a regular file: {path}")
    os.set_blocking(fd, True)
    return fd


def _timeout(timeout):
    if timeout is None:
        return None
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise Error("invalid_argument", "timeout must be a positive number of seconds or None")
    return max(1, math.ceil(timeout * 1000))


def _token(token):
    if token is None:
        return None
    if not isinstance(token, str) or not 0 < len(token) <= MAX_TOKEN_LENGTH:
        raise Error(
            "invalid_argument", f"token must be a string of 1 to {MAX_TOKEN_LENGTH} characters"
        )
    return digest(token.encode("utf-8", "surrogatepass"))
