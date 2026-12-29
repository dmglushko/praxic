"""Start workers through Slurm. Everything else is the same as on one machine."""

import json
import os
import platform
import re
import shlex
import subprocess
import sys
from pathlib import Path

from ..store import Error
from . import engine
from .engine import save as _save

_MARGIN = 60  # seconds to hand back unfinished commands before Slurm ends the job
_DEFAULT_MIB_PER_CPU = 2048
ENDED = {"BOOT_FAIL", "CANCELLED", "COMPLETED", "DEADLINE", "FAILED", "NODE_FAIL",
          "OUT_OF_MEMORY", "PREEMPTED", "REVOKED", "TIMEOUT"}
_PARTITION_REFUSAL = "sbatch: error: Batch job submission failed: Invalid partition name specified"
_SIZE_REFUSAL = "sbatch: error: Batch job submission failed: Job size specification needs to be provided"
_REFUSALS = {
    "sbatch: error: No such partition", "sbatch: error: no such partition",
    "sbatch: error: invalid partition", _PARTITION_REFUSAL, _SIZE_REFUSAL,
    "sbatch: error: Batch job submission failed: Invalid account or account/partition combination specified",
}
_SIZE_DETAILS = {
    "sbatch: error: This job submission doesn't specify the number of tasks. Specify '--ntasks=<ntasks>'.",
    "sbatch: error: This job submission doesn't specify the amount of memory per-cpu (or per-gpu). "
    "Specify '--mem-per-cpu=<mem>'.",
}


class _Rejected(Error):
    """The controller refused this request before accepting a job."""


class _UnconfirmedReply(Error):
    """Even an unexpected reply may contain a job ID."""

    def __init__(self, message, stdout):
        self.stdout = stdout
        super().__init__(f"{message}. Unconfirmed sbatch stdout: {stdout!r}")


class _NotInstalled(Error):
    """The local command could not start."""


def _refused(stderr):
    """Every sbatch diagnostic except warnings and information must agree."""
    messages = {
        line for line in stderr.splitlines()
        if line.startswith("sbatch:") and not line.startswith(("sbatch: warning:", "sbatch: info:"))
    }
    # These details accompany a specific refusal. Alone they prove nothing.
    if _SIZE_REFUSAL in messages:
        messages -= _SIZE_DETAILS
    if _PARTITION_REFUSAL in messages:
        detail = r"sbatch: error: invalid partition specified: \S+"
        messages = {line for line in messages if not re.fullmatch(detail, line)}
    return bool(messages) and all(
        line in _REFUSALS or re.fullmatch(r"sbatch: unrecognized option '--[^'\s]+'", line)
        for line in messages
    )


def _call(*argv, timeout=60):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise _NotInstalled(f"{argv[0]} is not installed here") from None
    except subprocess.TimeoutExpired as exc:
        if argv[0] == "sbatch" and exc.stdout:
            raise _UnconfirmedReply("sbatch did not answer", exc.stdout.decode(errors="replace")) from None
        raise Error(f"{argv[0]} did not answer") from None
    if done.returncode:
        message = f"{argv[0]} failed: {done.stderr.strip() or done.returncode}"
        if argv[0] == "sbatch":
            # A wrapper can fail its own checks after queuing the job.
            if done.stdout:
                raise _UnconfirmedReply(message, done.stdout)
            if done.returncode > 0 and _refused(done.stderr):
                raise _Rejected(message)
        raise Error(message)
    return done.stdout


def check_extra(extra):
    """These options affect how Praxic identifies jobs or checks reuse."""
    for flag in extra:
        key = flag.partition("=")[0]
        if (flag.startswith(("-c", "-G", "-N", "-t")) or
                key in ("--cpus-per-task", "--gpus", "--gpus-per-node", "--nodes", "--time")):
            raise Error(f"Use cores, gpus, nodes and minutes directly instead of {flag}")
        if flag.startswith("-a") or key in ("--ar", "--arr", "--arra", "--array"):
            raise Error("Slurm job arrays are unsupported. Use --jobs for multiple workers")
        if flag.startswith("-J") or key == "--job-name":
            raise Error("Praxic needs the Slurm job name to recover interrupted submissions")
        if flag.startswith("-p") or key == "--partition":
            raise Error("Use --partition directly so Praxic can check GPU reuse")


def _per_cpu(memory, cores):
    return (memory + cores - 1) // cores


def _revision_hint(request):
    if request["memory"] is None:
        sizing = ("Check the Slurm memory option in --extra. "
                  "Normally Praxic divides MiB per node by CPUs per node and rounds up.")
    else:
        memory, cores = request["memory"], request["cores"]
        sizing = (f"Per node, {memory} MiB / {cores} {'CPU' if cores == 1 else 'CPUs'} "
                  f"rounded up gives {_per_cpu(memory, cores)} MiB per CPU.")
    return (f"{sizing} Check the partition limit. To resize the job, adjust praxic submit --memory or --cores. "
            "For command resources, repeat praxic template with the same name and new -r values "
            "(study.template in Python). Check the operation with praxic show OPERATION "
            "(by default TEMPLATE:FIRST_OUTPUT, for example praxic show solve:solve). "
            "See 'Revising a memory request' in praxic guide")


def add_submission_details(batch, report):
    """Keep the original reply separate from IDs confirmed by the scheduler."""
    for path in (batch / "submitting.json", batch / "refused.json"):
        if path.exists():
            request = json.loads(path.read_text())
            if "stdout" in request:
                report["sbatch_stdout"] = request["stdout"]
            if (not report["running"] and report["unfinished"] and len(report["job_ids"]) <= request["slot"]
                    and request.get("reason") != "cancelled before submission"):
                report.setdefault("warnings", []).append(_revision_hint(request))


def profiles(workers, **allocation):
    """Keep automatic sizing for the shorthand. Explicit workers stand alone."""
    supplied = {k: v for k, v in allocation.items() if v is not None}
    if workers is None:
        workers = [supplied]
    elif supplied:
        raise Error("Put all job options inside each --worker, including jobs and minutes")
    elif not isinstance(workers, (list, tuple)) or not workers:
        raise Error("Supply a nonempty list of workers")
    result = []
    for spec in workers:
        if not isinstance(spec, dict):
            raise Error("Each --worker must be a JSON object")
        for key, value in spec.items():
            if key in ("cores", "memory", "nodes", "gpus", "minutes", "jobs"):
                minimum = 0 if key in ("gpus", "memory") else 2 if key == "minutes" else 1
                if type(value) is not int or value < minimum:
                    unit = " MiB per node" if key == "memory" else ""
                    raise Error(f"Worker {key} must be a whole number of at least {minimum}{unit}")
            elif key in ("account", "partition", "constraint", "qos", "python"):
                if not isinstance(value, str) or not value or "\0" in value:
                    raise Error(f"Expected text for worker {key}")
            elif key == "extra":
                if not isinstance(value, (list, tuple)) or not all(
                        isinstance(v, str) and "\0" not in v for v in value):
                    raise Error("Worker extra must be a list of Slurm arguments")
                check_extra(value)
            else:
                raise Error(f"Unknown worker option {key!r}. Choose cores, memory, nodes, gpus, "
                            "minutes, jobs, partition, account, constraint, qos, python or extra")
        result.append(dict(spec))
    return result


def _job(batch, size, *, minutes=60, partition=None, account=None,
         qos=None, constraint=None, python=None, extra=()):
    # Pin a moving venv directory, preserving its bin/python symlink. With
    # -P the submission directory cannot shadow our package on PYTHONPATH.
    executable = Path(sys.executable)
    interpreter = python or str(executable.parent.resolve() / executable.name)
    worker = [
        interpreter, "-P", "-m", "praxic.workflow", str(batch),
        "--cores", str(size["cores"]), "--nodes", str(size["nodes"]),
        "--walltime", str(minutes * 60 - _MARGIN),
    ]
    options = [
        f"--output={batch}/logs/slurm-%j",
        f"--nodes={size['nodes']}",
        f"--cpus-per-task={size['cores']}",
        f"--time={minutes}",
        "--signal=B:USR1@30",
    ]
    supplied = {flag.partition("=")[0] for flag in extra}
    if not supplied.intersection({"--ntasks", "-n"}):
        options.append(f"--ntasks={size['nodes']}")
    if supplied.intersection({"--mem", "--mem-per-cpu", "--mem-per-gpu"}):
        if size["memory"]:
            raise Error("Use --memory or -r memory alone. Remove the extra Slurm memory option")
        budget = None
    else:
        # Slurm rounds the allocation up. Keep the requested limit for scheduling commands.
        budget = size["memory"] or _DEFAULT_MIB_PER_CPU * size["cores"]
        per_cpu = _per_cpu(budget, size["cores"])
        options.append(f"--mem-per-cpu={per_cpu}M")
        worker += ["--memory", str(budget)]
    if size["gpus"]:
        options.append(f"--gpus-per-node={size['gpus']}")
        worker += ["--gpus", str(size["gpus"])]
    for key, value in (
        ("partition", partition), ("account", account), ("qos", qos), ("constraint", constraint)
    ):
        if value:
            options.append(f"--{key}={value}")
    capacity = {**size, "memory": budget or 0, "minutes": minutes, "partition": partition}
    return capacity, worker, [*options, *extra]


def job_name(batch, slot):
    return f"praxic-{batch.name}" + (f"-{slot + 1}" if slot else "")


def requests(batch, tasks, *, profiles, automatic):
    """Size and validate every slot without reserving work or contacting Slurm."""
    defaults = dict(cores=1, nodes=1, gpus=0, memory=0)
    if automatic:
        needs = [engine.per_node(t["resources"]) for t in tasks]
        defaults = {k: max(n[k] for n in needs) for k in defaults}
    slots, capacities = [], []
    for kind, profile in enumerate(profiles, 1):
        options = dict(profile)
        size = {k: options.pop(k, v) for k, v in defaults.items()}
        jobs = options.pop("jobs", 1)
        capacity, worker, flags = _job(batch, size, **options)
        for _ in range(jobs):
            slot = len(slots)
            name = job_name(batch, slot)
            script = batch / (f"job-{slot}.sh" if slot else "job.sh")
            command = ["sbatch", "--parsable", *flags, f"--job-name={name}", str(script)]
            capacities.append({**capacity, "kind": kind})
            allocation = {**size, "memory": capacity["memory"] or None, "minutes": capacity["minutes"]}
            slots.append({"name": name, "allocation": allocation, "sbatch": command,
                          "worker": [*worker, "--slot", str(slot)]})
    engine.check_fit(tasks, capacities)
    return slots, capacities


def submit(batch, slots, known):
    """IDs follow the immutable capacity list in submission order."""
    source = Path(__file__).resolve().parents[2]
    _save(batch / "jobs.json", known)
    pending = batch / "submitting.json"
    for slot, job in enumerate(slots):
        capacity = job["allocation"]
        script = Path(job["sbatch"][-1])
        command = shlex.join(job["worker"])
        script.write_text(
            f"#!/bin/sh\nexport PYTHONPATH={shlex.quote(str(source))}\nexec {command}\n"
        )
        # Only one request can be in flight. Its slot distinguishes a lost
        # reply from an interruption just after the ID was saved.
        request = {"name": job["name"], "slot": slot, "cores": capacity["cores"], "memory": capacity["memory"] or None}
        if (batch / "cancel").exists():
            _save(batch / "refused.json", {**request, "reason": "cancelled before submission"})
            raise Error(f"Batch {batch.name} was cancelled during submission")
        _save(pending, request)
        try:
            reply = _call(*job["sbatch"])
            if not re.fullmatch(r"[0-9]+(?:;[^;\s]+)?", reply.strip()):
                raise _UnconfirmedReply("Unexpected reply from sbatch", reply)
        except _NotInstalled:
            pending.unlink()
            raise
        except _Rejected as exc:
            reached = any(engine._claim_owner(path).get("slot") == slot
                          for path in (batch / "workers").iterdir())
            if reached or (not known and any(os.listdir(batch / d)
                                             for d in ("workers", "results", "claims", "logs"))):
                raise Error(f"{exc}. A worker reached the batch. Submission uncertain. "
                            f"Run praxic collect {batch.name}") from None
            # Earlier workers may still finish. Keep the original allocation
            # for their final report without leaving a pending submission.
            request["reason"] = str(exc)
            _save(pending, request)
            pending.rename(batch / "refused.json")
            raise _Rejected(f"{exc}. {_revision_hint(request)}") from None
        except Error as exc:
            if isinstance(exc, _UnconfirmedReply) and exc.stdout:
                request["stdout"] = exc.stdout
                _save(pending, request)
            raise Error(f"{exc}. Submission uncertain. Run praxic collect {batch.name}. "
                        f"Resolve the batch before retrying. {_revision_hint(request)}") from None
        known.append(reply.strip().partition(";")[0])
        _save(batch / "jobs.json", known)
        pending.unlink()
        if (batch / "cancel").exists():
            if slot + 1 < len(slots):
                _save(batch / "refused.json", {"slot": slot + 1, "reason": "cancelled before submission"})
            _call("scancel", *known)
            raise Error(f"Batch {batch.name} was cancelled during submission")
    return known


def jobs_of(batch):
    path = Path(batch) / "jobs.json"
    return json.loads(path.read_text()) if path.exists() else []


def _pending(batch, known):
    path = batch / "submitting.json"
    try:
        intent = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if len(known) <= intent["slot"]:
        return intent["name"]


def _sacct(option, value):
    """Accounting may lag or be unavailable. Keep the full state for reports."""
    try:
        listing = _call("sacct", "-nP", "-X", option, value, "-o", "JobIDRaw,JobName,State")
    except Error:
        return
    for line in listing.splitlines():
        fields = line.split("|")
        if len(fields) == 3 and fields[0].isdigit():
            yield fields


def _accounting(batch, name):
    """Try the accounting log for a job that already left the queue."""
    date = batch.name[:8]
    start = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    return {job: state.partition(" ")[0] for job, label, state in _sacct("-S", start) if label == name}


def _queue(timeout=60):
    queue, names, parents = {}, {}, {}
    listed = _call("squeue", "--me", "--noheader", "--format=%i %T %j", timeout=timeout)
    for line in listed.splitlines():
        if line.strip():
            fields = line.split(None, 2)
            # Array elements and heterogeneous components belong to
            # their parent job. Preserve the full ID for scancel.
            parent = re.split(r"[_+]", fields[0], maxsplit=1)[0]
            if len(fields) < 2 or not parent.isdigit():
                raise Error(f"Unexpected reply from squeue: {line!r}")
            job, state, *name = fields
            queue[job] = state
            parents[job] = parent
            if name:
                names[job] = name[0]
    return queue, names, parents


def queued_slots(batch, ids):
    """Read only. A compute node must never register IDs or resolve a lost reply."""
    pending = _pending(batch, ids)
    queue, names, parents = _queue(timeout=5)
    states = {parents[j]: state for j, state in queue.items() if state not in ENDED}
    slots = {i: states[j] for i, j in enumerate(ids) if j in states}
    if pending:
        for j, name in names.items():
            if name == pending:
                slots[len(ids)] = queue[j]
    return slots


def status(batches, *, confirm_ended=False):
    """One queue snapshot before any batch can be archived. Recover lost replies by name."""
    jobs = {b: jobs_of(b) for b in batches}
    pending = {b: _pending(b, ids) for b, ids in jobs.items()}
    if any(jobs.values()) or any(pending.values()):
        queue, names, parents = _queue()
    else:
        queue, names, parents = {}, {}, {}
    visible = set(parents.values())
    missing = {j for ids in jobs.values() for j in ids if j not in visible}
    accounting = _outcomes(missing) if missing else {}
    result = {}
    for batch, ids in jobs.items():
        name = pending[batch]
        if name:
            active = {parents[j]: queue[j] for j in names if names[j] == name}
            found = active or _accounting(batch, name)
            if len(found) == 1 and (active or confirm_ended or next(iter(found.values())) in ENDED):
                if not active:
                    accounting.update(found)
                ids.extend(found)
                _save(batch / "jobs.json", ids)
                name = None
            elif confirm_ended and not active and visible.isdisjoint(found):
                name = None
        live = {j: state for j, state in queue.items() if parents[j] in ids}
        ended = {}
        for job in ids:
            if job in accounting:
                state = accounting[job]
                if state.partition(" ")[0] in ENDED:
                    ended[job] = state
                elif not confirm_ended:
                    # Accounting can retain RUNNING long after a job left
                    # the queue. Explicit confirmation never clears live IDs.
                    live[job] = state
        result[batch] = live, name, ended, visible.intersection(ids)
    return result


def workers(batch, departed, *, live=None, ended=None, submitting=False, pending=None, queued=()):
    """Combine the last queue observation and worker registrations by submission slot."""
    if not (batch / "jobs.json").exists() or not (batch / "capacity.json").exists():
        return []
    capacities = json.loads((batch / "capacity.json").read_bytes())
    if isinstance(capacities, dict):
        return []  # Local run
    ids = jobs_of(batch)
    beats = {}
    for slot, info in engine.registrations(batch):
        if slot not in beats or (not info.get("left") and (
                info["host"] != platform.node() or engine._alive_here(info))):
            beats[slot] = info
    refused = batch / "refused.json"
    refusal = json.loads(refused.read_bytes()) if refused.exists() else {}
    if live is None:
        pending = _pending(batch, ids)
    states = {re.split(r"[_+]", j)[0]: state for j, state in (live or {}).items()}
    try:
        lost = json.loads((batch / "ended.json").read_bytes())
    except FileNotFoundError:
        lost = {}
    if live is not None and not submitting:
        # Remember terminal accounting even when a later poll forgets it.
        updates = {k: v for k, v in lost.items() if int(k) >= len(ids)}
        for i, job in enumerate(ids):
            info = beats.get(i)
            if job not in states and not (info and engine._alive_here(info)):
                updates[str(i)] = ended.get(job, lost.get(str(i), "ended"))
        start = len(ids) + bool(pending)
        updates.update({str(i): "not submitted" for i in range(start, len(capacities))
                        if i != refusal.get("slot")})
        if updates != lost and capacities[-1]["kind"] > 1:
            lost = updates
            _save(batch / "ended.json", lost)
    rows = []
    for i, size in enumerate(capacities):
        job = ids[i] if i < len(ids) else None
        info = beats.get(i, {})
        present = info and not info.get("left") and (
            info["host"] != platform.node() or engine._alive_here(info))
        if i in departed:
            state = "departed"
        elif info.get("left") and info.get("reason") in ("finished", "walltime"):
            state = info["reason"]
            if str(i) in lost:
                state += f" ({lost[str(i)]})"
        elif job in queued and info and not engine._alive_here(info) and (
                states.get(job) in ("PENDING", "REQUEUED", "REQUEUE_HOLD", "CONFIGURING")
                or (states.get(job) == "RUNNING" and not present)):
            state = f"restarting ({states[job]})"
        elif present and (live is None or job in states or submitting or engine._alive_here(info)):
            state = "working"
        elif info.get("left") and info.get("reason", "finished") != "finished":
            state = info["reason"]
            if str(i) in lost:
                state += f" ({lost[str(i)]})"
        elif str(i) in lost:
            state = lost[str(i)]
        elif info.get("left"):
            state = info.get("reason", "ended")
        elif job and ended and job in ended:
            state = ended[job]
        elif (job and live is not None and job not in states and not submitting
              and not (present and info["host"] == platform.node())):
            state = "ended"
        elif present:
            state = "working"
        elif info:
            state = "worker disappeared"
        elif job:
            state = states.get(job, "awaiting worker")
        elif i == refusal.get("slot"):
            state = "refused " + refusal.get("reason", "")
        elif submitting:
            state = "submitting"
        elif pending and i == len(ids):
            state = "unconfirmed"
        else:
            state = "not submitted"
        rows.append(dict(size, job=job, state=state))
    return rows


def available(batch, departed):
    live, pending, ended, queued = status([batch])[batch]
    rows = workers(batch, departed, live=live, pending=pending, ended=ended, queued=queued)
    active = {re.split(r"[_+]", j)[0]: state for j, state in live.items()
              if state.partition(" ")[0] not in ENDED}
    for row in rows:
        row["eligible"] = row["job"] in active and (
            row["state"] in ("working", active[row["job"]]) or row["state"].startswith("restarting"))
    return rows if any(row["eligible"] for row in rows) else []


def waiting(manifest, operations, rows):
    """Explain gaps without turning a queue snapshot into command failures."""
    waiting = {}
    cause = {}
    for name, task in manifest["tasks"].items():
        if operations[name] in ("finished", "failed", "blocked"):
            continue
        parent = next((p for p in engine._parents(task) if p in waiting), None)
        if parent:
            cause[name] = cause.get(parent, parent)
            waiting[name] = f"Waiting for {cause[name]}. {waiting[cause[name]]}"
            continue
        need = engine.per_node(task["resources"])
        fits = [row for row in rows if not engine.missing(need, row)]
        if any(row["state"] == "working" for row in fits):
            continue
        starting = [r for r in fits if r["state"].startswith("restarting") or r["state"] in {
            "PENDING", "RUNNING", "REQUEUED", "REQUEUE_HOLD", "CONFIGURING", "awaiting worker", "submitting"}]
        if starting:
            kinds = ", ".join(dict.fromkeys(str(r["kind"]) for r in starting))
            states = ", ".join(dict.fromkeys(r["state"] for r in starting))
            waiting[name] = f"Waiting for kind {kinds} to start ({states})"
        elif any(r["state"] == "unconfirmed" for r in fits):
            waiting[name] = "Submission unconfirmed. Resolve the job before retrying"
        else:
            details = ", ".join(dict.fromkeys(f"kind {r['kind']} {r['state']}" for r in fits))
            waiting[name] = f"No present worker fits. {details}. Submit unfinished targets after the pool ends"
    for name, twin in manifest["twins"].items():
        if twin["of"] in waiting:
            waiting[name] = waiting[twin["of"]]
    return waiting


def cancel(batch):
    known, pending, _, _ = status([batch])[batch]
    if known:
        _call("scancel", *known)
    if pending:
        raise Error(f"Cancellation marked, but Slurm has not confirmed {pending}. Collect again later")


def _outcomes(ids):
    return {job: state for job, _, state in _sacct("-j", ",".join(ids)) if job in ids}
