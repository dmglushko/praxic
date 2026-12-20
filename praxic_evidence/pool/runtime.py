"""One long-lived allocation worker and its short-lived, isolated commands."""

from __future__ import annotations

import math
import os
import platform
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .. import capture, worker
from ..engines import payload
from ..engines.scheduling import split
from ..instruments import slurm
from ..records import require
from ..store import Error, canonical, parse
from . import budget, locality, observers, planning, ranks, sharing
from . import slurm as submissions
from .journal import Lease, Spool, commit, read
from .spec import Task
from .state import SECOND, check_captures, classify

_SOURCE = str(Path(__file__).resolve().parents[2])
_BOOT = (
    "import sys; sys.path.insert(0,sys.argv.pop(1)); "
    "from praxic_evidence.pool.runtime import entry; entry()"
)


def _spawn(data, log, *, child=False, python=None):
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
            [python or sys.executable, "-I", "-B", "-c", _BOOT, _SOURCE],
            cwd="/",
            env=env,
            stdin=f,
            stdout=log,
            stderr=subprocess.STDOUT,
            pass_fds=(data["limits_fd"],) if "limits_fd" in data else (),
            start_new_session=True,
        )


class _Outputs(Mapping):
    """Read only the outputs a decision requests, for example a small status file."""

    def __init__(self, spool, keys):
        self.spool = spool
        self._keys = keys

    def __iter__(self):
        return iter(self._keys)

    def __len__(self):
        return len(self._keys)

    def __getitem__(self, name):
        return self.spool.blob(self._keys[name])

    def __contains__(self, name):
        return name in self._keys

    def copy_to(self, name, destination):
        """Stream a verified copy to a private file before using it."""
        return self.spool.copy_blob(self._keys[name], destination)


def _execute(spool, data):
    """Publish a complete outcome separately from acceptance into the journal."""
    a = data["claim"]
    try:
        # Cover the gap between Popen and installing the death signal.
        if libc := worker._libc():
            libc.prctl(1, signal.SIGKILL, 0, 0, 0)
        if os.getppid() != data["parent"]:
            return
        settings = data["execution"]
        variables = settings["thread_variables"]
        if a["action"] == "expand":
            os.sched_setaffinity(0, a["cpus"])
            os.environ.clear()
            os.environ.update(
                payload.command_environment(len(a["cpus"]), [], thread_variables=variables)
            )
            namespace = {"__name__": "praxic_pool_decision"}
            program = spool.blob(data["expand"])
            # The decision is a trusted program frozen by the submitter.
            exec(compile(program, "<frozen pool decision>", "exec"), namespace)  # noqa: S102
            outputs = _Outputs(spool, data["outputs"])
            children = namespace["expand"](Task.load(data["task"]), outputs)
            rows = []
            for child in children:
                require(isinstance(child, Task), "expand must yield Task objects")
                require(len(rows) < data["max_tasks"], "Task budget exceeded")
                rows.append(asdict(child))
            result = {"children": rows}
        else:
            req = a["request"]
            limits = budget.Limits(data["limits_fd"], a) if "limits_fd" in data else None
            args = (
                dict(req, id=a["key"]),
                {"id": a["token"], "timeout_ms": a["timeout_ms"]},
                a["cpus"],
                a["devices"],
            )
            options = {
                "limits": limits,
                "thread_variables": variables,
                "grace_ns": settings["grace_ns"],
            }
            try:
                if "slurm" in data:
                    result = ranks.run(
                        spool,
                        spool.directory,
                        *args,
                        **options,
                        memory=a["memory"],
                        **data["slurm"],
                    )
                else:
                    result = payload.run(spool, *args, **options)
                if limits is not None:
                    if limits.storage_exhausted and result["execution"]["status"] != "interrupted":
                        result["storage_exhausted"] = True
                    if limits.update_timeout and result["execution"]["status"] == "timeout":
                        # Only the wrapper knows which grant reached it before the kill.
                        result["cutoff_ms"] = limits.timeout_ms
            finally:
                if limits is not None:
                    limits.socket.close()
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
        work(Pool(path), **data)


def _done(journal, name, result, *, missing="lost"):
    """One sidecar can be accepted by the owner or a peer doing recovery."""
    state = journal.state
    a = state.running[name]
    if result is None and missing == "timeout" and a["action"] == "expand":
        missing = state.budget.timeout_reason(a)
    if result is not None:
        try:
            # Replay accepts no success that shared CPUs with an earlier step.
            if (
                "ranks" in result
                and result["execution"]["status"] == "succeeded"
                and (problem := state.rank_conflict(a, result))
            ):
                result = ranks.refuse(result, problem)
            if "execution" in result:
                size = check_captures(
                    result["execution"],
                    journal.spool.blob_size,
                    stream_limit=state.manifest["execution"]["stream_limit"],
                )
                if "storage_limit" in a:
                    result = {**result, "captured_bytes": size}
            state.check_result(a, result)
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
        "outcome": missing if result is None else classify(a, result, state.budget),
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


def recover(pool, journal, *, finished_jobs=(), seen=None, foreign=False, cleanup=None):
    """Recover durable outcomes first. Fence only dead or expired owners.

    Peers time a *lack of progress* with their own monotonic clock. A cold
    reader never declares a remote worker lost from a wall-clock difference.
    """
    state = journal.refresh()
    boot = worker._identity(os.getpid())["boot_id"]
    for wid, info in state.live.items():
        local = info["boot_id"] == boot and info["host"] == platform.node()
        terminal = (info["slurm"] or {}).get("job_id") in finished_jobs
        dead = local and not worker._alive(info)
        if not (terminal or dead):
            lease = Lease(pool, wid)
            generation = lease.generation()
            # A previous observer can crash between winning expiry and
            # publishing the loss. Even a one-shot recovery can finish it.
            if generation is not None:
                if seen is None:
                    continue
                marker, since = seen.get(wid, (None, None))
                if marker != generation:
                    seen[wid] = generation, time.monotonic()
                    continue
                if time.monotonic() - since < state.manifest["lease_seconds"]:
                    continue
                if not lease.advance(generation, expire=True):
                    continue
        if dead and not terminal:
            # Parent death interrupts the payload. Give a finishing wrapper a
            # bounded interval to publish its diagnostic or successful result.
            tokens = [a["token"] for a in state.running.values() if a["worker"] == wid]
            until = time.monotonic() + min(
                state.manifest["execution"]["grace_ns"] / SECOND,
                state.manifest["lease_seconds"] / 4,
            )
            while time.monotonic() < until and any(not pool.result(t).exists() for t in tokens):
                time.sleep(0.01)
            journal.refresh()
        while wid in state.live:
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

    # Followers can fence a lost ticket but never control another queue's steps.
    if foreign:
        return
    # Only a committed outcome authorizes cleanup. A late heartbeat may
    # have kept the worker and its step alive.
    if cleanup is not None:
        cleanup(state.unfinished_steps)
    else:
        for a in state.unfinished_steps:
            job = state.workers[a["worker"]]["slurm"]
            _release_step(
                _step_args(pool, state, a), job.get("cluster"), job["job_id"] in finished_jobs
            )


def _release_step(step, cluster, ended):
    if not step[0].exists():
        return
    local = os.environ.get("SLURM_CLUSTER_NAME")
    if not ended and (
        not cluster or not submissions._single_cluster(cluster) or (local and cluster != local)
    ):
        ranks.withdraw(step[0])
        return
    # Login hosts often lack SLURM_CLUSTER_NAME. Never use an unrelated
    # default queue for a job whose controller we know.
    clusters = submissions._clusters(cluster) if not ended and not local else []
    ranks.release(*step, cancel=not ended, clusters=clusters)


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


def host_numa(root="/sys/devices/system/node"):
    """Map each online NUMA node to its CPUs. A kernel without NUMA support lists none."""
    nodes = {}
    for path in Path(root).glob("node[0-9]*"):
        try:
            text = (path / "cpulist").read_text().strip()
        except FileNotFoundError:
            continue
        cpus = []
        for part in filter(None, text.split(",")):
            low, _, high = part.partition("-")
            cpus.extend(range(int(low), int(high or low) + 1))
        nodes[int(path.name[4:])] = cpus
    return nodes


def numa_layout(cpus, nodes):
    """Group CPUs as ``[[node, [cpu, ...]], ...]``. Without NUMA data all share node 0."""
    cpus = set(cpus)
    if not nodes:
        return [[0, sorted(cpus)]]
    layout = [[n, sorted(cpus & set(nodes[n]))] for n in sorted(nodes)]
    layout = [entry for entry in layout if entry[1]]
    require(
        sorted(c for _, group in layout for c in group) == sorted(cpus),
        "CPU outside the host NUMA layout",
        "cpu_placement",
    )
    return layout


def pick_cpus(allowed, count, nodes):
    """Choose a worker's CPUs on as few NUMA nodes as possible, using the task rule."""
    layout = numa_layout(allowed, nodes)
    take = split([len(group) for _, group in layout], count, False)
    if take is None:
        return None
    return sorted(c for (_, group), n in zip(layout, take) for c in group[:n])


def _numa_nodes(numa):
    """A launcher may pass the host layout it used to choose this worker's CPUs."""
    if numa is None:
        return host_numa()
    require(
        isinstance(numa, list)
        and all(
            isinstance(e, list)
            and len(e) == 2
            and type(e[0]) is int
            and e[0] >= 0
            and isinstance(e[1], list)
            and all(type(c) is int and c >= 0 for c in e[1])
            for e in numa
        )
        and len({e[0] for e in numa}) == len(numa),
        "Invalid NUMA layout",
        "cpu_placement",
    )
    return {n: cpus for n, cpus in numa}


def _allocation(state, worker_class, cpus, devices, seconds, numa=None):
    wc = state.classes[worker_class]
    require(
        wc.python in (None, sys.executable),
        f"Start the {worker_class} worker with {wc.python}",
        "placement_mismatch",
    )
    allowed = os.sched_getaffinity(0)
    if mask := state.policy.cpus():
        allowed &= set(mask)
    nodes = _numa_nodes(numa)
    if cpus is None:
        cpus = pick_cpus(allowed, wc.cores, nodes) or []
    cpus = sorted(cpus)
    require(
        set(cpus) <= allowed and len(set(cpus)) == len(cpus) == wc.cores,
        "Requested CPUs outside the worker allocation",
        "cpu_placement",
    )
    layout = numa_layout(cpus, nodes)
    require(
        wc.numa_cores is None or max(len(group) for _, group in layout) >= wc.numa_cores,
        f"Worker CPUs span NUMA nodes and provide fewer than {wc.numa_cores} on any one",
        "cpu_placement",
    )
    if devices is None:
        devices = payload.inherited_devices(os.environ.get("CUDA_VISIBLE_DEVICES"))[: wc.gpu]
    require(len(devices) == wc.gpu, "Worker missing assigned GPUs", "cuda_placement")
    payload.environment(
        len(cpus), devices, thread_variables=state.manifest["execution"]["thread_variables"]
    )
    os.environ["CUDA_VISIBLE_DEVICES"] = ",".join(devices) or "-1"
    facts = state.policy.override(
        placement={**state.policy.placement, "cpus": cpus},
        record=[k for k in state.policy.record if k not in observers.PER_TASK],
    ).observe()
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
    extra = {}
    if wc.nodes > 1:
        require(
            job is not None
            and job.get("nodes") == wc.nodes
            and job.get("tasks", wc.nodes) == wc.nodes,
            f"Worker class {worker_class} needs a Slurm job of {wc.nodes} nodes, one task each",
            "placement_mismatch",
        )
        extra["launcher"] = ranks.find_launcher()
    pid = os.getpid()
    me = worker._identity(pid)
    return {
        **extra,
        "class": worker_class,
        "python": sys.executable,
        "pid": pid,
        "host": platform.node(),
        "slurm": job,
        "boot_id": me["boot_id"],
        "start_ticks": me["start_ticks"],
        "facts": facts,
        "cpus": cpus,
        "numa": layout,
        "devices": devices,
        "memory": memory,
        "cuda_order": os.environ.get("CUDA_DEVICE_ORDER") if devices else None,
        "start_mono": time.monotonic_ns(),
        "duration_ns": seconds * SECOND,
    }


def _launch(pool, state, name, log):
    a = state.running[name]
    data = {
        "directory": str(pool.directory),
        "claim": a,
        "parent": os.getpid(),
        "execution": state.manifest["execution"],
    }
    if a["action"] == "expand":
        data.update(
            task=asdict(state.tasks[name]),
            outputs=state.nodes[name]["outputs"],
            expand=pool.manifest["expand"],
            max_tasks=pool.manifest["max_tasks"],
        )
    elif "launch" in a["request"]["conditions"]:
        # The payload's own environment is fixed. Only srun learns the job.
        task = state.tasks[name]
        data["slurm"] = {
            "observe": {
                "names": ranks.observed_names(state.policy, task),
                "probes": task.probes or {},
            },
            "job_id": state.workers[a["worker"]]["slurm"]["job_id"],
            "installed": state.classes[state.workers[a["worker"]]["class"]].installed,
            "srun_env": ranks.srun_environment(),
        }
    if a["action"] == "execute" and ("storage_limit" in a or a.get("compute_limited")):
        channel, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
        with child:
            data["limits_fd"] = child.fileno()
            try:
                return _spawn(data, log, child=True), channel
            except BaseException:
                channel.close()
                raise
    return _spawn(data, log, child=True), None


def _stop(proc, grace=2):
    if proc.poll() is None:
        proc.terminate()
        _reap(proc, grace)


def _reap(proc, grace):
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _claim(state, name, token):
    """The claim that owns ``token``, also after it finished."""
    a = state.running.get(name)
    if a and a["token"] == token:
        return a
    return next((c for c in state.nodes[name]["attempts"] if c["token"] == token), None)


def _step_args(pool, state, a):
    """Snapshot the step identity before handing cleanup to a background thread."""
    w = state.workers[a["worker"]]
    return (
        ranks.step_folder(pool.directory, a["token"]),
        dict(w["launcher"]),
        w["slurm"]["job_id"],
        a["request"]["conditions"]["launch"]["nodes"],
        ranks.srun_environment(),
    )


def _shutdown(cleaner, pool, state, claim, proc):
    """Signal now. Only waiting and step cleanup run outside the journal loop."""
    multi = claim and claim["action"] == "execute" and "launch" in claim["request"]["conditions"]
    if proc.poll() is None:
        proc.terminate()
    step = _step_args(pool, state, claim) if multi else None

    def finish():
        _reap(proc, ranks.STOP_SECONDS if step else 2)
        if step:
            ranks.release(*step)
            return not step[0].exists()
        return True

    return cleaner.submit(finish)


def _poll(pool, journal, processes, abort, cleaner, stopping):
    state = journal.state
    for token, (name, proc, channel) in list(processes.items()):
        a = state.running.get(name)
        current = a and token == a["token"]
        if channel is not None and not current:
            # A fenced wrapper can never receive another grant. Wake a pending
            # capture before waiting for shutdown, even if it already started.
            channel.close()
        if token in stopping:
            cause, future = stopping[token]
            if not future.done():
                # Interrupted commands can still capture diagnostics. Keep
                # serving storage for the owner until the wrapper has exited.
                if channel is not None and current:
                    budget.service(channel, journal, a)
                continue
            if channel is not None:
                channel.close()
            if not future.result() and current and state.workers[a["worker"]]["state"] == "active":
                # Never reuse CPUs that may still belong to a live step.
                drain = {
                    "op": "drain",
                    "worker": a["worker"],
                    "at": time.time_ns(),
                    "reason": "step cleanup failed",
                }
                if not journal.append(drain):
                    continue
            if not current:
                del stopping[token], processes[token]
                continue
        else:
            now = time.monotonic_ns()
            cause = abort if current else "lost"
            if not cause and a["action"] == "expand":
                if now >= a["mono"] + a["timeout_ms"] * budget.MS:
                    cause = "timeout"
                elif state.budget.extra_ms(state, a, now) and budget.request(journal, a) is None:
                    continue
            if not cause and proc.poll() is None:
                if channel is not None:
                    budget.service(channel, journal, a, now)
                continue
            # Keep the claim occupied until the wrapper or its fallback
            # cleanup has stopped the step. Other claims can drain together.
            if cause or (
                a["action"] == "execute"
                and "launch" in a["request"]["conditions"]
                and ranks.step_folder(pool.directory, token).exists()
            ):
                claim = a if current else _claim(state, name, token)
                stopping[token] = (cause, _shutdown(cleaner, pool, state, claim, proc))
                continue
            if channel is not None:
                channel.close()
        result = _result(pool, token)
        if _done(journal, name, result, missing=cause or "lost"):
            stopping.pop(token, None)
            del processes[token]


def _holding(state, wid, w, pending, local_classes=None):
    """Stay for work pinned to this allocation while the pool can still progress."""
    if not (state.local or state.expanding) or state.stopped:
        return False
    available = planning.available_ns(state, w, time.monotonic_ns() - w["start_mono"])
    if not any(
        name in state.expanding or state.tasks[name].resources.seconds * SECOND <= available
        for name in locality.held(state).get(wid, ())
    ):
        return False
    if state.running or pending:
        return True
    # A parent can be ready before the next submitter poll. Hold the
    # allocation across this gap only if another worker can make progress.
    plan = planning.plan(state, local_classes=local_classes)
    return bool(plan["launch"] or any(owner != wid for owner, _ in plan["starts"]))


def work(
    pool,
    worker_class,
    *,
    cpus=None,
    devices=None,
    seconds=None,
    numa=None,
    local_classes=None,
    worker_id=None,
):
    """Run until completion, retirement or drain. Called in a dedicated allocation process."""
    journal = pool.journal()
    state = journal.refresh(check=True)
    require(worker_class in state.classes, f"Unknown worker class {worker_class}")
    info = _allocation(state, worker_class, cpus, devices, seconds, numa)
    wid = worker_id or secrets.token_hex(16)
    event = {"op": "join", "at": time.time_ns(), "worker": wid, "info": info}
    deadline = info["start_mono"] + info["duration_ns"]
    processes, stopping, seen = {}, {}, {}
    ledger = []
    mixed = len(state.classes) > 1
    lease = state.manifest["lease_seconds"]
    pulse, generation = Lease(pool, wid), 0
    # A follower rechecks a producer at the recovery cadence, not every poll.
    waits = sharing.Waits(min(0.25, lease / 4))
    heartbeat, last_work, sweep = time.monotonic(), time.monotonic(), 0
    last_progress = last_work
    next_plan, planned_head = 0, None
    peer_steps = []

    def cleanup(steps):
        # Schedule each committed failure once per worker. Another peer
        # or a later sync can retry a failed request.
        for a in steps[len(peer_steps) :]:
            cluster = state.workers[a["worker"]]["slurm"].get("cluster")
            step = _step_args(pool, state, a)
            peer_steps.append(cleaner.submit(_release_step, step, cluster, False))

    with (
        _signals() as signals,
        ThreadPoolExecutor() as cleaner,
        (pool.directory / "logs" / f"{wid}.log").open("xb", buffering=0) as log,
    ):
        recover(pool, journal, cleanup=cleanup)
        while True:
            if state.stopped:
                return {"state": "exited", "reason": "pool stopped before admission"}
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
                if signals - {signal.SIGUSR1} or (
                    state.cancellation and state.cancellation["force"]
                ):
                    abort = "interrupted"
                _poll(pool, journal, processes, abort, cleaner, stopping)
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
                    if not pulse.advance(generation):
                        break  # a peer won expiry and will journal the loss
                    generation += 1
                    heartbeat = now
                    continue
                if now >= sweep:
                    recover(pool, journal, seen=seen, cleanup=cleanup)
                    if mixed:
                        ledger = submissions._read(pool)
                    sweep = now + min(0.25, lease / 4)
                    continue
                if ledger:
                    # A queued job can join between sweeps. Count it once
                    # against this exact journal prefix or peers may drain
                    # because the pool appears to exceed its allocation cap.
                    pending, _ = submissions._pending(
                        pool.manifest, state.workers, ledger, state.budget.max_allocations
                    )
                else:
                    pending = ()
                if state.running or pending:
                    last_progress = now
                # Pipe draining and shutdown need short polls. Rebuilding the
                # graph needs a new event, a supplier change or a timer tick.
                head = journal.head, tuple(pending)
                if head == planned_head and now < next_plan:
                    time.sleep(0.01 if processes else 0.03)
                    continue
                planned_head = head
                next_plan = now + min(0.25, lease / 4)
                offer, waiting = None, False
                if w["state"] == "active" and not state.complete:
                    offer, waiting = sharing.propose(journal, wid, pending, waits)
                if offer:
                    # Re-read supplier intent before relinquishing a class seat.
                    # A concurrent worker change also invalidates this proposal
                    # through the ordinary journal compare-and-append.
                    if offer["op"] == "drain" and mixed:
                        latest = submissions._read(pool)
                        if latest != ledger:
                            ledger = latest
                            planned_head = None
                            continue
                    if journal.append(offer) and offer["op"] == "start":
                        name = offer["task"]
                        journal.refresh()
                        if state.running.get(name, {}).get("token") != offer["token"]:
                            continue
                        processes[offer["token"]] = (name, *_launch(pool, state, name, log))
                    last_progress = last_work = now
                    continue
                if not processes and not waiting:
                    reason = None
                    if state.complete:
                        reason = "complete"
                    elif w["state"] == "draining":
                        reason = "drained"
                    else:
                        idle = now - last_work >= state.manifest["idle_seconds"]
                        if (
                            state.ready
                            and not state.running
                            and not pending
                            and (not state.waiting or idle)
                        ):
                            reason = "no compatible work"
                        elif idle and (len(state.live) > 1 or pending):
                            reason = "idle"
                        # A standalone worker has no guarantee that a
                        # submitter will ever supply the proposed class.
                        unattended = (
                            local_classes is None
                            and w["slurm"] is None
                            and now - last_progress >= max(lease, state.manifest["idle_seconds"])
                        )
                        if (
                            reason
                            and not unattended
                            and _holding(state, wid, w, pending, local_classes)
                        ):
                            reason = None
                    if reason and journal.append(
                        {"op": "leave", "worker": wid, "at": time.time_ns(), "reason": reason}
                    ):
                        break
                time.sleep(0.01 if processes else 0.03)
        finally:
            for token, (name, proc, channel) in processes.items():
                if channel is not None:
                    channel.close()
                if token not in stopping:
                    claim = _claim(state, name, token)
                    stopping[token] = (None, _shutdown(cleaner, pool, state, claim, proc))
            for _, future in stopping.values():
                future.result()
            for future in peer_steps:
                future.result()
    return {"worker": wid, **state.workers[wid]}
