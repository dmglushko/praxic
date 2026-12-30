"""Slurm commands, resource policy and evidence from its queue and accounting."""

import re
import subprocess

from ..store import Error
from . import machines
from .machines import Rejected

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


def _refused(stderr, details):
    """Every diagnostic except notices, warnings and information must agree."""
    if re.search(r"\bSubmitted batch job [0-9]+", stderr, re.IGNORECASE):
        return False  # Even a wrapper's informational line can contain a receipt.
    messages = {
        line for line in map(str.strip, stderr.splitlines())
        if line and not line.startswith(("sbatch: warning:", "sbatch: info:"))
        and not re.fullmatch(r"(?:[\w-]+ )?notice(?::.*)?", line, re.IGNORECASE)
    }
    messages = details(messages)
    return bool(messages) and all(
        line in _REFUSALS or _INVALID_REQUEST.fullmatch(line)
        or re.fullmatch(r"sbatch: unrecognized option '--[^'\s]+'", line)
        for line in messages
    )


def _call(*argv, timeout=60):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise Rejected(f"{argv[0]} is not installed here") from None
    except subprocess.TimeoutExpired as exc:
        if argv[0] == "sbatch" and exc.stdout:
            raise machines.UnconfirmedReply("sbatch did not answer", exc.stdout.decode(errors="replace"), "sbatch") from None
        raise Error(f"{argv[0]} did not answer") from None
    if done.returncode:
        message = f"{argv[0]} failed: {done.stderr.strip() or done.returncode}"
        if argv[0] == "sbatch":
            # A wrapper can fail its own checks after queuing the job.
            if done.stdout:
                raise machines.UnconfirmedReply(message, done.stdout, "sbatch")
            if done.returncode > 0:
                raise _Diagnostic(message, done.stderr)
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


class _Diagnostic(Error):
    """The command failed without a receipt. The site may recognize its explanation."""

    def __init__(self, message, stderr):
        super().__init__(message)
        self.stderr = stderr


class Slurm(machines.Machine):
    """Shared scheduler commands. Sites can specialize resource flags and diagnostics."""

    slurm_steps = True
    check_extra = staticmethod(check_extra)

    def memory(self, size, extra):
        supplied = {flag.partition("=")[0] for flag in extra}
        if supplied.intersection({"--mem", "--mem-per-cpu", "--mem-per-gpu"}):
            if size["memory"]:
                raise Error("Use --memory or -r memory alone. Remove the extra Slurm memory option")
            return None
        return super().memory(size, extra)

    def command(self, name, script, size, *, partition=None, account=None, qos=None, constraint=None, extra=()):
        options = [
            f"--output={script.parent}/logs/slurm-%j",
            f"--nodes={size['nodes']}",
            f"--cpus-per-task={size['cores']}",
            f"--time={size['minutes']}",
            "--signal=B:USR1@30",
        ]
        options += self.resources(size, extra)
        if size["gpus"]:
            options.append(f"--gpus-per-node={size['gpus']}")
        for key, value in (
            ("partition", partition), ("account", account), ("qos", qos), ("constraint", constraint)
        ):
            if value:
                options.append(f"--{key}={value}")
        return ["sbatch", "--parsable", *options, *extra, "--no-requeue", f"--job-name={name}", str(script)]

    def resources(self, size, extra):
        return [f"--mem={size['memory']}M"] if size["memory"] else []

    def details(self, messages):
        return messages

    def submit(self, command):
        try:
            reply = _call(*command)
        except _Diagnostic as exc:
            if _refused(exc.stderr, self.details):
                raise Rejected(str(exc)) from None
            raise
        if not re.fullmatch(r"[0-9]+(?:;[^;\s]+)?", reply.strip()):
            raise machines.UnconfirmedReply("Unexpected reply from sbatch", reply, "sbatch")
        return reply.strip().partition(";")[0]

    def poll(self, requests, *, timeout):
        return Scheduler((job for job in requests.values() if job), timeout=timeout)

    def cancel(self, jobs):
        _call("scancel", *jobs)


def active_jobs(batch):
    """Jobs of this pool that accounting still lists as active, by name. For when the queue is silent."""
    prefix, date = machines.job_name(batch, 0), batch.name[:8]
    states = _sacct("-S", f"{date[:4]}-{date[4:6]}-{date[6:]}",
                    name=lambda label: label == prefix or label.startswith(prefix + "-"))
    return {job: state for job, state in states.items() if state.partition(" ")[0] not in ENDED}


def _sacct(option, value, *, name=None, timeout=60, labels=None):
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
        # A reused ID can refer to another Praxic request in accounting too.
        if labels is not None and label.startswith("praxic-"):
            labels.setdefault(label, set()).add(job)
        if state and (name is None or name(label)) and (job not in states or states[job].partition(" ")[0] in ENDED):
            states[job] = state
    return states


class Scheduler(machines.Queue):
    """One queue snapshot for all selected pools, including array components."""

    def __init__(self, ids, *, timeout=60):
        super().__init__()
        self.cancel_by_receipt = True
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
            states = _sacct("-j", ",".join(sorted(missing)), timeout=timeout, labels=self.names)
            for job in missing & states.keys():
                target = self.outcomes if states[job].partition(" ")[0] in ENDED else self.accounting
                target[job] = states[job]

    def active_jobs(self, batch):
        return {**self.accounting, **active_jobs(batch)}

    def recover(self, batch, name, *, confirm):
        """Recover exactly one interrupted submission, never guess an ID from its position."""
        matches = self.names.get(name)
        if matches:
            return super().recover(batch, name, confirm=confirm)
        date = batch.name[:8]
        found = _sacct("-S", f"{date[:4]}-{date[4:6]}-{date[6:]}", name=name.__eq__)
        if confirm and self.live.keys() & found.keys():
            raise Error(f"Batch {batch.name} still has active jobs matching {name}")
        if len(found) == 1:
            job, state = next(iter(found.items()))
            if state.partition(" ")[0] in ENDED:
                self.outcomes[job] = state
            elif not confirm:
                return None
            # Explicit confirmation can override stale accounting. Only the ID was recovered.
            return job
