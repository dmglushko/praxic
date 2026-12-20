"""Run one staged request in a fresh single-threaded Linux process.

The allocation worker supplies an immutable request and a blob transport.
Bind to a subset of inherited CPUs and visible devices. The ordinary Praxic
worker verifies the executable, stages inputs, runs the exact environment and
captures outputs. Becoming a child subreaper lets us kill and reap escaped
descendants before releasing the reservation.

Keep the launching thread alive for the lifetime of the payload. Linux sends
the parent-death signal when that thread exits. SIGTERM, SIGINT and SIGHUP
interrupt the command. They stay blocked during final reporting.

Peak RSS is the largest child resident set, rounded up to MiB. It can miss
aggregate pressure from several children. An OOM diagnosis requires both
an unsolicited SIGKILL and a rising kill counter from the same cgroup.
The receipt carries the two readings for replay. A shared counter cannot
distinguish victims of simultaneous kills.
"""

from __future__ import annotations

import os
import re
import resource
import signal
import sys
import time

from .. import capture, worker
from ..records import require

__all__ = [
    "THREAD_VARIABLES",
    "check",
    "command_environment",
    "environment",
    "inherited_devices",
    "killed_by_oom",
    "memory_limit_mib",
    "run",
]

# Thread pools sized from the environment by common runtimes and numeric libraries.
THREAD_VARIABLES = (
    "BLIS_NUM_THREADS",
    "JULIA_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMBA_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "OMP_NUM_THREADS",
    "OMP_THREAD_LIMIT",
    "OPENBLAS_NUM_THREADS",
    "RAYON_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)
_MIB = 1 << 20
_UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
_DEVICE = re.compile(rf"0|[1-9][0-9]{{0,5}}|GPU-{_UUID}|MIG-{_UUID}")
_PR_SET_PDEATHSIG = 1
_PR_SET_CHILD_SUBREAPER = 36


# --- Public API ---------------------------------------------------------------


def environment(cores: int, devices: list[str], *, thread_variables=None) -> dict:
    """Return the exact command environment for ``cores`` CPUs and ``devices``.

    The base capture environment plus every ``THREAD_VARIABLES`` entry set to
    ``cores`` and ``CUDA_VISIBLE_DEVICES`` listing ``devices`` in order, or
    ``-1`` for none. Each device must appear verbatim in this process's
    inherited ``CUDA_VISIBLE_DEVICES``.
    """
    env = command_environment(
        cores,
        devices,
        cuda_order=os.environ.get("CUDA_DEVICE_ORDER"),
        thread_variables=thread_variables,
    )
    inherited = inherited_devices(os.environ.get("CUDA_VISIBLE_DEVICES"))
    outside = [d for d in devices if d not in inherited]
    require(
        not outside,
        f"devices not in the inherited CUDA_VISIBLE_DEVICES: {outside}",
        "cuda_placement",
    )
    return env


def command_environment(
    cores: int, devices: list[str], *, cuda_order=None, thread_variables=None
) -> dict:
    """Derive the pinned environment offline, independently of this host's devices."""
    require(
        type(cores) is int and cores > 0,
        "cores must be a positive integer",
        "invalid_placement",
    )
    require(
        isinstance(devices, list)
        and all(isinstance(d, str) and _DEVICE.fullmatch(d) for d in devices)
        and len(set(devices)) == len(devices),
        "devices must be distinct CUDA indices or full GPU- or MIG- UUIDs",
        "cuda_placement",
    )
    env = dict(capture.ENVIRONMENT)
    variables = THREAD_VARIABLES if thread_variables is None else thread_variables
    env.update(dict.fromkeys(variables, str(cores)))
    env["CUDA_VISIBLE_DEVICES"] = ",".join(devices) or "-1"
    if devices and cuda_order is not None:
        require(
            cuda_order in ("PCI_BUS_ID", "FASTEST_FIRST"),
            "Unknown CUDA device order",
            "cuda_placement",
        )
        env["CUDA_DEVICE_ORDER"] = cuda_order
    return env


def check(
    request: dict, attempt: dict, cpus: list[int], devices: list[str], *, thread_variables=None
) -> dict:
    """Raise ``Error`` unless the placement and attempt fit this process; return the environment.

    Reads the inherited affinity and ``CUDA_VISIBLE_DEVICES`` of the calling
    process and changes nothing. Problems with the request itself (paths,
    executable, limits) are left to ``run``, which reports them as
    ``launch_failed`` exactly like the local worker.
    """
    require(isinstance(request, dict) and isinstance(request.get("id"), str), "request needs an id")
    require(
        isinstance(attempt, dict) and isinstance(attempt.get("id"), str),
        "attempt needs an id",
    )
    limit = attempt.get("timeout_ms")
    require(
        "timeout_ms" in attempt and (limit is None or (type(limit) is int and limit > 0)),
        "attempt timeout_ms must be a positive integer or None",
        "invalid_argument",
    )
    requested = request.get("timeout_ms")
    if type(requested) is int and requested > 0:
        require(
            limit is not None and limit <= requested,
            "attempt timeout_ms cannot exceed the request's timeout",
            "invalid_argument",
        )
    require(
        isinstance(cpus, list)
        and cpus
        and all(type(c) is int and c >= 0 for c in cpus)
        and len(set(cpus)) == len(cpus),
        "cpus must be a nonempty list of distinct CPU numbers",
        "cpu_placement",
    )
    outside = sorted(set(cpus) - os.sched_getaffinity(0))
    require(not outside, f"CPUs outside the inherited affinity: {outside}", "cpu_placement")
    expected = environment(len(cpus), devices, thread_variables=thread_variables)
    require(
        request.get("environment") == expected,
        "request environment must equal payload.environment(len(cpus), devices)",
        "invalid_placement",
    )
    if request.get("cuda_devices") is not None:
        require(
            request["cuda_devices"] == devices,
            "request cuda_devices differ from the placement",
            "cuda_placement",
        )
    return expected


def run(
    blobs,
    request: dict,
    attempt: dict,
    cpus: list[int],
    devices: list[str],
    *,
    staging_root=None,
    command=None,
    limits=None,
    thread_variables=None,
    grace_ns=None,
) -> dict:
    """Execute ``request`` once in this dedicated process and return its outcome.

    Blob transports must support copy_blob(key, destination) for staging,
    put_stream(source, size=...) for files and put_blob(data) for diagnostics.

    ``staging_root`` and ``command`` pass through to the staging worker, for
    a trusted launcher that runs the request on other nodes. Such a launcher
    can add a ``stop()`` hook that ends its remote work on interruption,
    before the launcher process is killed. The caller should allow the hook
    time after SIGTERM before it sends SIGKILL.

    Raises ``Error`` before running anything if the process is not
    single-threaded or the placement is invalid. Otherwise returns::

        {"execution": fields of worker._execute,
         "worker": {pid, boot_id, start_ticks, claimed_ns, python, package},
         "affinity": sorted CPUs read back after binding,
         "peak_mib": int, "oom": bool, "oom_kills": [before, after] or None}
    """
    claimed = time.time_ns()
    for signum in worker._STOP_SIGNALS:
        signal.signal(signum, worker._stop)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, worker._STOP_SIGNALS)
    require(_threads() == 1, "run needs a single-threaded process", "invalid_runtime")
    expected = check(request, attempt, cpus, devices, thread_variables=thread_variables)
    if grace_ns is None:
        grace_ns = capture.GRACE_NS
    libc = worker._libc()
    if libc is not None:
        parent = os.getppid()
        libc.prctl(_PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
        libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
        if os.getppid() != parent:
            raise worker._Stop("payload parent exited")
    wanted = set(cpus)
    os.sched_setaffinity(0, wanted)
    affinity = os.sched_getaffinity(0)
    require(affinity == wanted, "process did not receive the requested CPUs", "cpu_placement")
    me = worker._identity(os.getpid()) or {}
    identity = {
        "pid": os.getpid(),
        "boot_id": me.get("boot_id"),
        "start_ticks": me.get("start_ticks"),
        "claimed_ns": claimed,
        "python": sys.executable,
        "package": worker.PACKAGE,
    }
    before = _oom_kills()
    try:
        fields = worker._execute(
            blobs,
            request,
            attempt,
            environment=expected,
            settle=lambda: _reap(grace_ns),
            grace_ns=grace_ns,
            staging_root=staging_root,
            command=command,
            limits=limits,
        )
    except BaseException as exc:  # noqa: BLE001 - reported, never silently lost
        worker._block_signals()
        status = "interrupted" if isinstance(exc, worker._Stop) else "worker_error"
        fields = worker._fields(blobs, request, attempt, status, error=worker._describe(exc))
    worker._block_signals()
    after = _oom_kills()
    counts = None
    if before and after and before[0] == after[0] and 0 <= before[1] <= after[1]:
        counts = [before[1], after[1]]
    kib = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return {
        "execution": fields,
        "worker": identity,
        "affinity": sorted(affinity),
        "peak_mib": -(-kib // 1024),
        "oom_kills": counts,
        "oom": killed_by_oom(fields, counts),
    }


def memory_limit_mib() -> int | None:
    """Return the smallest of physical memory and every cgroup memory limit above this process.

    Reads cgroup v2 ``memory.max`` (or cgroup v1 ``memory.limit_in_bytes``)
    from this process's cgroup up to the visible root. ``None`` if nothing
    can be read.
    """
    return _memory_limit("/proc")


# --- Placement ----------------------------------------------------------------


def inherited_devices(value):
    """Return the explicit device entries, stopping like CUDA at the first invalid one."""
    found = []
    for entry in (value or "").split(","):
        if not _DEVICE.fullmatch(entry):
            break
        found.append(entry)
    return found


def _threads():
    try:
        return len(os.listdir("/proc/self/task"))
    except OSError:
        return 0


# --- Descendants ----------------------------------------------------------------


def _children():
    me = os.getpid()
    try:
        with open(f"/proc/self/task/{me}/children", encoding="ascii") as handle:
            return [int(p) for p in handle.read().split()]
    except (OSError, ValueError):
        found = []
        for name in os.listdir("/proc"):
            if name.isdigit():
                try:
                    with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as handle:
                        if int(handle.read().rpartition(")")[2].split()[1]) == me:
                            found.append(int(name))
                except (OSError, ValueError, IndexError):
                    pass
        return found


def _reap(grace_ns):
    """Kill and reap every remaining descendant once the command has ended."""
    worker._block_signals()
    deadline = time.monotonic_ns() + grace_ns
    while True:
        for pid in _children():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            if time.monotonic_ns() > deadline:
                return  # an unkillable (uninterruptible) process; leave it to the kernel
            time.sleep(0.01)


# --- Memory -------------------------------------------------------------------


def killed_by_oom(fields, counts):
    """Require both an unsolicited SIGKILL and a rise in the same cgroup counter."""
    return (
        fields.get("status") == "failed"
        and fields.get("signal") == signal.SIGKILL
        and counts is not None
        and counts[1] > counts[0]
    )


def _oom_kills():
    """Return ``(source, count)`` of the narrowest readable OOM kill counter, or ``None``."""
    groups = _cgroups("/proc")
    for key, name in (("v2", "memory.events"), ("v1", "memory.oom_control")):
        folder = groups.get(key)
        if folder:
            count = _counter(os.path.join(folder, name), "oom_kill")
            if count is not None:
                return (os.path.join(folder, name), count)
    return None


def _counter(path, key):
    try:
        with open(path, encoding="ascii") as handle:
            for line in handle:
                name, _, value = line.partition(" ")
                if name == key:
                    return int(value)
    except (OSError, ValueError):
        pass
    return None


def _memory_limit(proc):
    limits = []
    try:
        with open(os.path.join(proc, "meminfo"), encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    limits.append(int(line.split()[1]) * 1024)  # reported in KiB
                    break
    except (OSError, ValueError, IndexError):
        pass
    groups = _cgroups(proc)
    for key, name in (("v2", "memory.max"), ("v1", "memory.limit_in_bytes")):
        folder, mount = groups.get(key), groups.get(key + "_mount")
        while folder:
            value = _read(os.path.join(folder, name))
            if value is not None and value.isdigit():
                limits.append(int(value))
            parent = os.path.dirname(folder)
            if folder == mount or parent == folder:
                break
            folder = parent
    return min(limits) // _MIB if limits else None


def _read(path):
    try:
        with open(path, encoding="ascii") as handle:
            return handle.read().strip()
    except OSError:
        return None


def _cgroups(proc):
    """Return the cgroup v2 and v1 memory directories (and their mount points) of this process."""
    try:
        with open(os.path.join(proc, "self", "cgroup"), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
        with open(os.path.join(proc, "self", "mountinfo"), encoding="utf-8") as handle:
            mounts = handle.read().splitlines()
    except OSError:
        return {}
    paths = {}
    for line in lines:
        number, _, rest = line.partition(":")
        controllers, _, path = rest.partition(":")
        if number == "0" and controllers == "":
            paths.setdefault("v2", path)
        elif "memory" in controllers.split(","):
            paths.setdefault("v1", path)
    found = {}
    for line in mounts:
        fields, _, tail = line.partition(" - ")
        fields, tail = fields.split(), tail.split()
        if len(fields) < 5 or len(tail) < 3:
            continue
        root, point = _unescape(fields[3]), _unescape(fields[4])
        if tail[0] == "cgroup2":
            key = "v2"
        elif tail[0] == "cgroup" and "memory" in tail[2].split(","):
            key = "v1"
        else:
            continue
        path = paths.get(key)
        if path is None or key in found:
            continue
        relative = os.path.relpath(path, root) if root != "/" else path.lstrip("/")
        if relative == ".":
            relative = ""
        if relative == ".." or relative.startswith("../"):
            continue  # the cgroup lies outside this mount, e.g. another namespace
        folder = os.path.normpath(os.path.join(point, relative))
        if os.path.isdir(folder):
            found[key], found[key + "_mount"] = folder, os.path.normpath(point)
    return found


def _unescape(text):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)
