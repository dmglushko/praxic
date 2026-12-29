"""Start workers through Slurm. Everything else is the same as on one machine."""

import json
import os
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


def _call(*argv):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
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
            if not report["running"] and report["unfinished"] and len(report["job_ids"]) <= request["slot"]:
                report.setdefault("warnings", []).append(_revision_hint(request))


def requests(
    batch, tasks, *, jobs=1, minutes=60, cores=None, memory=None, gpus=None, nodes=None,
    partition=None, account=None, qos=None, constraint=None, python=None, extra=(),
):
    """Build the worker and sbatch arguments without touching the study or Slurm.

    ``memory`` is in MiB per node. By default a job is as large as the largest
    operation, with 2048 MiB per CPU if no memory was requested. ``extra``
    passes further sbatch options. ``python`` is the interpreter on the nodes.
    """
    needs = [engine.per_node(t["resources"]) for t in tasks]
    size = {}
    for key, given in (("cores", cores), ("memory", memory), ("gpus", gpus), ("nodes", nodes)):
        amounts = [n[key] for n in needs]
        size[key] = max(amounts) if given is None else given
        if size[key] < max(amounts):
            raise Error(f"An operation needs {max(amounts)} {key}, more than the {given} requested")
    if minutes < 2 or jobs < 1:
        raise Error("Request at least one job of two minutes")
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
    allocation = {**size, "memory": budget, "minutes": minutes}
    slots = []
    for slot in range(jobs):
        name = f"praxic-{batch.name}" + (f"-{slot + 1}" if slot else "")
        command = ["sbatch", "--parsable", *options, *extra, f"--job-name={name}", str(batch / "job.sh")]
        slots.append({"name": name, "allocation": allocation, "sbatch": command, "worker": worker})
    return slots


def submit(batch, **allocation):
    """Queue workers and return their Slurm IDs."""
    batch = Path(batch)
    slots = requests(batch, engine.load(batch)["tasks"].values(), **allocation)
    source = Path(__file__).resolve().parents[2]
    known = jobs_of(batch)
    size = slots[0]["allocation"]
    capacity = {key: size[key] or 0 for key in ("cores", "memory", "nodes", "gpus")}
    engine._publish(batch / "capacity.json", capacity)
    _save(batch / "jobs.json", known)
    script = batch / "job.sh"
    worker = slots[0]["worker"]
    script.write_text(
        f"#!/bin/sh\nexport PYTHONPATH={shlex.quote(str(source))}\nexec {shlex.join(worker)}\n"
    )
    pending = batch / "submitting.json"
    for job in slots:
        if (batch / "cancel").exists():
            raise Error(f"Batch {batch.name} was cancelled during submission")
        # Only one request can be in flight. Its slot distinguishes a lost
        # reply from an interruption just after the ID was saved.
        request = {"name": job["name"], "slot": len(known), "cores": size["cores"], "memory": size["memory"]}
        _save(pending, request)
        try:
            reply = _call(*job["sbatch"])
            if not re.fullmatch(r"[0-9]+(?:;[^;\s]+)?", reply.strip()):
                raise _UnconfirmedReply("Unexpected reply from sbatch", reply)
        except _NotInstalled:
            pending.unlink()
            raise
        except _Rejected as exc:
            if not known and any(os.listdir(batch / d) for d in ("workers", "results", "claims", "logs")):
                raise Error(f"{exc}. A worker reached the batch. Submission uncertain. "
                            f"Run praxic collect {batch.name}") from None
            # Earlier workers may still finish. Keep the original allocation
            # for their final report without leaving a pending submission.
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
            cancel(batch)
            raise Error(f"Batch {batch.name} was cancelled during submission")
    return known


def jobs_of(batch):
    path = Path(batch) / "jobs.json"
    return json.loads(path.read_text()) if path.exists() else []


def _pending(batch, known):
    path = batch / "submitting.json"
    if path.exists():
        intent = json.loads(path.read_text())
        if len(known) <= intent["slot"]:
            return intent["name"]
    return None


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


def status(batches, *, confirm_ended=False):
    """One queue snapshot before any batch can be archived. Recover lost replies by name."""
    jobs = {b: jobs_of(b) for b in batches}
    pending = {b: _pending(b, ids) for b, ids in jobs.items()}
    queue, names, parents = {}, {}, {}
    if any(jobs.values()) or any(pending.values()):
        listed = _call("squeue", "--me", "--noheader", "--format=%i %T %j")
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
        result[batch] = live, name, ended
    return result


def cancel(batch):
    known, pending, _ = status([batch])[batch]
    if known:
        _call("scancel", *known)
    if pending:
        raise Error(f"Cancellation marked, but Slurm has not confirmed {pending}. Collect again later")


def _outcomes(ids):
    return {job: state for job, _, state in _sacct("-j", ",".join(ids)) if job in ids}
