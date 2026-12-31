"""Start workers through Slurm. Everything else is the same as on one machine."""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

from ..store import Error
from . import engine
from .state import Record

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
    _MEMORY_REFUSAL, _SIZE_REFUSAL, _CONTROLLER + "Job dependency problem",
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
        if key.startswith("--req") and "--requeue".startswith(key):
            raise Error("Praxic workers use --no-requeue. Collect and resubmit unfinished targets")
        if flag.startswith("-J") or key == "--job-name":
            raise Error("Praxic needs the Slurm job name to recover interrupted submissions")
        if flag.startswith("-p") or key == "--partition":
            raise Error("Use --partition directly so Praxic can check GPU reuse")


def conditional(profiles):
    """Whether the caller has a condition for these jobs. Slurm takes only one."""
    return any(_dependency(p.get("extra", ())) for p in profiles)


def _dependency(extra):
    # sbatch accepts any beginning that fits no other option.
    return any(flag.startswith("-d") or len(key) > 4 and "--dependency".startswith(key)
               for flag in extra for key in [flag.partition("=")[0]])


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


def requests(batch, tasks, *, profiles, automatic, after=None):
    """Size and validate every slot without reserving work or contacting Slurm.

    ``after`` is a condition on the jobs of other pools. Leave it out if ``conditional`` profiles bring their own.
    """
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
        if after:
            flags.append(f"--dependency={after}")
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
    return slots, capacities


def announce(batch, jobs, request=None, outcomes=None):
    """Tell the workers which jobs to expect, once nobody submits any more."""
    news = {"jobs": jobs, "request": request or None, "outcomes": outcomes or {}}
    if announced(batch) != Record(**news):
        engine.save(batch / "jobs.json", news)


def announced(batch):
    """What a worker, or a client without a record of this pool, knows about its jobs."""
    try:
        return Record(**json.loads((batch / "jobs.json").read_bytes()))
    except (FileNotFoundError, ValueError):
        return Record()


def submit(batch, slots, known, state):
    """IDs follow the capacities of the pool in submission order."""
    source = Path(__file__).resolve().parents[2]
    pool = batch.name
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
            announce(batch, known, request)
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
                announce(batch, known, request)
                raise Error(f"{exc}. A worker reached the batch. Submission uncertain. "
                            f"Run praxic collect {pool}") from None
            # Earlier workers may still finish. Keep the original allocation
            # for their final report without leaving a pending submission.
            state.update(pool, request={**request, "refused": True})
            announce(batch, known, {**request, "refused": True})
            raise _Rejected(f"{exc}. {_revision_hint(request)}") from None
        except Error as exc:
            request["reason"] = str(exc)
            if isinstance(exc, _UnconfirmedReply) and exc.stdout:
                request["stdout"] = exc.stdout
            state.update(pool, request=request)
            announce(batch, known, request)
            raise Error(f"{exc}. Submission uncertain. Run praxic collect {pool}. "
                        f"Resolve the batch before retrying. {_revision_hint(request)}") from None
        known.append(reply.strip().partition(";")[0])
        state.update(pool, jobs=known, request=None)
        if (batch / "cancel").exists():
            announce(batch, known)
            _call("scancel", *known)
            raise Error(f"Batch {pool} was cancelled during submission")
    announce(batch, known)
    return known


def _is_active(state):
    return state.partition(" ")[0] not in ENDED


def _sacct(option, value, *, timeout=60):
    """{job: {name: full state}} A terminal row cannot erase an active one."""
    found = {}
    try:
        listing = _call("sacct", "-nP", "-X", option, value, "-o", "JobIDRaw,JobName,State", timeout=timeout)
    except (Error, OSError):
        return found
    for line in listing.splitlines():
        job, _, rest = line.partition("|")
        name, mark, state = rest.rpartition("|")  # someone's job name can contain the separator
        if not mark or not job.isdigit():  # a step like 48.batch has a name of its own
            continue
        states = found.setdefault(job, {})
        known = states.setdefault(name, state)
        if state and not (known and _is_active(known)):
            states[name] = state
    return found


class Scheduler:
    """All that Slurm says during one command, for all selected pools.

    Two questions have separate answers here. Is a job ours? A number counts as ours only
    while every name that Slurm gives for it is the one we chose. After another name it stays
    disputed until the queue answers and Slurm gives only our name for it again.
    We neither cancel a disputed number nor rely on its state. See ``disputes``.

    Is anything still active? Whatever runs under one of our numbers or names forbids
    ``--confirm-ended``, whoever it belongs to. See ``refuse_live``.

    So make every query before the first decision.
    """

    def __init__(self, ids, *, timeout=60):
        self.live = {}  # {job: {full ID: state}} in the queue, with array and other components
        self.names = {}  # {name: jobs} in the queue
        self.labels = {}  # {job: every name that Slurm gave for it}
        self.outcomes = {}  # {job: state} of jobs that are not in the queue
        self.error = None
        self._timeout = timeout
        self._queued = set()
        try:
            listed = _call("squeue", "--me", "--noheader", "--format=%i %T %j", timeout=timeout)
        except (Error, OSError) as exc:
            self.error, listed = str(exc), ""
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
            self._queued.add(parent)
            if name:
                self.names.setdefault(name[0], set()).add(parent)
                self.labels.setdefault(parent, set()).add(name[0])
            if state not in ENDED:
                self.live.setdefault(parent, {})[job] = state
            elif job == parent:
                self.outcomes[parent] = state
        if missing := set(ids) - self._queued:
            self._account("-j", ",".join(sorted(missing)))

    def _account(self, option, value):
        """Ask accounting, and add the answer to what we know."""
        found = _sacct(option, value, timeout=self._timeout)
        for job, states in found.items():
            self.labels.setdefault(job, set()).update(states)
            if job in self._queued:
                continue  # the queue knows better
            for state in filter(None, states.values()):
                if not _is_active(self.outcomes.get(job, "COMPLETED")):
                    self.outcomes[job] = state
        return found

    def _account_since(self, batch):
        date = batch.name[:8]
        return self._account("-S", f"{date[:4]}-{date[4:6]}-{date[6:]}")

    def disputes(self, batch, ids, before):
        """{job: its other name} for the numbers of a pool that may belong to another job.

        Slurm uses numbers again, and users rename jobs. Both look the same. An answer
        without the number, or without a name, does not settle an earlier dispute.
        When the queue fails, accounting may describe only our earlier job.
        """
        found = {}
        for slot, job in enumerate(ids):
            others = self.labels.get(job, set()) - {job_name(batch, slot)}
            if others:
                found[job] = min(others)
            elif job in before and (self.error or job not in self.labels):
                found[job] = before[job]
        return found

    def refuse_live(self, batch, ids):
        """Raise if anything that could be ours is active. Accounting can lag, so ask it only without a queue."""
        if self.error:
            self._account_since(batch)
        prefix = job_name(batch, 0)
        ours = {job for job, names in self.labels.items()
                if any(name == prefix or name.startswith(prefix + "-") for name in names)} | set(ids)
        live = ours & self.live.keys()
        if self.error:
            live |= {job for job in ours & self.outcomes.keys() if _is_active(self.outcomes[job])}
        if live:
            others = self.disputes(batch, ids, {})
            jobs = ", ".join(f"{job} (now called {others[job]!r})" if job in others else job for job in sorted(live))
            raise Error(f"Pool {batch.name} still has active jobs: {jobs}")
        if self.live.keys() - set().union(*self.names.values()):
            raise Error(f"Cannot rule out active jobs for pool {batch.name}. Check squeue for job names")

    def recover(self, batch, name, *, confirm):
        """Recover exactly one interrupted submission, never guess an ID from its position."""
        queued = self.names.get(name)
        found = queued or [job for job, states in self._account_since(batch).items() if states.get(name)]
        if len(found) != 1:
            return None
        job, = found
        if self.labels[job] != {name}:
            return None
        # Accounting can lag. Only a person can say that a job has ended which it calls active.
        return job if queued or confirm or not _is_active(self.outcomes.get(job, "RUNNING")) else None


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
