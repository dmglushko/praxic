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
from .state import Record

_cluster = None  # stays the same while this process runs
_CLUSTERS = "SBATCH_CLUSTERS", "SLURM_CLUSTERS"
_MARGIN = 60  # seconds to hand back unfinished commands before Slurm ends the job
_DEFAULT_MIB_PER_CPU = 2048
ENDED = {"BOOT_FAIL", "CANCELLED", "COMPLETED", "DEADLINE", "FAILED", "NODE_FAIL",
          "OUT_OF_MEMORY", "PREEMPTED", "REVOKED", "TIMEOUT"}
_CONTROLLER = "sbatch: error: Batch job submission failed: "
_PARTITION_REFUSAL = _CONTROLLER + "Invalid partition name specified"
_SIZE_REFUSAL = _CONTROLLER + "Job size specification needs to be provided"
_MEMORY_REFUSAL = _CONTROLLER + "Memory required by task is not available"
# Match request fields only. An invalid reply or job ID can follow acceptance.
_FIELD = (r"(?:account(?: or account/partition combination)?|partition name|qos|wckey|license|"
          r"(?:preferred )?feature|reservation|time(?: limit)?|job array|(?:cpu|node|task) count|"
          r"task distribution|generic resource \(gres\)|gres|tres|nodes|extra constraints)")
_INVALID_REQUEST = re.compile(
    re.escape(_CONTROLLER) +
    rf"(?:Invalid {_FIELD} (?:specification|specified)|{_FIELD} specification invalid|"
    rf"Requested {_FIELD} is invalid(?: \(missing or exceeds some limit\))?)", re.ASCII | re.IGNORECASE)
_REFUSALS = {
    _MEMORY_REFUSAL, _SIZE_REFUSAL,
    "sbatch: error: No such partition", "sbatch: error: no such partition",
    "sbatch: error: invalid partition",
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
    """Every diagnostic except notices, warnings and information must agree."""
    if re.search(r"\bSubmitted batch job [0-9]+", stderr, re.IGNORECASE):
        return False  # Even a wrapper's informational line can contain a receipt.
    messages = {
        line for line in map(str.strip, stderr.splitlines())
        if line and not line.startswith(("sbatch: warning:", "sbatch: info:"))
        and not re.fullmatch(r"(?:[\w-]+ )?notice(?::.*)?", line, re.IGNORECASE)
    }
    # These details accompany a specific refusal. Alone they prove nothing.
    if _SIZE_REFUSAL in messages:
        messages -= _SIZE_DETAILS
    if _PARTITION_REFUSAL in messages:
        detail = (r"sbatch: error: (invalid partition specified: \S+|"
                  r"This job submission specifies an invalid partition: '[^']+'\. For a list of partitions, "
                  r"run 'sinfo --summarize'\.)")
        messages = {line for line in messages if not re.fullmatch(detail, line)}
    if _MEMORY_REFUSAL in messages:
        detail = (r"sbatch: error: This job submission requests the '[^']+' partition, but the requested memory "
                  r"per CPU \(\d+ MB\) exceeds the available memory per CPU \(\d+ MB\) for this partition\."
                  r"( Either request a partition that matches the requested memory per CPU, or request at most "
                  r"\d+ MB memory per CPU \(and when needed, increase the requested number of CPUs to increase "
                  r"the total memory\)\.)?")
        messages = {line for line in messages if not re.fullmatch(detail, line)}
    return bool(messages) and all(
        line in _REFUSALS or _INVALID_REQUEST.fullmatch(line)
        or re.fullmatch(r"sbatch: unrecognized option '--[^'\s]+'", line)
        for line in messages
    )


def _environment():
    """Without the settings that send a request to another cluster."""
    return {k: v for k, v in os.environ.items() if k not in _CLUSTERS}


def _call(*argv, timeout=60):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=_environment())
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


def cluster():
    """The name of the Slurm cluster that this machine uses, or None if we cannot tell."""
    global _cluster
    if _cluster is None:
        try:
            config = subprocess.run(["scontrol", "show", "config"], capture_output=True, text=True, timeout=10,
                                    env=_environment())
        except (OSError, subprocess.TimeoutExpired):
            return None
        found = re.search(r"^\s*ClusterName\s*=\s*(\S+)", config.stdout, re.MULTILINE)
        _cluster = found and found[1]
    return _cluster


def check_extra(extra):
    """These options affect how Praxic identifies jobs or checks reuse."""
    for flag in extra:
        key = flag.partition("=")[0]
        if flag.startswith("-M") or key.startswith("--cl"):
            raise Error(f"Praxic cannot follow jobs on another cluster, so it does not support {flag}. "
                        "Submit from a machine of that cluster")
        if (flag.startswith(("-c", "-G", "-N", "-t")) or
                key in ("--cpus-per-task", "--gpus", "--gpus-per-node", "--nodes", "--time")):
            raise Error(f"Use cores, gpus, nodes and minutes directly instead of {flag}")
        if flag.startswith("-a") or key in ("--ar", "--arr", "--arra", "--array"):
            raise Error("Slurm job arrays are unsupported. Use --jobs for multiple workers")
        if key.startswith("--req") and "--requeue".startswith(key):
            raise Error("Praxic workers use --no-requeue. Collect and resubmit unfinished targets")
        if flag.startswith("-J") or key == "--job-name":
            raise Error("Praxic needs the Slurm job name to recover interrupted submissions")
        if flag.startswith("-p") or key == "--partition":
            raise Error("Use --partition directly so Praxic can check GPU reuse")


def _per_cpu(memory, cores):
    return (memory + cores - 1) // cores


def _revision_hint(request):
    reason = request.get("reason", "").lower()
    if "qos" in reason:
        return "Check --qos for this account and partition. Inspect the options with praxic submit --dry-run"
    if "memory" not in reason and "--mem" not in reason:
        return "Inspect the requested job options, including --extra, with praxic submit --dry-run"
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


def add_submission_details(request, report):
    """Keep the original reply separate from IDs confirmed by the scheduler."""
    if "reason" in request:
        report["submission_error"] = request["reason"]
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
            command = ["sbatch", "--parsable", *flags, "--no-requeue", f"--job-name={name}", str(script)]
            capacities.append({**capacity, "kind": kind})
            allocation = {**size, "memory": capacity["memory"] or None, "minutes": capacity["minutes"]}
            slots.append({"name": name, "allocation": allocation, "sbatch": command,
                          "worker": [*worker, "--slot", str(slot)]})
    engine.check_fit(tasks, capacities)
    if found := next((name for name in _CLUSTERS if os.environ.get(name) and os.environ[name] != cluster()), None):
        raise Error(f"{found} sends jobs to the cluster {os.environ[found]}, where Praxic cannot follow them. Unset "
                    "it, or submit from a machine of that cluster")
    return slots, capacities


def announce(batch, jobs, request=None, outcomes=None, cluster=None, *, before=lambda: None):
    """Tell the workers which jobs to expect, once nobody submits any more."""
    news = {"jobs": jobs, "request": request or None, "outcomes": outcomes or {}, "cluster": cluster}
    told, current = announced(batch), Record(**news)
    if told != current:
        if receipt(batch, current, told):
            raise NewReceipt(f"More jobs or clusters became visible for {batch.name}. Try again")
        before()
        engine.save(batch / "jobs.json", news)


def announced(batch):
    """What a worker, or a client without a record of this pool, knows about its jobs."""
    try:
        return Record(**json.loads((batch / "jobs.json").read_bytes()))
    except (FileNotFoundError, ValueError):
        return Record()


class NewReceipt(Error):
    """The queue reply for a shorter or different list of jobs is unsafe to use."""


def receipt(batch, record, told):
    """What jobs.json knows that the submitter may not have saved in the records yet.

    A collector can have newer outcomes or have recovered another ID. Never shorten
    either list or forget that two clusters answered.
    """
    if told.jobs is None:
        return {}
    known = record.jobs or []
    common = min(len(known), len(told.jobs))
    if known[:common] != told.jobs[:common]:
        raise NewReceipt(f"The job IDs in {batch / 'jobs.json'} disagree with the records. "
                         "Check both lists with the scheduler before continuing")
    fields = {}
    if len(told.jobs) > len(known) or record.jobs is None:
        fields.update(jobs=told.jobs, request=told.request)
    if told.cluster and told.cluster != record.cluster:
        if not known or not record.cluster or record.cluster in told.cluster.split(" and "):
            fields["cluster"] = told.cluster
        elif told.cluster not in record.cluster.split(" and "):
            fields["cluster"] = f"{record.cluster} and {told.cluster}"
    return fields


def submit(batch, slots, known, state, where):
    """IDs follow the capacities of the pool in submission order. ``where`` is the cluster that we expect."""
    source = Path(__file__).resolve().parents[2]
    pool = batch.name

    def tell(request=None):
        try:
            announce(batch, known, request, cluster=where)
        except FileNotFoundError:
            if batch.exists():
                raise  # Otherwise someone confirmed that this pool ended, and it is in the archive.

    for slot, job in enumerate(slots):
        capacity = job["allocation"]
        script = Path(job["sbatch"][-1])
        command = shlex.join(job["worker"])
        script.write_text(
            f"#!/bin/sh\nexport PYTHONPATH={shlex.quote(str(source))}\nexec {command}\n"
        )
        # Only one request can be in flight. Without it in the database, no job of this slot exists.
        request = {"name": job["name"], "slot": slot, "cores": capacity["cores"], "memory": capacity["memory"] or None}
        if (batch / "cancel").exists():
            request.update(refused=True, reason="cancelled before submission")
            state.update(pool, request=request)
            tell(request)
            raise Error(f"Batch {pool} was cancelled during submission")
        state.update(pool, request=request)
        try:
            reply = _call(*job["sbatch"])
            if not re.fullmatch(r"[0-9]+(?:;[^;\s]+)?", reply.strip()):
                raise _UnconfirmedReply("Unexpected reply from sbatch", reply)
        except (_Rejected, _NotInstalled) as exc:
            reached = (batch / f"started-{slot}").exists() or any(
                engine._claim_owner(path).get("slot") == slot for path in (batch / "workers").iterdir())
            request["reason"] = str(exc)
            if reached or (not known and any(any((batch / d).iterdir())
                                             for d in ("workers", "results", "claims", "logs"))):
                state.update(pool, request=request)
                tell(request)
                raise Error(f"{exc}. A worker reached the batch. Submission uncertain. "
                            f"Run praxic collect {pool}") from None
            # Earlier workers may still finish. Keep the original allocation
            # for their final report without leaving a pending submission.
            state.update(pool, request={**request, "refused": True})
            tell({**request, "refused": True})
            raise _Rejected(f"{exc}. {_revision_hint(request)}") from None
        except Error as exc:
            request["reason"] = str(exc)
            if isinstance(exc, _UnconfirmedReply) and exc.stdout:
                request["stdout"] = exc.stdout
            state.update(pool, request=request)
            tell(request)
            raise Error(f"{exc}. Submission uncertain. Run praxic collect {pool}. "
                        f"Resolve the batch before retrying. {_revision_hint(request)}") from None
        job, _, told = reply.strip().partition(";")
        known.append(job)
        elsewhere = False
        if told and told != where:
            elsewhere = len(known) > 1 or told != cluster()
            # Jobs that were accepted earlier are where they are. With two clusters, only a person can say what ended.
            where = f"{where or 'an unknown one'} and {told}" if len(known) > 1 else told
        last = elsewhere or slot + 1 == len(slots)
        try:
            if last:
                tell()  # Before the change that ends the submission. After it, anyone may move the folder.
        finally:
            state.update(pool, jobs=known, request=None, cluster=where, **({"submitter": None} if last else {}))
        if elsewhere:
            raise Error(f"Slurm gave job {job} of pool {pool} to the cluster {told}, and this machine uses "
                        f"{cluster() or 'an unknown one'}. Nothing more was submitted. Manage the pool on {told}, or "
                        f"stop the job with scancel --clusters={told} {job}")
        if (batch / "cancel").exists():
            if not last:
                tell()
            _call("scancel", *known)
            raise Error(f"Batch {pool} was cancelled during submission")
    return known


def active_jobs(batch):
    """Jobs of this pool that accounting still lists as active, by name. For when the queue is silent."""
    prefix, date = job_name(batch, 0), batch.name[:8]
    states = _sacct("-S", f"{date[:4]}-{date[4:6]}-{date[6:]}",
                    name=lambda label: label == prefix or label.startswith(prefix + "-"))
    return {job: state for job, state in states.items() if state.partition(" ")[0] not in ENDED}


def _sacct(option, value, *, name=None, timeout=60):
    """Keep the full state. A terminal row cannot erase an active one."""
    try:
        listing = _call("sacct", "-nP", "-X", option, value, "-o", "JobIDRaw,JobName,State", timeout=timeout)
    except (Error, OSError):
        return {}
    states = {}
    for line in listing.splitlines():
        fields = line.split("|")
        if len(fields) != 3 or not fields[0].isdigit():
            continue
        job, label, state = fields
        if state and (name is None or name(label)) and (job not in states or states[job].partition(" ")[0] in ENDED):
            states[job] = state
    return states


class Scheduler:
    """One queue snapshot for all selected pools, including array components."""

    def __init__(self, ids, *, timeout=60):
        self.live, self.outcomes, self.names = {}, {}, {}
        self.error = None
        try:
            listed = _call("squeue", "--me", "--noheader", "--format=%i %T %j", timeout=timeout)
        except (Error, OSError) as exc:
            self.error, listed = str(exc), ""
        missing = set(ids)
        for line in listed.splitlines():
            if not line.strip():
                continue
            fields = line.split(None, 2)
            # Array elements and heterogeneous components belong to
            # their parent job. Preserve the full ID for scancel.
            parent = re.split(r"[_+]", fields[0], maxsplit=1)[0]
            if len(fields) < 2 or not parent.isdigit():
                self.error = f"Unexpected reply from squeue: {line!r}"
                continue
            job, state, *name = fields
            missing.discard(parent)
            if name:
                self.names.setdefault(name[0], set()).add(parent)
            if state not in ENDED:
                self.live.setdefault(parent, {})[job] = state
            elif job == parent:
                self.outcomes[parent] = state
        if missing:
            states = _sacct("-j", ",".join(sorted(missing)), timeout=timeout)
            self.outcomes.update({job: states[job] for job in missing & states.keys()})

    def recover(self, batch, name, *, confirm):
        """Recover exactly one interrupted submission, never guess an ID from its position."""
        matches = self.names.get(name)
        if matches:
            return next(iter(matches)) if len(matches) == 1 else None
        date = batch.name[:8]
        found = _sacct("-S", f"{date[:4]}-{date[4:6]}-{date[6:]}", name=name.__eq__)
        if confirm and self.live.keys() & found.keys():
            raise Error(f"Batch {batch.name} still has active jobs matching {name}")
        if len(found) == 1 and (confirm or next(iter(found.values())).partition(" ")[0] in ENDED):
            self.outcomes.update(found)
            return next(iter(found))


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
        starting = [r for r in fits if r["state"] in {
            "PENDING", "RUNNING", "REQUEUED", "REQUEUE_HOLD", "CONFIGURING", "awaiting worker", "submitting"}]
        if starting:
            kinds = ", ".join(dict.fromkeys(str(r["kind"]) for r in starting))
            states = ", ".join(dict.fromkeys(r["state"] for r in starting))
            waiting[name] = f"Waiting for kind {kinds} to start ({states})"
        elif any(r["state"] == "unconfirmed" for r in fits):
            waiting[name] = "Submission unconfirmed. Resolve the job before retrying"
        elif any(r["lifetime"] == "unknown" for r in fits):
            waiting[name] = "Worker status unknown. Check Slurm and retry collection"
        else:
            details = ", ".join(dict.fromkeys(f"kind {r['kind']} {r['state']}" for r in fits))
            waiting[name] = f"No present worker fits. {details}. Submit unfinished targets after the pool ends"
    for name, twin in manifest["twins"].items():
        if twin["of"] in waiting:
            waiting[name] = waiting[twin["of"]]
    return waiting
