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
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from ..records import nonempty, require
from ..store import Error, canonical, digest, parse
from .journal import read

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
        and ledger.get("digest") == digest(canonical([pool.manifest, ledger["jobs"]])),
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
                canonical({"digest": digest(canonical([pool.manifest, jobs])), "jobs": jobs})
            )
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


@contextmanager
def _locked(pool):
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


def _arguments(manifest, directory, worker_class, name):
    spec = manifest["classes"][worker_class]
    memory = spec["memory"]
    if manifest.get("slurm_memory") == "per_cpu":
        # A partial MiB per CPU must still cover the declared class budget.
        per_cpu = (memory + spec["cores"] - 1) // spec["cores"]
        memory_arg = f"--mem-per-cpu={per_cpu}M"
    else:
        memory_arg = f"--mem={memory}M"
    args = [
        "sbatch",
        "--parsable",
        "--no-requeue",
        "--nodes=1",
        "--ntasks=1",
        f"--job-name={name}",
        f"--cpus-per-task={spec['cores']}",
        memory_arg,
        f"--time={math.ceil(spec['walltime'] / 60)}",
        f"--signal=B:USR1@{min(60, max(1, spec['walltime'] // 10))}",
        f"--chdir={directory}",
        "--output=slurm/%j.log",
    ]
    if spec["gpu"]:
        args.append(f"--gpus={spec['gpu']}")
    if partition := manifest.get("partitions", {}).get(worker_class):
        args.append(f"--partition={partition}")
    return args


def _launch(pool, jobs, worker_class):
    name = "px-" + secrets.token_hex(12)
    args = _arguments(pool.manifest, pool.directory.resolve(), worker_class, name)
    cmd = [
        sys.executable,
        "-I",
        "-B",
        "-c",
        _BOOTSTRAP,
        _SOURCE,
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
        if not proc.returncode and match and all(j["job_id"] != int(match[1]) for j in jobs):
            job.update(state="SUBMITTED", job_id=int(match[1]), cluster=match[2])
        else:
            job["error"] = f"sbatch exit {proc.returncode}: {proc.stderr or proc.stdout}"[:2048]
    _save(pool, jobs)
    return job["state"]


def _valid_exit_code(code):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{1,3}:[0-9]{1,3}", code):
        return False
    return all(int(part) <= 255 and str(int(part)) == part for part in code.split(":"))


def _controller_rows(waiting, error):
    """Clusters without accounting can still confirm jobs retained by slurmctld.

    Only query our own known IDs. A purged job, ambiguous reply, or one
    still in COMPLETING cannot authorize a replacement.
    """
    matches = {}
    for job in waiting:
        ident = job["job_id"]
        if ident is None:
            continue
        try:
            reply = subprocess.run(
                ["scontrol", "--json", "show", "job", str(ident)],
                check=False,
                text=True,
                capture_output=True,
                timeout=30,
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Error("slurm_accounting", f"{error}. scontrol failed: {exc}") from exc
        if reply.returncode:
            continue
        try:
            data = json.loads(reply.stdout)
            if data.get("errors") or not isinstance(data["jobs"], list) or len(data["jobs"]) != 1:
                continue
            row = data["jobs"][0]
            if (
                type(row["job_id"]) is not int
                or row["job_id"] != ident
                or row["name"] != job["name"]
                or type(row["user_id"]) is not int
                or row["user_id"] != os.getuid()
                or (job.get("cluster") and job["cluster"] != row["cluster"])
            ):
                continue
            states = row["job_state"]
            if (
                not isinstance(states, list)
                or not states
                or not all(isinstance(s, str) for s in states)
            ):
                continue
            state = states[0] if len(states) == 1 else "TRANSITIONING"
            exit_code = row["exit_code"]
            code = exit_code["return_code"]
            sig = exit_code["signal"]["id"]
            if (
                any(type(v["number"]) is not int or v.get("infinite") for v in (code, sig))
                or any(v.get("set") is False and v["number"] for v in (code, sig))
                or (state == "COMPLETED" and code["set"] is not True)
            ):
                continue
            matches[row["name"]] = [(ident, state, f"{code['number']}:{sig['number']}")]
        except (KeyError, AttributeError, IndexError, TypeError, ValueError):
            continue
    return matches


def _lookup(args, waiting):
    try:
        proc = subprocess.run(
            args, check=False, text=True, capture_output=True, timeout=60, errors="replace"
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "scontrol", _controller_rows(waiting, f"sacct unavailable: {exc}")
    if proc.returncode:
        return "scontrol", _controller_rows(
            waiting, f"sacct exit {proc.returncode}: {proc.stderr[:2048]}"
        )
    matches, seen = {}, set()
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.strip().split("|")
        # A partial or contradictory row could be a second record of a job
        # we would otherwise release. Keep all seats until a clean reply.
        if len(fields) != 4 or not re.fullmatch("[1-9][0-9]{0,19}", fields[0]):
            return "sacct", {}
        ident, name, state, code = fields
        if ident in seen:
            return "sacct", {}
        seen.add(ident)
        if re.fullmatch("CANCELLED by [0-9]+", state):
            state = "CANCELLED"
        matches.setdefault(name, []).append((int(ident), state, code))
    return "sacct", matches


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


def _refresh(pool, jobs):
    """Check exact IDs and unique names. Absence from sacct never proves termination."""
    waiting = [j for j in jobs if j["state"] not in _CLOSED]
    if not waiting:
        return True
    args = [
        "sacct",
        "--allocations",
        "--noheader",
        "--parsable2",
        "--format=JobIDRaw,JobName%64,State%32,ExitCode",
    ]
    missing_id = any(j["job_id"] is None for j in waiting)
    if missing_id:
        # Lost the sbatch response. Search by our unique name as far back as the intent.
        start = min(j["submitted_ns"] for j in waiting) // 10**9 - 86400
        args += [
            "--name=" + ",".join(j["name"] for j in waiting),
            "--starttime=" + time.strftime("%Y-%m-%d", time.localtime(start)),
        ]
    else:
        args.append("--jobs=" + ",".join(str(j["job_id"]) for j in waiting))
    source, matches = _lookup(args, waiting)
    workers = pool.status()["workers"] if missing_id else {}
    confirmed = True
    changed = False
    for job in waiting:
        rows = matches.get(job["name"], [])
        if len(rows) != 1 or job["job_id"] not in (None, rows[0][0]):
            confirmed = False
            continue
        ident, state, code = rows[0]
        if (
            state not in _STATES
            or not _valid_exit_code(code)
            or (job["job_id"] is None and not _consistent(workers, job["name"], ident))
            or any(other is not job and other["job_id"] == ident for other in jobs)
        ):
            confirmed = False
            continue
        if (job["job_id"], job["state"], job.get("exit_code")) != rows[0]:
            job.update(job_id=ident, state=state, exit_code=code, observed_by=source)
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
    report = {"jobs": jobs, "failed": [], "zero_work": [], "unknown": [], "outstanding": []}
    for job in jobs:
        tokens = [
            k
            for k, w in workers.items()
            if job["job_id"] and (w["slurm"] or {}).get("job_id") == job["job_id"]
        ]
        job.update(
            worker_tokens=tokens,
            completed=sum(workers[k]["completed"] for k in tokens),
            failed_attempts=sum(workers[k].get("failed_attempts", 0) for k in tokens),
        )
        state = job["state"]
        if state in _TERMINAL and not job["completed"]:
            report["zero_work"].append(job["name"])
        if (
            state == "NOT_SUBMITTED"
            or (state in _TERMINAL and (state != "COMPLETED" or job["exit_code"] != "0:0"))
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


def verify(report, workers, manifest, directory):
    """Reconstruct counts and check allocations without querying a live scheduler."""
    jobs = report["jobs"]
    require(
        canonical(report) == canonical(_report(jobs, workers)),
        "Inconsistent Slurm accounting totals",
        "corrupt",
    )
    names, ids = set(), set()
    for job in jobs:
        name, ident, cls = job["name"], job["job_id"], job["class"]
        require(
            re.fullmatch(r"px-[0-9a-f]{24}", name)
            and name not in names
            and cls in manifest["classes"]
            and job["command"] == _arguments(manifest, directory, cls, name)
            and job["worker_command"][1:5] == ["-I", "-B", "-c", _BOOTSTRAP]
            and job["worker_command"][6:]
            == ["--json", "pool", "worker", str(directory), "--class", cls]
            and type(job["submitted_ns"]) is int
            and job["submitted_ns"] > 0,
            "Inconsistent Slurm submission",
            "corrupt",
        )
        names.add(name)
        require(_consistent(workers, name, ident), "Contradictory Slurm worker identity", "corrupt")
        if job["state"] == "NOT_SUBMITTED":
            require(
                ident is None and (job.get("error") or job.get("reconciliation")),
                "Unexplained missing job",
                "corrupt",
            )
            continue
        require(
            job["state"] in _TERMINAL
            and job["observed_by"] in ("sacct", "scontrol")
            and type(ident) is int
            and ident > 0
            and ident not in ids
            and _valid_exit_code(job["exit_code"]),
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
    manual = sum((w["slurm"] or {}).get("job_id") not in ids for w in workers.values())
    require(
        len(ids) + manual <= manifest["max_allocations"],
        "Exceeded lifetime allocation budget",
        "corrupt",
    )


def pending(pool, workers):
    """Count held slots and lifetime allocations using saved accounting only."""
    return _pending(pool.manifest, workers, _read(pool))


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
    queued, remaining = _pending(pool.manifest, state.workers, jobs)
    require(
        remaining and len(state.live) + len(queued) < pool.manifest["allocation_limit"],
        "Slurm submissions already reserve the available allocations",
        "pool_busy",
    )


def _pending(manifest, workers, jobs):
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
    return queued, max(0, manifest["max_allocations"] - len(submitted) - manual)


def _advance(pool, jobs):
    confirmed = _refresh(pool, jobs)
    pool.recover(finished_jobs={j["job_id"] for j in jobs if j["state"] in _TERMINAL})
    status = pool.status()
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
    pending, budget = _pending(pool.manifest, status["workers"], jobs)
    if status["complete"]:
        return "waiting" if pending or active else "complete"
    # Planned retirements consume slots until sacct confirms their exit.
    free = pool.manifest["allocation_limit"] - len(active) - len(pending)
    launches = pool.plan(pending=pending)["launch"][: max(0, min(free, budget))]
    for worker_class in launches:
        state = _launch(pool, jobs, worker_class)
        if state != "SUBMITTED":
            return "unknown_outcome" if state == "UNKNOWN" else "submission_failed"
    if launches:
        return "submitted"
    if active or pending:
        return "waiting"
    return "budget_exhausted" if budget <= 0 else "incomplete"


def sync(pool):
    """Refresh accounting and resolve ended workers without submitting anything."""
    with _locked(pool) as jobs:
        _refresh(pool, jobs)
        pool.recover(finished_jobs={j["job_id"] for j in jobs if j["state"] in _TERMINAL})
        return pool.status()


def submit(pool, *, follow=False, poll_seconds=15):
    """Request workers once, or follow from the login host up to the budget.

    An unresolved submission needs investigation. Missing sacct rows get
    four polls for accounting lag, then return unconfirmed with slots held.
    """
    require(
        type(poll_seconds) in (int, float) and math.isfinite(poll_seconds) and poll_seconds > 0,
        "poll_seconds must be positive",
    )
    missed = 0
    while True:
        with _locked(pool) as jobs:
            reason = _advance(pool, jobs)
        missed = missed + 1 if reason == "unconfirmed" else 0
        if not follow or reason not in ("waiting", "submitted", "unconfirmed") or missed >= 4:
            status = pool.status()
            return {
                **accounting(pool, workers=status["workers"]),
                "reason": reason,
                "status": status["status"],
                "complete": status["complete"],
            }
        time.sleep(poll_seconds)
