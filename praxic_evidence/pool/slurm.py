"""Submit long-lived pool workers from a login host. Never submit from a worker.

One locked ledger covers cooperating submitters for this pool. An intent is
durable before sbatch. Only a terminal accounting row for the matching job
can free a slot. The workers and read-only reports never need the lock.
"""

import fcntl
import json
import math
import os
import re
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from itertools import pairwise
from pathlib import Path

from ..records import nonempty, require
from ..store import Error, canonical, digest, parse
from .journal import commit, read

_TERMINAL = {
    "BOOT_FAIL",
    "CANCELLED",
    "COMPLETED",
    "DEADLINE",
    "FAILED",
    "NODE_FAIL",
    "OUT_OF_MEMORY",
    "PREEMPTED",
    "REVOKED",
    "TIMEOUT",
}
_CLOSED = _TERMINAL | {"NOT_SUBMITTED"}
_STATES = _TERMINAL | {
    "COMPLETING",
    "CONFIGURING",
    "PENDING",
    "REQUEUED",
    "REQUEUE_FED",
    "REQUEUE_HOLD",
    "RESIZING",
    "RESV_DEL_HOLD",
    "RUNNING",
    "SIGNALING",
    "SPECIAL_EXIT",
    "STAGE_OUT",
    "STOPPED",
    "SUSPENDED",
    "TRANSITIONING",
}
_ALIVE = _STATES - _TERMINAL
# With --no-requeue these never return to PENDING, so only a signal can reach them.
_STARTED = {
    "COMPLETING",
    "CONFIGURING",
    "RESIZING",
    "RUNNING",
    "SIGNALING",
    "STAGE_OUT",
    "STOPPED",
    "SUSPENDED",
}
_ACTIONS = {"withdraw", "signal", "force"}
_SOURCE = str(Path(__file__).resolve().parents[2])
_BOOTSTRAP = (
    "import sys; sys.path.insert(0,sys.argv.pop(1)); "
    "from praxic_evidence.cli import main; raise SystemExit(main())"
)


def _read(pool):
    folder = pool.directory / "slurm"
    # Read the initialization marker first. A concurrent creator publishes
    # the ledger before setting the marker.
    lock = folder / "submit.lock"
    opened = lock.exists() and lock.stat().st_size
    try:
        ledger = parse(read(folder / "jobs.json"))
    except FileNotFoundError:
        if opened:
            raise Error("corrupt", "Missing Slurm ledger for a previously opened pool") from None
        return []
    require(
        isinstance(ledger, dict)
        and isinstance(ledger.get("jobs"), list)
        and ledger.get("digest") == digest(canonical([pool.submission, ledger["jobs"]])),
        "Slurm submission ledger changed or belongs to another pool",
        "corrupt",
    )
    return ledger["jobs"]


def _save(pool, jobs):
    path = pool.directory / "slurm/jobs.json"
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        pending = Path(tmp) / path.name
        with pending.open("wb") as stream:
            stream.write(
                canonical({"digest": digest(canonical([pool.submission, jobs])), "jobs": jobs})
            )
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def claim_controller(pool):
    """Keep both flock domains on one host, even on a mount with node-local locks."""
    path = pool.directory / ".controller-host"
    host = socket.gethostname()
    try:
        owner = parse(read(path))
    except FileNotFoundError:
        # Two login nodes can both observe an empty directory. Only the
        # winner of the same atomic link used for journal writes may proceed.
        if commit(path, canonical(host)):
            return
        owner = parse(read(path))
    require(nonempty(owner), "Invalid pool controller host", "corrupt")
    require(owner == host, f"Run pool control commands on {owner}", "pool_busy")


@contextmanager
def supplier(pool, *, local):
    """Exclude competing launches on the submission host without blocking ledger updates.

    A local launcher owns unjoined subprocesses that have no journal entry yet.
    Slurm submitters can share this lock because the ledger serializes sbatch.
    """
    claim_controller(pool)
    mode = fcntl.LOCK_EX if local else fcntl.LOCK_SH
    with (pool.directory / ".supplier.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Error("pool_busy", "Another supplier is launching workers") from None
        yield


@contextmanager
def _locked(pool):
    claim_controller(pool)
    folder = pool.directory / "slurm"
    folder.mkdir(exist_ok=True)
    with (folder / "submit.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        jobs = _read(pool)
        if os.fstat(lock.fileno()).st_size == 0:
            _save(pool, jobs)
            # Later absence of the ledger must never reset a previously spent budget.
            lock.write("initialized")
            lock.flush()
            os.fsync(lock.fileno())
        yield jobs


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}")
# Node feature expressions: names joined by &, |, counts and brackets.
_FEATURES = re.compile(r"[A-Za-z0-9_.()\[][A-Za-z0-9_.&|,:*()\[\]-]{0,1023}")


def check_class(wc):
    """Each option becomes one sbatch argument. Reject values sbatch could misread."""
    require(type(wc.installed) is bool, f"Invalid installed option for worker class {wc.name}")
    for field in ("account", "qos", "gpu_type"):
        value = getattr(wc, field)
        require(
            value is None or (isinstance(value, str) and _NAME.fullmatch(value)),
            f"Invalid Slurm {field} for worker class {wc.name}",
        )
    require(
        wc.constraint is None
        or (isinstance(wc.constraint, str) and _FEATURES.fullmatch(wc.constraint)),
        f"Invalid Slurm constraint for worker class {wc.name}",
    )
    require(
        type(wc.exclusive_node) is bool,
        f"Invalid Slurm exclusive_node for worker class {wc.name}",
    )
    require(
        wc.gpu_type is None or wc.gpu,
        f"Worker class {wc.name} names a GPU type without GPUs",
    )
    require(
        type(wc.gpus_per_task) is bool and (not wc.gpus_per_task or wc.gpu),
        f"Invalid Slurm gpus_per_task for worker class {wc.name}",
    )


def _allocation_v1(manifest, directory, worker_class, name):
    """The resource and placement options of a version 1 Slurm submission."""
    spec = manifest["classes"][worker_class]
    nodes = spec.get("nodes", 1)
    options = {
        "no-requeue": None,
        "nodes": str(nodes),
        "ntasks": str(nodes),
        "job-name": name,
        "cpus-per-task": str(spec["cores"]),
        "time": str(math.ceil(spec["walltime"] / 60)),
        "chdir": str(directory),
    }
    if nodes > 1:
        options["ntasks-per-node"] = "1"
    memory = spec["memory"]
    if manifest.get("slurm_memory") == "per_cpu":
        per_cpu = (memory + spec["cores"] - 1) // spec["cores"]
        options["mem-per-cpu"] = f"{per_cpu}M"
    else:
        options["mem"] = f"{memory}M"
    if spec["gpu"]:
        kind = spec.get("gpu_type")
        option = "gpus-per-task" if spec.get("gpus_per_task") else "gpus"
        options[option] = f"{kind}:{spec['gpu']}" if kind else str(spec["gpu"])
    if partition := manifest.get("partitions", {}).get(worker_class):
        options["partition"] = partition
    for field in ("account", "qos", "constraint"):
        if value := spec.get(field):
            options[field] = value
    if spec.get("exclusive_node"):
        options["exclusive"] = None
    return options


def _arguments(manifest, directory, worker_class, name):
    options = _allocation_v1(manifest, directory, worker_class, name)
    walltime = manifest["classes"][worker_class]["walltime"]
    return [
        "sbatch",
        "--parsable",
        *(f"--{k}={v}" if v is not None else f"--{k}" for k, v in options.items()),
        f"--signal=B:USR1@{min(60, max(1, walltime // 10))}",
        "--output=slurm/%j.log",
    ]


def _matches_launch(job, manifest, directory):
    """Validate the saved transcript without invoking today's launch formatter."""
    command, worker = job["command"], job["worker_command"]
    cls = job["class"]
    spec = manifest["classes"][cls]
    if not (
        type(job.get("launch_version")) is int
        and job["launch_version"] == 1
        and isinstance(command, list)
        and command[:1] == ["sbatch"]
        and isinstance(worker, list)
        and worker
        and all(isinstance(arg, str) for arg in command + worker)
        and job.get("launch_digest") == digest(canonical([command, worker]))
        and Path(worker[0]).is_absolute()
        and spec.get("python") in (None, worker[0])
        and worker[-5:] == ["pool", "worker", str(directory), "--class", cls]
    ):
        return False
    invocation = worker[1:-5]
    if "-I" not in invocation:
        return False
    if spec.get("installed"):
        if "-c" in invocation or ("-m", "praxic_evidence") not in pairwise(invocation):
            return False
    elif "-c" not in invocation:
        return False
    options = {}
    for arg in command[1:]:
        key, sep, value = arg.removeprefix("--").partition("=")
        if not arg.startswith("--") or key in options:
            return False
        options[key] = value if sep else None
    # Logging, warning timing and reply format do not define the allocation.
    for key in ("output", "signal", "parsable"):
        options.pop(key, None)
    return options == _allocation_v1(manifest, directory, cls, job["name"])


def _launch(pool, jobs, worker_class):
    name = "px-" + secrets.token_hex(12)
    args = _arguments(pool.manifest, pool.directory.resolve(), worker_class, name)
    spec = pool.manifest["classes"][worker_class]
    entry = ["-m", "praxic_evidence"] if spec.get("installed") else ["-c", _BOOTSTRAP, _SOURCE]
    cmd = [
        spec.get("python") or sys.executable,
        "-I",
        "-B",
        *entry,
        "--json",
        "pool",
        "worker",
        str(pool.directory.resolve()),
        "--class",
        worker_class,
    ]
    script = "#!/bin/sh\nexec " + shlex.join(cmd) + "\n"
    job = {
        "name": name,
        "class": worker_class,
        "job_id": None,
        "state": "UNKNOWN",
        "submitted_ns": time.time_ns(),
        "launch_version": 1,
        "launch_digest": digest(canonical([args, cmd])),
        "command": args,
        "worker_command": cmd,
    }
    jobs.append(job)
    _save(pool, jobs)
    # Inherited SBATCH_ARRAY_INX could turn one intent into many allocations.
    env = {k: v for k, v in os.environ.items() if not k.startswith("SBATCH_")}
    try:
        proc = subprocess.run(
            args,
            check=False,
            input=script,
            text=True,
            capture_output=True,
            env=env,
            timeout=60,
            errors="replace",
        )
    except (FileNotFoundError, PermissionError) as exc:  # could not exec sbatch
        job.update(state="NOT_SUBMITTED", error=str(exc))
    except (OSError, subprocess.TimeoutExpired) as exc:
        job["error"] = str(exc)
    else:
        match = re.fullmatch(r"([1-9][0-9]{0,19})(?:;([^\s;]+))?", proc.stdout.strip())
        if not proc.returncode and match and _single_cluster(match[2]):
            job["cluster"] = match[2]
            ident = int(match[1])
            # Worker recovery uses numeric IDs. Never conflate allocations
            # when two controllers happen to return the same number.
            if any(j["job_id"] == ident for j in jobs):
                job["error"] = f"Slurm job ID {ident} already tracked in this pool"
            else:
                job.update(state="SUBMITTED", job_id=ident)
        else:
            job["error"] = f"sbatch exit {proc.returncode}: {proc.stderr or proc.stdout}"[:2048]
    _save(pool, jobs)
    return job["state"]


def _valid_exit_code(code):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{1,3}:[0-9]{1,3}", code):
        return False
    return all(int(part) <= 255 and str(int(part)) == part for part in code.split(":"))


def _single_cluster(cluster):
    return cluster is None or (
        isinstance(cluster, str) and _NAME.fullmatch(cluster) and cluster.lower() != "all"
    )


def _clusters(cluster):
    require(_single_cluster(cluster), "Invalid Slurm cluster", "corrupt")
    return [f"--clusters={cluster}"] if cluster else []


def _run(args, timeout):
    # These variables could add filters or prompts, or redirect a command to another cluster.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SCANCEL_", "SQUEUE_", "SACCT_", "SCONTROL_"))
        and k != "SLURM_CLUSTERS"
    }
    return subprocess.run(
        args,
        check=False,
        text=True,
        capture_output=True,
        timeout=timeout,
        errors="replace",
        env=env,
    )


def _json_row(job, data):
    ident = job["job_id"]
    try:
        if data.get("errors") or not isinstance(data["jobs"], list) or len(data["jobs"]) != 1:
            return None
        row = data["jobs"][0]
        if (
            type(row["job_id"]) is not int
            or row["job_id"] != ident
            or row["name"] != job["name"]
            or type(row["user_id"]) is not int
            or row["user_id"] != os.getuid()
            or (job.get("cluster") and job["cluster"] != row["cluster"])
        ):
            return None
        states = row["job_state"]
        if (
            not isinstance(states, list)
            or not states
            or not all(isinstance(s, str) for s in states)
        ):
            return None
        state = states[0] if len(states) == 1 else "TRANSITIONING"
        exit_code = row["exit_code"]
        code = exit_code["return_code"]
        sig = exit_code["signal"]["id"]
        if (
            any(type(v["number"]) is not int or v.get("infinite") for v in (code, sig))
            or any(v.get("set") is False and v["number"] for v in (code, sig))
            or (state == "COMPLETED" and code["set"] is not True)
        ):
            return None
        status = f"{code['number']}:{sig['number']}"
        if state not in _STATES or not _valid_exit_code(status):
            return None
        return ident, state, status, "scontrol"
    except (KeyError, AttributeError, IndexError, TypeError, ValueError):
        return None


def _controller_lines(text, cluster):
    """Allow one optional banner only for the cluster explicitly queried."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and lines[0].startswith("CLUSTER:"):
        if not cluster or lines[0].split() != ["CLUSTER:", cluster]:
            return []
        return lines[1:]
    return lines


_PLAIN = {"JobId", "JobName", "UserId", "JobState", "ExitCode"}


def _plain_row(job, text):
    """Parse ``scontrol --oneliner show job``. A repeated key could hide a second record."""
    lines = _controller_lines(text, job.get("cluster"))
    if len(lines) != 1:
        return None
    fields = {}
    for token in lines[0].split():
        key, sep, value = token.partition("=")
        if sep and key in _PLAIN:
            if key in fields:
                return None
            fields[key] = value
    if fields.keys() != _PLAIN:
        return None
    user = re.fullmatch(r"[^()\s]*\(([0-9]{1,10})\)", fields["UserId"])
    if (
        fields["JobId"] != str(job["job_id"])
        or fields["JobName"] != job["name"]
        or not user
        or int(user[1]) != os.getuid()
        or fields["JobState"] not in _STATES
    ):
        return None
    return job["job_id"], fields["JobState"], fields["ExitCode"], "scontrol"


def _controller(job):
    """Ask the same controller for plain text when JSON is unavailable or unusable."""
    ident = str(job["job_id"])
    clusters = _clusters(job.get("cluster"))
    try:
        reply = _run(["scontrol", *clusters, "--json", "show", "job", ident], 30)
        if not reply.returncode:
            data = json.loads(reply.stdout)
            if row := _json_row(job, data):
                return row
    except (ValueError, subprocess.TimeoutExpired):
        pass
    reply = _run(["scontrol", *clusters, "--oneliner", "show", "job", ident], 30)
    return None if reply.returncode else _plain_row(job, reply.stdout)


def _queue(waiting):
    """squeue reports no exit code, so it only confirms that a job is still alive."""
    jobs = {j["job_id"]: j for j in waiting}
    if not jobs:
        return {}
    cluster = waiting[0].get("cluster")
    args = [
        "squeue",
        *_clusters(cluster),
        "--noheader",
        "--states=all",
        "--jobs=" + ",".join(map(str, jobs)),
        "--format=%i|%j|%T|%U",
    ]
    try:
        proc = _run(args, 60)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode:
        return {}
    rows = {}
    for line in _controller_lines(proc.stdout, cluster):
        fields = line.split("|")
        if (
            len(fields) != 4
            or not re.fullmatch("[1-9][0-9]{0,19}", fields[0])
            or int(fields[0]) not in jobs
            or int(fields[0]) in rows
        ):
            return {}
        rows[int(fields[0])] = fields[1:]
    matches = {}
    for ident, (name, state, user) in rows.items():
        if name == jobs[ident]["name"] and user == str(os.getuid()) and state in _ALIVE:
            matches[name] = [(ident, state, None, "squeue")]
    return matches


def _controller_rows(waiting, failure):
    """Clusters without accounting, or rows not yet in accounting, can still be confirmed.

    Only query our own known IDs. A purged job, ambiguous reply, or one
    still in COMPLETING cannot authorize a replacement. Tools are only
    required when accounting itself failed.
    """
    matches = _queue(waiting)
    for job in waiting:
        if job["name"] in matches:
            continue
        try:
            row = _controller(job)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if failure:
                raise Error("slurm_accounting", f"{failure}. scontrol failed: {exc}") from exc
            continue
        if row:
            matches[job["name"]] = [row]
    return matches


def _sacct(args):
    """Return rows by name, a failure message, and whether the reply was clean."""
    try:
        proc = _run(args, 60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, f"sacct unavailable: {exc}", False
    if proc.returncode:
        return {}, f"sacct exit {proc.returncode}: {proc.stderr[:2048]}", False
    matches, seen = {}, set()
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.strip().split("|")
        # A partial or contradictory row could be a second record of a job
        # we would otherwise release. Keep all seats until a clean reply.
        if len(fields) != 4 or not re.fullmatch("[1-9][0-9]{0,19}", fields[0]):
            return {}, None, False
        ident, name, state, code = fields
        if ident in seen:
            return {}, None, False
        seen.add(ident)
        if re.fullmatch("CANCELLED by [0-9]+", state):
            state = "CANCELLED"
        matches.setdefault(name, []).append((int(ident), state, code, "sacct"))
    return matches, None, True


def _consistent(workers, name, ident):
    """A worker may have joined even though the submitter never received its ID."""
    for worker in workers.values():
        job = worker["slurm"]
        if not job:
            continue
        same_name = job.get("name") == name
        same_id = job["job_id"] == ident
        if same_name != same_id:
            return False
    return True


def _query(waiting):
    """Query one cluster per batch. Only a scoped reply can identify a job."""
    args = [
        "sacct",
        *_clusters(waiting[0].get("cluster")),
        "--allocations",
        "--noheader",
        "--parsable2",
        "--format=JobIDRaw,JobName%64,State%32,ExitCode",
    ]
    if any(j["job_id"] is None for j in waiting):
        # Lost the sbatch response. Search by our unique name as far back as the intent.
        start = min(j["submitted_ns"] for j in waiting) // 10**9 - 86400
        args += [
            "--name=" + ",".join(j["name"] for j in waiting),
            "--starttime=" + time.strftime("%Y-%m-%d", time.localtime(start)),
        ]
    else:
        args.append("--jobs=" + ",".join(str(j["job_id"]) for j in waiting))
    matches, failure, clean = _sacct(args)
    if failure or clean:
        # Absence from sacct may be accounting lag. The controller may still know the job.
        known = [j for j in waiting if j["job_id"] is not None and j["name"] not in matches]
        if known:
            matches.update(_controller_rows(known, failure))
    return matches


def _refresh(pool, jobs, journal=None):
    """Check exact IDs and unique names. Absence from sacct never proves termination."""
    waiting = [j for j in jobs if j["state"] not in _CLOSED]
    groups = defaultdict(list)
    for job in waiting:
        groups[job.get("cluster")].append(job)
    by_cluster = {cluster: _query(group) for cluster, group in groups.items()}
    missing_id = any(j["job_id"] is None for j in waiting)
    workers = pool.status(_journal=journal)["workers"] if missing_id else {}
    confirmed = True
    changed = False
    for job in waiting:
        rows = by_cluster[job.get("cluster")].get(job["name"], [])
        if len(rows) != 1 or job["job_id"] not in (None, rows[0][0]):
            confirmed = False
            continue
        ident, state, code, source = rows[0]
        if (
            state not in _STATES
            or (code is None and state not in _ALIVE)
            or (code is not None and not _valid_exit_code(code))
            or (job["job_id"] is None and not _consistent(workers, job["name"], ident))
            or any(other is not job and other["job_id"] == ident for other in jobs)
        ):
            confirmed = False
            continue
        if (job["job_id"], job["state"], job.get("exit_code"), job.get("observed_by")) != rows[0]:
            job.update(job_id=ident, state=state, exit_code=code, observed_by=source)
            changed = True
        if pool.manifest.get("sharing") and state in _ALIVE - _STARTED:
            # A waiting follower can distinguish an actively confirmed queue
            # from an abandoned ledger without contacting this controller.
            job["queue_check_ns"] = time.time_ns()
            changed = True
    if changed:
        _save(pool, jobs)
    return confirmed


def reconcile(pool, name, *, job_id=None, reason):
    """Attach an investigated job ID, or confirm there was no submission.

    Only use job_id=None after checking with the scheduler. This decision
    never launches work. A separately requested submit can then continue.
    """
    require(nonempty(reason), "Record how the ambiguous submission was investigated")
    with _locked(pool) as jobs:
        job = next((j for j in jobs if j["name"] == name), None)
        require(job and job["state"] == "UNKNOWN", "No such ambiguous submission")
        if job_id is not None:
            require(type(job_id) is int and job_id > 0, "Invalid Slurm job ID")
            require(all(j["job_id"] != job_id for j in jobs), "Job ID already tracked")
        require(
            _consistent(pool.status()["workers"], name, job_id),
            "Decision contradicts a recorded Slurm worker",
        )
        job.update(
            state="NOT_SUBMITTED" if job_id is None else "SUBMITTED",
            job_id=job_id,
            reconciliation=reason,
        )
        _save(pool, jobs)
        return job


def accounting(pool, *, workers=None):
    """Cross-reference saved Slurm and worker records without running any command."""
    if workers is None:
        workers = pool.status()["workers"]
    return _report(_read(pool), workers)


def _report(jobs, workers):
    jobs = [dict(job) for job in jobs]
    report = {
        "jobs": jobs,
        "failed": [],
        "zero_work": [],
        "unknown": [],
        "outstanding": [],
        "cancelled": [],
    }
    by_job = {}
    for token, worker in workers.items():
        if ident := (worker["slurm"] or {}).get("job_id"):
            by_job.setdefault(ident, []).append(token)
    for job in jobs:
        tokens = by_job.get(job["job_id"], [])
        job.update(
            worker_tokens=tokens,
            completed=sum(workers[k]["completed"] for k in tokens),
            failed_attempts=sum(workers[k].get("failed_attempts", 0) for k in tokens),
        )
        state = job["state"]
        # Only a requested cancellation explains a CANCELLED job. An operator's does not.
        withdrawn = state == "CANCELLED" and bool(job.get("cancellations"))
        if withdrawn:
            report["cancelled"].append(job["name"])
        if state in _TERMINAL and not job["completed"]:
            report["zero_work"].append(job["name"])
        if (
            state == "NOT_SUBMITTED"
            or (
                state in _TERMINAL
                and not withdrawn
                and (state != "COMPLETED" or job["exit_code"] != "0:0")
            )
            or any(workers[k]["state"] in ("failed", "lost") for k in tokens)
            or any(workers[k].get("failed_tasks") for k in tokens)
            or (state in _TERMINAL and job["failed_attempts"] and not job["completed"])
        ):
            report["failed"].append(job["name"])
        if state == "UNKNOWN":
            report["unknown"].append(job["name"])
        if state not in _CLOSED:
            report["outstanding"].append(job["name"])
    return report


def _check_cancellations(job):
    requests = job.get("cancellations", [])
    # Ledger append order is authoritative. The wall clock can step back.
    require(
        isinstance(requests, list)
        and (not requests or type(job["job_id"]) is int)
        and all(
            isinstance(r, dict)
            and r.keys() <= {"at", "action", "observed", "exit", "error"}
            and isinstance(r.get("action"), str)
            and r["action"] in _ACTIONS
            and type(r.get("at")) is int
            and r["at"] > 0
            and isinstance(r.get("observed"), str)
            and r["observed"] in _ALIVE | {"SUBMITTED"}
            and (r.get("exit") is None or type(r["exit"]) is int)
            and (r.get("error") is None or isinstance(r["error"], str))
            for r in requests
        ),
        "Inconsistent Slurm cancellation",
        "corrupt",
    )


def verify(report, workers, manifest, directory, *, partial=False, max_allocations=None):
    """Reconstruct counts and check allocations without querying a live scheduler."""
    jobs = report["jobs"]
    require(
        canonical(report) == canonical(_report(jobs, workers)),
        "Inconsistent Slurm accounting totals",
        "corrupt",
    )
    names, ids, unresolved = set(), set(), set()
    for job in jobs:
        name, ident, cls = job["name"], job["job_id"], job["class"]
        require(
            re.fullmatch(r"px-[0-9a-f]{24}", name)
            and name not in names
            and cls in manifest["classes"]
            and _single_cluster(job.get("cluster"))
            and _matches_launch(job, manifest, directory)
            and type(job["submitted_ns"]) is int
            and job["submitted_ns"] > 0,
            "Inconsistent Slurm submission",
            "corrupt",
        )
        names.add(name)
        if partial and job["state"] == "UNKNOWN":
            require(ident is None, "Ambiguous submission already has a job ID", "corrupt")
            unresolved.add(name)
            _check_cancellations(job)
            continue
        require(_consistent(workers, name, ident), "Contradictory Slurm worker identity", "corrupt")
        _check_cancellations(job)
        if job["state"] == "NOT_SUBMITTED":
            require(
                ident is None and (job.get("error") or job.get("reconciliation")),
                "Unexplained missing job",
                "corrupt",
            )
            continue
        require(
            type(ident) is int
            and ident > 0
            and ident not in ids
            and (
                (
                    job["state"] in _TERMINAL
                    and job["observed_by"] in ("sacct", "scontrol")
                    and _valid_exit_code(job["exit_code"])
                )
                or (partial and job["state"] in _ALIVE | {"SUBMITTED"})
            ),
            "Unconfirmed or duplicate Slurm job",
            "corrupt",
        )
        ids.add(ident)
        for token in job["worker_tokens"]:
            worker = workers[token]
            require(
                worker["class"] == cls
                and worker["slurm"]["name"] == name
                and (not job.get("cluster") or worker["slurm"].get("cluster") == job["cluster"]),
                "Slurm worker belongs to a different allocation",
                "corrupt",
            )
    manual = sum(
        (w["slurm"] or {}).get("job_id") not in ids
        and (w["slurm"] or {}).get("name") not in unresolved
        for w in workers.values()
    )
    require(
        len(ids) + len(unresolved) + manual <= (max_allocations or manifest["max_allocations"]),
        "Exceeded lifetime allocation budget",
        "corrupt",
    )


def pending(pool, workers, max_allocations=None):
    """Count held slots and lifetime allocations using saved accounting only."""
    return _pending(pool.manifest, workers, _read(pool), max_allocations)


def replacements(pool, workers):
    """Submitted jobs that could still join for the first time."""
    joined = {w["slurm"]["job_id"] for w in workers.values() if w["slurm"]}
    return [
        j
        for j in _read(pool)
        if j["job_id"] is not None
        and j["job_id"] not in joined
        and j["state"] not in _CLOSED
        and not j.get("cancellations")
    ]


def limit_classes(manifest, launches, pending, workers):
    """A class cap counts queued and running allocations, including manual workers."""
    count = Counter(pending)
    count.update(w.get("class") for w in workers if w["state"] in ("active", "draining"))
    allowed = []
    for worker_class in launches:
        cap = manifest["classes"][worker_class].get("max_concurrent")
        if cap is None or count[worker_class] < cap:
            allowed.append(worker_class)
            count[worker_class] += 1
    return allowed


def check_admission(pool, state, info):
    """Prevent a manually started worker from spending a queued job's slot."""
    jobs = _read(pool)
    if not jobs:
        return
    job = info["slurm"]
    if job:
        for saved in jobs:
            if saved["job_id"] == job["job_id"] or saved["name"] == job.get("name"):
                require(
                    saved["state"] not in _CLOSED
                    and saved["job_id"] in (None, job["job_id"])
                    and saved["name"] == job.get("name")
                    and saved["class"] == info["class"]
                    and (not saved.get("cluster") or saved["cluster"] == job.get("cluster")),
                    "Worker does not match an open Slurm submission",
                    "placement_mismatch",
                )
                return
    queued, remaining = _pending(pool.manifest, state.workers, jobs, state.budget.max_allocations)
    require(
        remaining and len(state.live) + len(queued) < pool.manifest["allocation_limit"],
        "Slurm submissions already reserve the available allocations",
        "pool_busy",
    )
    require(
        limit_classes(pool.manifest, [info["class"]], queued, state.live.values()),
        f"Slurm submissions already reserve the {info['class']} class limit",
        "pool_busy",
    )


def _pending(manifest, workers, jobs, max_allocations=None):
    live = {
        w["slurm"]["job_id"]
        for w in workers.values()
        if w["slurm"] and w["state"] in ("active", "draining")
    }
    live_names = {
        (w["slurm"] or {}).get("name")
        for w in workers.values()
        if w["state"] in ("active", "draining")
    }
    queued = [
        j["class"]
        for j in jobs
        if j["state"] not in _CLOSED
        and j["job_id"] not in live
        and not (j["job_id"] is None and j["name"] in live_names)
    ]
    submitted = [j["job_id"] for j in jobs if j["state"] != "NOT_SUBMITTED"]
    known = set(submitted) - {None}
    unresolved = {j["name"] for j in jobs if j["state"] == "UNKNOWN"}
    manual = sum(
        (w["slurm"] or {}).get("job_id") not in known
        and (w["slurm"] or {}).get("name") not in unresolved
        for w in workers.values()
    )
    limit = max_allocations if max_allocations is not None else manifest["max_allocations"]
    return queued, max(0, limit - len(submitted) - manual)


def _sync(pool, jobs, journal):
    confirmed = _refresh(pool, jobs, journal)
    pool.recover(
        finished_jobs={j["job_id"] for j in jobs if j["state"] in _TERMINAL}, _journal=journal
    )
    return confirmed, pool.status(_journal=journal)


def _advance(pool, jobs, journal, deadline):
    confirmed, status = _sync(pool, jobs, journal)
    if any(j["state"] == "UNKNOWN" for j in jobs):
        return "unknown_outcome"
    # The planner excludes an uncertain task. Its independent siblings may
    # still need workers when the pool was prepared with continue_on_error.
    if status["status"] == "unknown_outcome" and (
        status["complete"] or pool.manifest.get("failure_mode") != "continue_on_error"
    ):
        return "unknown_outcome"
    if not confirmed:
        return "unconfirmed"
    active = [w for w in status["workers"].values() if w["state"] in ("active", "draining")]
    pending, budget = _pending(
        pool.manifest, status["workers"], jobs, status.get("budget", {}).get("max_allocations")
    )
    if status["complete"] or status.get("stopped"):
        return "waiting" if pending or active else "complete"
    # Planned retirements consume slots until sacct confirms their exit.
    free = pool.manifest["allocation_limit"] - len(active) - len(pending)
    plan = pool.plan(pending=pending, _journal=journal)
    wanted = limit_classes(pool.manifest, plan["launch"], pending, active)
    launches = wanted[: max(0, min(free, budget))]
    for index, worker_class in enumerate(launches):
        # Planning or an earlier sbatch call can overlap a stop on another host.
        state = journal.refresh()
        if state.complete or state.stopped:
            if index:
                return "submitted"
            return "waiting" if pending or active else "complete"
        if deadline is not None and time.monotonic() >= deadline:
            return "timeout"
        result = _launch(pool, jobs, worker_class)
        if result != "SUBMITTED":
            return "unknown_outcome" if result == "UNKNOWN" else "submission_failed"
    if launches:
        return "submitted"
    if active or pending:
        return "waiting"
    return "budget_exhausted" if budget <= 0 else "incomplete"


def sync(pool):
    """Refresh accounting and resolve ended workers without submitting anything."""
    journal = pool.journal()
    journal.refresh(check=True)
    with _locked(pool) as jobs:
        _, status = _sync(pool, jobs, journal)
        return status


def submit(pool, *, follow=False, poll_seconds=15, timeout=None):
    """Request workers once, or follow from the login host up to the budget.

    An unresolved submission needs investigation. Missing sacct rows get
    four polls for accounting lag, then return unconfirmed with slots held.
    A timeout stops new polls and launches. It never cancels outstanding jobs.
    """
    require(
        type(poll_seconds) in (int, float) and math.isfinite(poll_seconds) and poll_seconds > 0,
        "poll_seconds must be positive",
    )
    require(timeout is None or (type(timeout) is int and timeout > 0), "Invalid Slurm timeout")
    deadline = None if timeout is None else time.monotonic() + timeout
    journal = pool.journal()
    journal.refresh(check=True)
    missed = 0
    while True:
        with supplier(pool, local=False), _locked(pool) as jobs:
            if deadline is not None and time.monotonic() >= deadline:
                reason = "timeout"
                break
            reason = _advance(pool, jobs, journal, deadline)
        missed = missed + 1 if reason == "unconfirmed" else 0
        if not follow or reason not in ("waiting", "submitted", "unconfirmed") or missed >= 4:
            break
        delay = poll_seconds
        if deadline is not None:
            delay = min(delay, deadline - time.monotonic())
            if delay <= 0:
                reason = "timeout"
                break
        time.sleep(delay)
    journal.refresh(check=True)
    status = pool.status(_journal=journal)
    return {
        **accounting(pool, workers=status["workers"]),
        "reason": reason,
        "status": status["status"],
        "complete": status["complete"],
    }


def _scancel(job, action):
    # The name and user filters stop a reused or mistyped ID from reaching another job.
    args = ["scancel", f"--name={job['name']}", f"--user={os.getuid()}"]
    args.extend(_clusters(job.get("cluster")))
    if action == "withdraw":
        args.append("--state=PENDING")
    elif action == "signal":
        # The batch step is the worker, which drains on SIGUSR1.
        args += ["--state=RUNNING", "--batch", "--signal=USR1"]
    return [*args, str(job["job_id"])]


def cancel(pool, *, force=False):
    """Withdraw pending jobs and ask running workers to drain. Call after cancelling the pool.

    Each request is saved before scancel runs. Slots stay held until
    accounting confirms the end. A job with a lost ID is left unresolved.
    force=True cancels running jobs outright.
    """
    require(type(force) is bool, "force must be a boolean")
    if all(j["state"] in _CLOSED for j in _read(pool)):
        return {**accounting(pool), "requested": [], "unresolved": []}
    with _locked(pool) as jobs:
        try:
            _refresh(pool, jobs)
        except Error:
            pass  # The filters let a stale state choose a harmless request.
        requests = []
        for job in jobs:
            if job["state"] in _CLOSED or job["job_id"] is None:
                continue
            if force:
                actions = ["force"]
            elif job["state"] in _STARTED:
                actions = ["signal"]
            else:
                # A job can start between the query and scancel.
                actions = ["withdraw", "signal"]
            for action in actions:
                entry = {"at": time.time_ns(), "action": action, "observed": job["state"]}
                job.setdefault("cancellations", []).append(entry)
                requests.append((job, entry))
        if requests:
            _save(pool, jobs)
        for job, entry in requests:
            try:
                proc = _run(_scancel(job, entry["action"]), 60)
            except (OSError, subprocess.TimeoutExpired) as exc:
                entry["error"] = str(exc)[:2048]
            else:
                entry["exit"] = proc.returncode
                if proc.returncode:
                    entry["error"] = (proc.stderr or proc.stdout)[:2048]
        if requests:
            _save(pool, jobs)
        return {
            **_report(jobs, pool.status()["workers"]),
            "requested": list(dict.fromkeys(job["name"] for job, _ in requests)),
            "unresolved": [
                j["name"] for j in jobs if j["state"] not in _CLOSED and j["job_id"] is None
            ],
        }
