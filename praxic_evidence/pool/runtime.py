"""One long-lived allocation worker and its short-lived, isolated commands."""

from __future__ import annotations

import math
import os
import platform
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .. import capture, worker
from ..engines import payload
from ..instruments import slurm
from ..records import require
from ..store import Error, canonical, parse
from . import planning
from . import slurm as submissions
from .journal import Spool, commit, read
from .spec import Task
from .state import SECOND, check_captures, classify

_SOURCE = str(Path(__file__).resolve().parents[2])
_BOOT = (
    "import sys; sys.path.insert(0,sys.argv.pop(1)); "
    "from praxic_evidence.pool.runtime import entry; entry()"
)


def _spawn(data, log, *, child=False):
    """Pass even large manifests by private descriptor, never through a shell."""
    env = None
    if child:
        env = dict(capture.ENVIRONMENT)
        env["CUDA_VISIBLE_DEVICES"] = os.environ.get("CUDA_VISIBLE_DEVICES", "")
        if "CUDA_DEVICE_ORDER" in os.environ:
            env["CUDA_DEVICE_ORDER"] = os.environ["CUDA_DEVICE_ORDER"]
    with tempfile.TemporaryFile() as f:
        f.write(canonical(data))
        f.seek(0)
        return subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", _BOOT, _SOURCE],
            cwd="/",
            env=env,
            stdin=f,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def _execute(spool, data):
    """Publish a complete outcome separately from acceptance into the journal."""
    a = data["claim"]
    try:
        # Cover the gap between Popen and installing the death signal.
        if libc := worker._libc():
            libc.prctl(1, signal.SIGKILL, 0, 0, 0)
        if os.getppid() != data["parent"]:
            return
        if a["action"] == "expand":
            os.sched_setaffinity(0, a["cpus"])
            os.environ.clear()
            os.environ.update(payload.command_environment(len(a["cpus"]), []))
            namespace = {"__name__": "praxic_pool_decision"}
            program = spool.blob(data["expand"])
            # The decision is a trusted program frozen by the submitter.
            exec(compile(program, "<frozen pool decision>", "exec"), namespace)  # noqa: S102
            outputs = {k: spool.blob(v) for k, v in data["outputs"].items()}
            children = namespace["expand"](Task.load(data["task"]), outputs)
            rows = []
            for child in children:
                require(isinstance(child, Task), "expand must yield Task objects")
                require(len(rows) < data["max_tasks"], "Task budget exceeded")
                rows.append(asdict(child))
            result = {"children": rows}
        else:
            req = a["request"]
            size = sum(len(spool.blob(f["blob"])) for f in (*req["code"], *req["inputs"]))
            require(size <= capture.MAX_TOTAL_FILE_BYTES, "Staged inputs exceed 256 MiB")
            result = payload.run(
                spool,
                dict(req, id=a["key"]),
                {"id": a["token"], "timeout_ms": a["timeout_ms"]},
                a["cpus"],
                a["devices"],
            )
        canonical(result)
    except Exception as exc:  # noqa: BLE001 - record user code failures at the process boundary
        result = {"error": worker._describe(exc)[:2048]}
    result["end"] = time.monotonic_ns()
    # Bind even a decision or a staging error to the exact claim. The
    # journal records the token alongside the result in its finish event.
    commit(spool.result(a["token"]), canonical(dict(result, token=a["token"])))


def entry():
    from . import Pool

    data = parse(sys.stdin.buffer.read())
    path = data.pop("directory")
    if "claim" in data:
        _execute(Spool(path), data)
    else:
        Pool(path).worker(**data)


def _done(journal, name, result, *, missing="lost"):
    """One sidecar can be accepted by the owner or a peer doing recovery."""
    state = journal.state
    a = state.running[name]
    if result is not None:
        try:
            state.check_result(a, result)
            if "execution" in result:
                check_captures(result["execution"], lambda key: len(journal.spool.blob(key)))
        except (ValueError, AttributeError, IndexError, KeyError, TypeError, OSError) as exc:
            # A bad expansion is a known failed decision. An unreadable
            # process receipt is an uncertain execution and must be fenced.
            if (
                a["action"] == "expand"
                and isinstance(result, dict)
                and type(result.get("end")) is int
                and result["end"] >= a["mono"]
            ):
                result = {"error": worker._describe(exc), "end": result["end"]}
            else:
                missing, result = "invalid_receipt", None
    event = {
        "op": "finish",
        "worker": a["worker"],
        "task": name,
        "token": a["token"],
        "at": time.time_ns(),
        "outcome": missing if result is None else classify(a, result),
        "result": result,
    }
    return journal.append(event)


def _result(spool, token):
    try:
        result = parse(read(spool.result(token)))
        if not isinstance(result, dict) or result.pop("token", None) != token:
            return {}
        return result
    except FileNotFoundError:
        return None
    except (OSError, Error):
        return {}  # invalid receipt, distinct from a missing result


def recover(pool, journal, *, finished_jobs=(), seen=None):
    """Recover durable outcomes first. Fence only dead or expired owners.

    Peers time a *lack of progress* with their own monotonic clock. A cold
    reader never declares a remote worker lost from a wall-clock difference.
    """
    state = journal.refresh()
    boot = worker._identity(os.getpid())["boot_id"]
    for wid, info in state.live.items():
        heartbeat = info["heartbeat_ns"]
        local = info["boot_id"] == boot and info["host"] == platform.node()
        terminal = (info["slurm"] or {}).get("job_id") in finished_jobs
        dead = local and not worker._alive(info)
        if not (terminal or dead):
            if seen is not None:
                marker, since = seen.get(wid, (None, None))
                if marker != info["heartbeat_ns"]:
                    seen[wid] = info["heartbeat_ns"], time.monotonic()
                    continue
                if time.monotonic() - since < state.manifest["lease_seconds"]:
                    continue
            else:
                continue
        if dead and not terminal:
            # Parent death interrupts the payload. Give a finishing wrapper a
            # bounded interval to publish its diagnostic or successful result.
            tokens = [a["token"] for a in state.running.values() if a["worker"] == wid]
            until = time.monotonic() + min(
                capture.GRACE_NS / SECOND, state.manifest["lease_seconds"] / 4
            )
            while time.monotonic() < until and any(not pool.result(t).exists() for t in tokens):
                time.sleep(0.01)
            journal.refresh()
        while wid in state.live and state.workers[wid]["heartbeat_ns"] == heartbeat:
            rescued = False
            for name, a in list(state.running.items()):
                if a["worker"] == wid and (result := _result(pool, a["token"])) is not None:
                    _done(journal, name, result)
                    rescued = True
                    break
            if not rescued:
                journal.append(
                    {
                        "op": "lost",
                        "worker": wid,
                        "at": time.time_ns(),
                        "reason": "job ended" if terminal else "worker lost",
                    }
                )


@contextmanager
def _signals():
    requested = set()

    def stop(signum, frame):
        requested.add(signum)

    previous = {s: signal.signal(s, stop) for s in (signal.SIGUSR1, signal.SIGTERM, signal.SIGINT)}
    try:
        yield requested
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _allocation(state, worker_class, cpus, devices, seconds):
    wc = state.classes[worker_class]
    allowed = os.sched_getaffinity(0)
    if mask := state.policy.cpus():
        allowed &= set(mask)
    cpus = sorted(allowed)[: wc.cores] if cpus is None else sorted(cpus)
    require(
        set(cpus) <= allowed and len(set(cpus)) == len(cpus) == wc.cores,
        "Requested CPUs outside the worker allocation",
        "cpu_placement",
    )
    if devices is None:
        devices = payload.inherited_devices(os.environ.get("CUDA_VISIBLE_DEVICES"))[: wc.gpu]
    require(len(devices) == wc.gpu, "Worker missing assigned GPUs", "cuda_placement")
    payload.environment(len(cpus), devices)
    os.environ["CUDA_VISIBLE_DEVICES"] = ",".join(devices) or "-1"
    facts = state.policy.override(placement={**state.policy.placement, "cpus": cpus}).observe()
    if "cuda" in facts:
        devices = state.policy.cuda_devices(facts)
        require(
            len(devices) == wc.gpu,
            "CUDA driver disagrees with worker device count",
            "cuda_placement",
        )
        os.environ["CUDA_VISIBLE_DEVICES"] = ",".join(devices) or "-1"
    job = slurm.collect()
    seconds = wc.walltime if seconds is None else seconds
    require(type(seconds) is int and 0 < seconds <= wc.walltime, "Invalid worker walltime")
    end = os.environ.get("SLURM_JOB_END_TIME")
    if job and end and end.isdecimal():
        seconds = min(seconds, math.floor(int(end) - time.time()))
        require(seconds > 0, "Expired Slurm allocation")
    limit = payload.memory_limit_mib()
    memory = min(wc.memory, limit) if limit is not None else wc.memory
    if job:
        require(job.get("cpus_per_task", wc.cores) >= wc.cores, "Insufficient Slurm CPUs")
        memory = min(
            memory,
            job.get("memory_per_node_mb") or memory,
            (job.get("memory_per_cpu_mb") or memory) * wc.cores,
        )
    pid = os.getpid()
    me = worker._identity(pid)
    return {
        "class": worker_class,
        "pid": pid,
        "host": platform.node(),
        "slurm": job,
        "boot_id": me["boot_id"],
        "start_ticks": me["start_ticks"],
        "facts": facts,
        "cpus": cpus,
        "devices": devices,
        "memory": memory,
        "cuda_order": os.environ.get("CUDA_DEVICE_ORDER") if devices else None,
        "start_mono": time.monotonic_ns(),
        "duration_ns": seconds * SECOND,
    }


def _launch(pool, state, name, log):
    a = state.running[name]
    data = {"directory": str(pool.directory), "claim": a, "parent": os.getpid()}
    if a["action"] == "expand":
        data.update(
            task=asdict(state.tasks[name]),
            outputs=state.nodes[name]["outputs"],
            expand=pool.manifest["expand"],
            max_tasks=pool.manifest["max_tasks"],
        )
    return _spawn(data, log, child=True)


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _poll(pool, journal, processes, abort):
    state = journal.state
    now = time.monotonic_ns()
    for token, (name, proc) in list(processes.items()):
        a = state.running.get(name)
        if not a or token != a["token"]:
            _stop(proc)
            del processes[token]
            continue
        expired = now >= a["mono"] + a["timeout_ms"] * 10**6
        cause = abort or ("timeout" if expired and a["action"] == "expand" else None)
        if cause:
            _stop(proc)
        elif proc.poll() is None:
            continue
        result = _result(pool, token)
        if _done(journal, name, result, missing=cause or "lost"):
            del processes[token]


def work(pool, worker_class, *, cpus=None, devices=None, seconds=None):
    """Run until completion, retirement or drain. Called in a dedicated allocation process."""
    journal = pool.journal()
    state = journal.refresh(check=True)
    require(worker_class in state.classes, f"Unknown worker class {worker_class}")
    recover(pool, journal)
    info = _allocation(state, worker_class, cpus, devices, seconds)
    wid = secrets.token_hex(16)
    event = {"op": "join", "at": time.time_ns(), "worker": wid, "info": info}
    deadline = info["start_mono"] + info["duration_ns"]
    processes, seen = {}, {}
    pending = ()
    mixed = len(state.classes) > 1
    lease = state.manifest["lease_seconds"]
    heartbeat, last_work, sweep = time.monotonic(), time.monotonic(), 0
    with (
        _signals() as signals,
        (pool.directory / "logs" / f"{wid}.log").open("xb", buffering=0) as log,
    ):
        while True:
            submissions.check_admission(pool, state, info)
            if journal.append(event):
                break
        try:
            while True:
                journal.refresh()
                if wid not in state.live:
                    break
                now = time.monotonic()
                left = deadline - time.monotonic_ns()
                abort = "walltime" if left <= 0 else None
                if signals - {signal.SIGUSR1}:
                    abort = "interrupted"
                _poll(pool, journal, processes, abort)
                if wid not in state.live:
                    break
                w = state.workers[wid]
                if (signals or left < SECOND) and w["state"] == "active":
                    journal.append(
                        {
                            "op": "drain",
                            "worker": wid,
                            "at": time.time_ns(),
                            "reason": "signal" if signals else "walltime",
                        }
                    )
                    continue
                if processes:
                    last_work = now
                if now - heartbeat >= lease / 3:
                    if journal.append({"op": "heartbeat", "worker": wid, "at": time.time_ns()}):
                        heartbeat = now
                    continue
                if now >= sweep:
                    recover(pool, journal, seen=seen)
                    if mixed:
                        pending, _ = submissions.pending(pool, state.workers)
                    sweep = now + min(0.25, lease / 4)
                    continue
                if (
                    w["state"] == "active"
                    and not state.complete
                    and (offer := planning.proposal(state, wid, pending=pending))
                ):
                    if journal.append(offer) and offer["op"] == "start":
                        name = offer["task"]
                        journal.refresh()
                        if state.running.get(name, {}).get("token") != offer["token"]:
                            continue
                        proc = _launch(pool, state, name, log)
                        processes[offer["token"]] = (name, proc)
                    last_work = now
                    continue
                if not processes:
                    reason = None
                    if state.complete:
                        reason = "complete"
                    elif w["state"] == "draining":
                        reason = "drained"
                    elif (
                        state.ready
                        and not state.running
                        and not pending
                        and (not state.waiting or now - last_work >= state.manifest["idle_seconds"])
                    ):
                        reason = "no compatible work"
                    elif now - last_work >= state.manifest["idle_seconds"] and (
                        len(state.live) > 1 or pending
                    ):
                        reason = "idle"
                    if reason and journal.append(
                        {"op": "leave", "worker": wid, "at": time.time_ns(), "reason": reason}
                    ):
                        break
                time.sleep(0.01 if processes else 0.03)
        finally:
            for _, proc in processes.values():
                _stop(proc)
    return {"worker": wid, **state.workers[wid]}
