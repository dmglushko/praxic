"""Foreground scheduling of trusted local scripts and workflows."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, BinaryIO

from ._evidence import complete_report, load_json
from .cache import Cache
from .config import load_config
from .driver import _sigterm_as_exit
from .engine import detect_gpus
from .impact import _read as _read_snapshot, _snapshot_workflow
from .memory import MemoryProbe
from .queue_resources import available, open_pool, pool_path, reserve
from .workflow import load_workflow

_JOB_DEFAULTS = dict(cores=1, memory_mb=0, gpus=0, retries=0, priority=0)
_GPU_ENV = ("CUDA_VISIBLE_DEVICES", "SLURM_STEP_GPUS", "SLURM_JOB_GPUS", "SLURM_GPUS_ON_NODE", "SLURM_JOB_ID")


def _fields(obj, allowed, where):
    if not isinstance(obj, dict):
        raise ValueError(f"{where} must be an object")
    if extra := obj.keys() - set(allowed):
        raise ValueError(f"{where}: unknown fields {sorted(extra)}")


def _integer(value, name, minimum=1):
    if type(value) is not int or (minimum is not None and value < minimum):
        raise ValueError(f"invalid {name}: {value!r}")
    return value


def _ids(values):
    if not isinstance(values, (tuple, list)) or any(
        type(item) not in (str, int) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./-]*", str(item))
        or str(item) == "NoDevFiles" for item in values
    ):
        raise ValueError("invalid gpu_ids")
    ids = list(map(str, values))
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate gpu_ids")
    return ids


def _limits(limits, cores, memory_mb, gpu_ids, machine):
    _fields(limits, ("cores", "memory_mb", "gpu_ids"), "limits")
    if any(v is None for v in limits.values()):
        raise ValueError("limits cannot be null")
    cpu_count = len(os.sched_getaffinity(0))
    if slurm := os.environ.get("SLURM_CPUS_PER_TASK"):
        cpu_count = min(cpu_count, _integer(int(slurm), "SLURM_CPUS_PER_TASK"))
    memory = MemoryProbe.detect().limit
    mb = memory // (1024 * 1024) if memory is not None else None
    for key, value in (("SLURM_MEM_PER_NODE", 1), ("SLURM_MEM_PER_CPU", cpu_count)):
        if os.environ.get(key):
            cap = _integer(int(os.environ[key]), key, 0) * value
            if cap:
                mb = min(mb, cap) if mb is not None else cap
    visible = _ids(detect_gpus()) if any(k in os.environ for k in _GPU_ENV) else None
    for source in (machine, dict(cores=cores, memory_mb=memory_mb, gpu_ids=gpu_ids), limits):
        if source.get("cores") is not None:
            cpu_count = min(cpu_count, _integer(source["cores"], "cores"))
        if source.get("memory_mb") is not None:
            cap = _integer(source["memory_mb"], "memory_mb", 0)
            mb = min(mb, cap) if mb is not None else cap
        if source.get("gpu_ids") is not None:
            requested = _ids(source["gpu_ids"])
            if visible is not None and not set(requested).issubset(visible):
                raise ValueError("gpu_ids outside visible allocation")
            visible = requested
    return dict(cores=cpu_count, memory_mb=mb or 0, gpu_ids=visible or [])


def _report_digest(output: str, *, snapshot_id: str | None = None) -> str | None:
    report = Path(output) / "report.json"
    require_complete = snapshot_id is not None
    if not report.is_file() or report.is_symlink():
        if require_complete:
            raise ValueError("missing workflow report")
        return None
    raw = report.read_bytes()
    # Custom scripts need not produce a Praxic report. experiment_main does,
    # and a branch-limited run can exit zero even when its report is partial.
    if not require_complete:
        with suppress(ValueError):
            payload = json.loads(raw)
            require_complete = isinstance(payload, dict) and payload.get("saved_run") is True
    if require_complete:
        payload = complete_report(raw)
        if snapshot_id is not None:
            snapshot = report.with_name("workflow-snapshot.json")
            if (payload.get("workflow_evidence") != {"status": "stable", "snapshot_id": snapshot_id}
                    or snapshot.is_symlink() or _read_snapshot(snapshot)["id"] != snapshot_id):
                raise ValueError("workflow snapshot does not match the confirmed plan")
    return hashlib.sha256(raw).hexdigest()


def _reusable_report(old, job):
    try:
        return old.get("report_sha256") == _report_digest(old["output"], snapshot_id=job.get("snapshot_id"))
    except (OSError, ValueError, RecursionError):
        return False


def _file_digest(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"missing file {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _workflow_files(workflow):
    files = {workflow.path}
    for module in workflow.modules.values():
        files.update(module.root / name for name in module.files)
    files.update(workflow.path.parent / spec["path"] for spec in workflow.inputs.values())
    return {str(path): _file_digest(path) for path in sorted(files)}


def _declared_files(job, base):
    """Rediscover workflow members on every check, including redirected module roots."""
    if "workflow" in job:
        return _workflow_files(load_workflow(job["workflow"]))
    files = {base / name for name in job.get("inputs", [])}
    return {str(path): _file_digest(path) for path in sorted(files)}


def _plan_target(job, base, digest):
    name = job["id"]
    if ("script" in job) == ("workflow" in job):
        raise ValueError(f"{name}: expected exactly one of script or workflow")
    if "script" in job:
        script = job["script"]
        if not isinstance(script, str) or Path(script).is_absolute() or not script.endswith(".py"):
            raise ValueError(f"{name}: expected relative .py script")
        inputs = job.get("inputs", [])
        if not isinstance(inputs, list) or any(
            not isinstance(item, str) or not item or Path(item).is_absolute() for item in inputs
        ):
            raise ValueError(f"{name}: inputs must be a list of relative file paths")
        target = (base / script).resolve()
        job["script"] = str(target)
        job["script_sha256"] = _file_digest(target)
        # Keep the fingerprint of legacy script-only plans unchanged.
        digest.update(str(target).encode())
        digest.update(bytes.fromhex(job["script_sha256"]))
        files = _declared_files(job, base)
    else:
        if "inputs" in job:
            raise ValueError(f"{name}: declare workflow inputs in the workflow itself")
        workflow = job["workflow"]
        if not isinstance(workflow, str) or not workflow or Path(workflow).is_absolute():
            raise ValueError(f"{name}: expected relative workflow JSON or directory")
        target = base / workflow
        if not target.is_dir() and (target.suffix.lower() != ".json" or not target.is_file()):
            raise ValueError(f"{name}: expected workflow JSON file or directory at {target}")
        job["workflow"] = str(target)
        graph = load_workflow(target)
        files = _workflow_files(graph)
        job["snapshot_id"] = _snapshot_workflow(graph, lambda path: files[str(path)])["id"]
    if files:
        job["files_sha256"] = files
        digest.update(json.dumps(files, sort_keys=True).encode())


def plan_queue(plan: str | Path, *, cores: int | None = None, memory_mb: int | None = None,
               gpu_ids: Sequence[str | int] | None = None,
               resource_pool: str | Path | None = None) -> dict[str, Any]:
    """Validate jobs and preview local resources without executing code or opening the pool."""
    path = Path(plan).absolute()
    return _plan_queue(path, load_json(path.read_bytes()), load_config(), cores, memory_mb, gpu_ids, resource_pool)


def _plan_queue(path, raw, settings, cores=None, memory_mb=None, gpu_ids=None, resource_pool=None):
    """Expand a private copy of the queue document into a runnable plan."""
    _fields(raw, ("version", "limits", "jobs"), "plan")
    if _integer(raw.get("version"), "version") != 1:
        raise ValueError("expected queue version 1")
    configuration = settings.fingerprint()
    limits = _limits(raw.get("limits", {}), cores, memory_mb, gpu_ids, settings.queue_limits())
    jobs = raw.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("jobs must be a nonempty list")
    graph = {}
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode())
    digest.update(bytes.fromhex(configuration))
    for job in jobs:
        _fields(job, (*_JOB_DEFAULTS, "id", "script", "workflow", "inputs", "depends_on", "timeout_s",
                      "retry_backoff_s"), "job")
        name = job.get("id")
        if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w.-]*", name) or name in graph:
            raise ValueError(f"invalid or duplicate job id {name!r}")
        _plan_target(job, path.parent, digest)
        if "workflow" in job:
            job["configuration_sha256"] = configuration
        deps = job.setdefault("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError(f"{name}: expected a depends_on list of ids")
        graph[name] = deps
        for key, default in _JOB_DEFAULTS.items():
            value = _integer(job.setdefault(key, default), key, None if key == "priority" else default)
            cap = len(limits["gpu_ids"]) if key == "gpus" else limits.get(key)
            if cap is not None and value > cap:
                raise ValueError(f"{name}: {key} request {value} exceeds limit {cap}")
        delay = job.setdefault("retry_backoff_s", 0)
        if type(delay) not in (int, float) or not 0 <= delay <= sys.float_info.max:
            raise ValueError(f"{name}: invalid retry_backoff_s")
        if "timeout_s" in job:
            t = job["timeout_s"]
            if type(t) not in (int, float) or not 0 < t <= sys.float_info.max:
                raise ValueError(f"{name}: invalid timeout_s")
    for name, deps in graph.items():
        if missing := set(deps) - graph.keys():
            raise ValueError(f"{name}: missing prerequisites {sorted(missing)}")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise ValueError(f"dependency cycle: {exc.args[1]}") from exc
    cpus = sorted(os.sched_getaffinity(0))[:limits["cores"]]
    result = dict(version=1, plan=str(path), fingerprint=digest.hexdigest(),
                  configuration_sha256=configuration, limits=limits, cpu_ids=cpus, jobs=jobs)
    if resource_pool is None:
        resource_pool = settings.get("machine.resource_pool")
    return _confirm_resources(result, resource_pool)


def _confirm_resources(plan, resource_pool):
    """Bind the effective pool to a preview without re-reading its inputs or changing resume identity."""
    result = {k: v for k, v in plan.items() if k not in ("resource_pool", "confirmation_sha256")}
    if resource_pool is not None:
        result["resource_pool"] = str(pool_path(resource_pool))
    preview = json.dumps(result, sort_keys=True, allow_nan=False, separators=(",", ":"))
    result["confirmation_sha256"] = hashlib.sha256(preview.encode()).hexdigest()
    return result


@dataclass
class _Running:
    process: subprocess.Popen
    deadline: float
    timeout_notice: BinaryIO
    terminating: bool = False


def _signal(proc, sig):
    # Only signal a session we launched and still own. Even during exception
    # cleanup, a reaped leader must never be used as a process group ID.
    if proc.returncode is not None:
        return
    with suppress(ChildProcessError, ProcessLookupError):
        os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        os.killpg(proc.pid, sig)


@contextmanager
def _track_launch():
    # A Python signal handler raising between Popen and registration would
    # orphan the new session. Blocking signals instead would mask them in jobs.
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pending = []
    handlers = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            if callable(signal.getsignal(sig)):
                handlers[sig] = signal.signal(sig, lambda number, frame: pending.append(number))
        yield
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        if pending:
            signal.raise_signal(pending[0])


def _supervise(expires, notice, lease=-1):
    """Run one attempt as a Linux child subreaper, isolated from other jobs."""
    import ctypes

    # Parallel stages have their own sessions. If the experiment exits first,
    # Linux reparents its descendants to this process, even across sessions.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    children = Path("/proc/thread-self/children")
    children.read_text()  # Require procfs before launching any work.
    deadline = None

    def terminate(signum, frame):
        nonlocal deadline
        if deadline is None:
            deadline = time.monotonic() + 1

    # The runner sends TERM to the whole group. Stay alive to reap stage
    # sessions and enforce the grace period even if the script ignores TERM.
    signal.signal(signal.SIGTERM, terminate)
    if deadline is not None:
        return 1
    if time.monotonic() >= expires:
        os.write(notice, b"T")
        return 124
    # Keep the lease through descendant cleanup and give the direct job
    # its own copy so it remains covered if this supervisor is killed.
    proc = subprocess.Popen(sys.argv[1:], pass_fds=() if lease < 0 else (lease,))
    while proc.poll() is None:
        # Admission can block on hashing large inputs in the scheduler. This
        # session leader owns the same monotonic deadline independently.
        if deadline is None and time.monotonic() >= expires:
            with suppress(BrokenPipeError):
                os.write(notice, b"T")
            os.killpg(os.getpgrp(), signal.SIGTERM)
        if deadline is not None and time.monotonic() >= deadline:
            proc.kill()
            break
        time.sleep(0.01)
    code = proc.wait()
    # Only this single-threaded supervisor reaps children. A verified direct
    # child cannot have its PID reused before our next wait. Repeat as further
    # generations are adopted. Never use group IDs read from job files.
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid:
            continue
        for child in map(int, children.read_text().split()):
            with suppress(ChildProcessError, ProcessLookupError):
                if os.waitid(os.P_PID, child, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                    os.kill(child, signal.SIGKILL)
        time.sleep(0.01)
    if code < 0:
        sig = -code
        if sig != signal.SIGKILL:
            signal.signal(sig, signal.SIG_DFL)
        signal.raise_signal(sig)
    return code


def _launch(job, directory, lease=None):
    directory.mkdir(parents=True)
    job["output"] = str(directory / "run")
    job["stdout"] = str(directory / "stdout.log")
    job["stderr"] = str(directory / "stderr.log")
    if "workflow" in job:
        command = ["-P", "-m", "praxic", "workflow", "run", job["workflow"],
                   "--expect-snapshot", job["snapshot_id"], "--expect-settings", job["configuration_sha256"]]
    else:
        command = [job["script"]]
    argv = ["taskset", "--cpu-list", ",".join(map(str, job["cpu_ids"])),
            sys.executable, *command, "--cores", str(job["cores"]), "--out", job["output"], "--json"]
    env = dict(os.environ, CUDA_VISIBLE_DEVICES=",".join(job["gpu_ids"]))
    if "workflow" in job:
        roots = [str(Path(__file__).resolve().parents[1])]
        roots.extend(p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p)
        env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(roots))
    bootstrap = ("import sys; sys.path.insert(0, sys.argv.pop(1)); "
                 "from praxic.queue import _supervise; "
                 "sys.exit(_supervise(float(sys.argv.pop(1)), int(sys.argv.pop(1)), int(sys.argv.pop(1))))")
    with open(job["stdout"], "wb") as stdout, open(job["stderr"], "wb") as stderr:
        # A separate byte distinguishes a supervisor timeout from a script
        # exiting with the same code. The actual job never inherits the pipe.
        reader, writer = os.pipe()
        try:
            expires = time.monotonic() + job.get("timeout_s", math.inf)
            argv = [sys.executable, "-P", "-c", bootstrap, str(Path(__file__).resolve().parents[1]),
                    str(expires), str(writer), str(-1 if lease is None else lease), *argv]
            # Linux flock follows the open file description across exec.
            proc = subprocess.Popen(argv, stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL,
                                    env=env, start_new_session=True,
                                    pass_fds=(writer,) if lease is None else (writer, lease))
        except BaseException:
            os.close(reader)
            raise
        finally:
            os.close(writer)
    return _Running(proc, expires, os.fdopen(reader, "rb"))


def _publish_state(path: Path, content: str) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(content)
            file.flush()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def queue_status(directory: str | Path) -> dict[str, Any]:
    """Read an atomic status snapshot, including all attempt events."""
    status = json.loads((Path(directory) / "status.json").read_text(encoding="utf-8"))
    if not isinstance(status, dict) or status.get("version") != 1 or not isinstance(status.get("jobs"), list):
        raise ValueError("invalid queue status")
    return status


@contextmanager
def _control_lock(root):
    # This inode stays fixed while the desired action is atomically replaced.
    with (root / ".control.lock").open("r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _requested(root):
    action = (root / ".control").read_text(encoding="ascii")
    if action not in ("pause", "continue", "cancel"):
        raise ValueError("invalid queue control file")
    return action


def request_queue_control(directory: str | Path, action: str) -> dict[str, Any]:
    """Request a change in admissions or cancellation. Only the runner signals jobs."""
    if action not in ("pause", "continue", "cancel"):
        raise ValueError("expected pause, continue or cancel")
    root = Path(directory)
    with _control_lock(root):
        state = queue_status(root).get("state")
        if state not in ("running", "paused", "cancelling"):
            raise ValueError(f"queue is closed ({state})")
        # A stale snapshot after a crash is insufficient evidence of a runner.
        with (root / ".runner.lock").open("rb") as owner:
            try:
                fcntl.flock(owner, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise ValueError("queue runner is no longer active")
        current = _requested(root)
        if current == "cancel" and action != "cancel":
            raise ValueError("queue cancellation already requested")
        if current != action:
            _publish_state(root / ".control", action)
        return dict(action=action, accepted=True, state=state)


def run_queue(plan: str | Path, out: str | Path, *, cores: int | None = None,
              memory_mb: int | None = None, gpu_ids: Sequence[str | int] | None = None,
              resume_from: str | Path | None = None, expected_plan: str | None = None,
              resource_pool: str | Path | None = None) -> dict[str, Any]:
    """Run a trusted plan in a new directory, optionally reusing previous successes."""
    status = plan_queue(plan, cores=cores, memory_mb=memory_mb, gpu_ids=gpu_ids, resource_pool=resource_pool)
    if expected_plan is not None and expected_plan != status["confirmation_sha256"]:
        raise ValueError("queue plan changed since confirmation, review the plan again")
    root = Path(out).absolute()
    limits = status["limits"]
    cpus = status["cpu_ids"]
    resource_pool = status.get("resource_pool")
    jobs = {j["id"]: j for j in status["jobs"]}
    order = sorted(jobs.values(), key=lambda j: -j["priority"])
    active: dict[str, _Running] = {}
    retry_at: dict[str, float] = {}
    status.update(state="running", events=[], out=str(root))
    for job in order:
        job.update(state="pending", attempts=0, reason="waiting for admission")
    if resume_from is not None:
        previous = queue_status(resume_from)
        if previous.get("fingerprint") != status["fingerprint"]:
            raise ValueError("resume requires the same queue plan, scripts, workflows, inputs and configuration")
        status["resume_from"] = str(Path(resume_from).absolute())
        prior = {j["id"]: j for j in previous["jobs"]}
        graph = {name: job["depends_on"] for name, job in jobs.items()}
        for name in TopologicalSorter(graph).static_order():
            old = prior[name]
            if (old["state"] == "succeeded" and Path(old["output"]).is_dir()
                    and old.get("script_sha256") == jobs[name].get("script_sha256")
                    and old.get("files_sha256") == jobs[name].get("files_sha256")
                    and _reusable_report(old, jobs[name])
                    and all(jobs[d]["state"] == "succeeded" for d in graph[name])):
                jobs[name].update(state="succeeded", reason="reused previous success", output=old["output"],
                                  report_sha256=old.get("report_sha256"))
    capacity = dict(cpu_ids=cpus, gpu_ids=limits["gpu_ids"], memory_mb=limits["memory_mb"])
    pool = None
    if resource_pool is not None:
        if os.path.lexists(root):
            raise FileExistsError(f"queue output already exists: {root}")
        cache = Cache._resolve_root(load_config().cache_path())
        exclude = [root, cache]
        if resume_from is not None:
            exclude.append(Path(resume_from))
        pool = open_pool(resource_pool, capacity, exclude=exclude)
    root.mkdir(parents=True, exist_ok=False)

    last_save = 0.0
    wait_changed = False

    def save():
        nonlocal last_save, wait_changed
        _publish_state(root / "status.json", json.dumps(status, indent=2) + "\n")
        last_save, wait_changed = time.monotonic(), False

    def record(job, state, reason):
        job.update(state=state, reason=reason)
        status["events"].append(dict(time=time.time(), id=job["id"], attempt=job["attempts"],
                                     state=state, reason=reason))

    def change(job, state, reason):
        record(job, state, reason)
        save()

    def failure(job, reason):
        if job["attempts"] <= job["retries"]:
            delay = job["retry_backoff_s"]
            if delay:
                retry_at[job["id"]] = time.monotonic() + delay
                job["retry_at"] = time.time() + delay
            change(job, "pending", f"{reason}, retry scheduled")
        else:
            change(job, "failed", reason)

    def changed(job):
        try:
            if "script" in job and _file_digest(Path(job["script"])) != job["script_sha256"]:
                return "script changed after planning"
            if _declared_files(job, Path(status["plan"]).parent) != job.get("files_sha256", {}):
                return "workflow or declared inputs changed after planning"
            if load_config().fingerprint() != status["configuration_sha256"]:
                return "configuration changed after planning"
        except (OSError, ValueError) as exc:
            return f"unable to recheck job files or configuration: {exc}"
        return None

    def cancel():
        status["state"] = "cancelling"
        for run in active.values():
            if not run.terminating:
                _signal(run.process, signal.SIGTERM)
                run.terminating = True
        for job in order:
            if job["state"] == "pending":
                job.pop("retry_at", None)
                record(job, "cancelled", "queue cancelled")
            elif job["state"] == "running":
                record(job, "running", "cancellation requested, terminating")
        save()

    def collect():
        for name, run in list(active.items()):
            job = jobs[name]
            proc = run.process
            exited = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if not exited:
                if not run.terminating and time.monotonic() >= run.deadline:
                    _signal(proc, signal.SIGTERM)
                    run.terminating = True
                    change(job, "running", "timeout, terminating")
                continue
            with _control_lock(root):
                # A cancel may have arrived while validating another result.
                # Keep the group addressable until cancellation has run.
                if status["state"] != "cancelling" and _requested(root) == "cancel":
                    return
                code = proc.wait()
                del active[name]
            with run.timeout_notice:
                timed_out = run.timeout_notice.read(1) == b"T"
            job["returncode"] = code
            if status["state"] == "cancelling":
                change(job, "cancelled", "queue cancelled")
            elif run.terminating or timed_out:
                failure(job, "timeout")
            elif code:
                failure(job, f"exit {code}")
            elif reason := changed(job):
                change(job, "failed", reason)
            else:
                try:
                    report = _report_digest(job["output"], snapshot_id=job.get("snapshot_id"))
                except (ValueError, OSError, RecursionError) as exc:
                    failure(job, f"invalid saved run: {exc}")
                    continue
                job["report_sha256"] = report
                change(job, "succeeded", "exit 0")

    def admit():
        nonlocal wait_changed
        free = capacity if pool else available(capacity, (jobs[name] for name in active))
        for job in order:
            if job["state"] != "pending":
                continue
            deps = job["depends_on"]
            if failed := [d for d in deps if jobs[d]["state"] in ("failed", "blocked")]:
                change(job, "blocked", f"failed prerequisite {failed[0]}")
                continue
            if waiting := [d for d in deps if jobs[d]["state"] != "succeeded"]:
                reason = f"waiting for prerequisite {waiting[0]}"
                if job["reason"] != reason:
                    change(job, "pending", reason)
                continue
            name = job["id"]
            if time.monotonic() < retry_at.get(name, 0):
                continue
            retry_at.pop(name, None)
            job.pop("retry_at", None)
            n, g, mb = job["cores"], job["gpus"], job["memory_mb"]
            with ExitStack() as stack:
                try:
                    free, short, lease = stack.enter_context(reserve(pool, capacity, root, job, free))
                except (ValueError, OSError, RecursionError) as exc:
                    if pool is None:
                        raise
                    # A damaged pool prevents admission. Healthy attempts keep their leases
                    # and can finish normally, then be reused after the operator repairs it.
                    change(job, "failed", f"resource pool unavailable: {exc}")
                    continue
                cpus_left, gpus_left = free["cpu_ids"], free["gpu_ids"]
                if short:
                    prefix = "waiting for resource pool: " if pool else "waiting for "
                    reason = prefix + ", ".join(short)
                    if job["reason"] != reason:
                        if pool and job["reason"].startswith(prefix):
                            job["reason"] = reason
                            wait_changed = True
                        else:
                            change(job, "pending", reason)
                    continue
                reason = changed(job)
                # Serialize each admission with requests, including during a batch
                # of parallel launches. File hashing happens outside this lock.
                with _control_lock(root):
                    if _requested(root) != "continue":
                        return
                    if reason:
                        change(job, "failed", reason)
                        continue
                    job.update(cpu_ids=cpus_left[:n], gpu_ids=gpus_left[:g], attempts=job["attempts"] + 1)
                    job.pop("returncode", None)
                    directory = root / "jobs" / name / str(job["attempts"])
                    with _track_launch():
                        try:
                            active[name] = _launch(job, directory, lease) if pool else _launch(job, directory)
                        except OSError as exc:
                            failure(job, f"launch error: {exc}")
                            continue
                del cpus_left[:n], gpus_left[:g]
                free["memory_mb"] -= mb
            change(job, "running", f"started pid {active[name].process.pid}")
        # A change in the list of scarce resources is a diagnostic, not another wait event.
        if wait_changed and time.monotonic() - last_save >= 0.5:
            save()

    with _sigterm_as_exit(), (root / ".runner.lock").open("xb") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX)
        (root / ".control.lock").touch()
        (root / ".control").write_text("continue", encoding="ascii")
        save()
        try:
            while True:
                with _control_lock(root):
                    action = _requested(root)
                    if not active and not any(j["state"] == "pending" for j in order):
                        if action == "cancel":
                            status["state"] = "cancelled"
                        else:
                            success = all(j["state"] == "succeeded" for j in order)
                            status["state"] = "succeeded" if success else "failed"
                        save()
                        return status
                if action == "cancel":
                    if status["state"] != "cancelling":
                        cancel()
                else:
                    state = "paused" if action == "pause" else "running"
                    if status["state"] != state:
                        status["state"] = state
                        save()
                collect()
                if action == "continue":
                    admit()
                if active or retry_at or action == "pause" or pool:
                    time.sleep(0.02)
        except BaseException:
            for run in active.values():
                _signal(run.process, signal.SIGTERM)
            for name, run in active.items():
                run.process.wait()
                run.timeout_notice.close()
                jobs[name].update(state="interrupted", reason="queue interrupted")
            status["state"] = "interrupted"
            save()
            raise
