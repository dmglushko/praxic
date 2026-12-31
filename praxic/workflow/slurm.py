"""Slurm commands, resource policy and evidence from its queue and accounting."""

import os
import re
import subprocess
import time

from ..store import Error
from . import machines
from .machines import Rejected

_cluster = None  # a name for the life of this process, or the next time to try after a failure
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
_LIMIT = re.compile(  # of the user or account. It may pass when other jobs end.
    re.escape(_CONTROLLER) + r"Job violates accounting/QOS policy(?: \([^)]*\))?")
_REFUSALS = {
    _MEMORY_REFUSAL, _SIZE_REFUSAL, _CONTROLLER + "Job dependency problem",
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
    if any(map(_LIMIT.fullmatch, messages)):
        messages = {line for line in messages if not re.fullmatch(r"sbatch: error: (?:QOS|Assoc)\w+", line)}
    return bool(messages) and all(
        line in _REFUSALS or _LIMIT.fullmatch(line) or _INVALID_REQUEST.fullmatch(line)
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
        raise Rejected(f"{argv[0]} is not installed here") from None
    except OSError as exc:
        raise Rejected(f"{argv[0]} cannot be started: {exc}") from None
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


def conditional(profiles):
    """Whether the caller has a condition for these jobs. Slurm takes only one."""
    return any(_dependency(p.get("extra", ())) for p in profiles)


def _dependency(extra):
    # sbatch accepts any beginning that fits no other option.
    return any(flag.startswith("-d") or len(key) > 4 and "--dependency".startswith(key)
               for flag in extra for key in [flag.partition("=")[0]])


def cluster():
    """The name of the Slurm cluster that this machine uses, or None if we cannot tell."""
    global _cluster
    if isinstance(_cluster, float):
        if time.monotonic() < _cluster:
            return None
        _cluster = None
    if _cluster is None:
        try:
            config = subprocess.run(["scontrol", "show", "config"], capture_output=True, text=True, timeout=10,
                                    env=_environment())
            found = re.search(r"^\s*ClusterName\s*=\s*(\S+)", config.stdout, re.MULTILINE)
        except (OSError, subprocess.TimeoutExpired):
            found = None
        if not found:
            # Checking many suppliers must leave time for the worker's next heartbeat.
            _cluster = time.monotonic() + 30
            return None
        _cluster = found[1]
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


class _Diagnostic(Error):
    """The command failed without a receipt. The site may recognize its explanation."""

    def __init__(self, message, stderr):
        super().__init__(message)
        self.stderr = stderr


class Slurm(machines.Machine):
    """Shared scheduler commands. Sites can specialize resource flags and diagnostics."""

    slurm_steps = True
    slurm_dependencies = True
    check_extra = staticmethod(check_extra)

    def memory(self, size, extra):
        supplied = {flag.partition("=")[0] for flag in extra}
        if supplied.intersection({"--mem", "--mem-per-cpu", "--mem-per-gpu"}):
            if size["memory"]:
                raise Error("Use --memory or -r memory alone. Remove the extra Slurm memory option")
            return None
        return super().memory(size, extra)

    def command(self, name, script, size, *, partition=None, account=None, qos=None, constraint=None, extra=()):
        if found := next((name for name in _CLUSTERS if os.environ.get(name) and os.environ[name] != cluster()), None):
            raise Error(f"{found} sends jobs to the cluster {os.environ[found]}, where Praxic cannot follow them. "
                        "Unset it, or submit from a machine of that cluster")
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
                raise Rejected(str(exc), later=any(map(_LIMIT.fullmatch, map(str.strip, exc.stderr.splitlines())))) from None
            raise
        if not re.fullmatch(r"[0-9]+(?:;[^;\s]+)?", reply.strip()):
            raise machines.UnconfirmedReply("Unexpected reply from sbatch", reply, "sbatch")
        job, _, self.receipt_cluster = reply.strip().partition(";")
        return job

    def poll(self, requests, *, timeout):
        return Scheduler(requests, timeout=timeout)

    def cancel(self, jobs):
        _call("scancel", *jobs)


def _sacct(option, value, *, name=None, timeout=60):
    """Keep every name for a number, even when looking for just one name."""
    labels, states = {}, {}
    try:
        listing = _call("sacct", "-nP", "-X", option, value, "-o", "JobIDRaw,JobName,State", timeout=timeout)
    except (Error, OSError):
        return labels, states
    for line in listing.splitlines():
        job, _, rest = line.partition("|")
        label, separator, state = rest.rpartition("|")
        # A step has its own name (often "batch"). An array element or
        # component can contradict ownership but cannot settle the parent.
        allocation = re.fullmatch(r"([0-9]+)(?:[_+][0-9]+)?", job)
        if not separator or not allocation:
            continue
        parent = allocation[1]
        labels.setdefault(parent, set()).add(label)
        if job != parent:
            continue
        # A terminal row cannot erase an active one.
        if state and (name is None or name(label)) and (job not in states or states[job].partition(" ")[0] in ENDED):
            states[job] = state
    return labels, states


class Scheduler(machines.Queue):
    """One queue snapshot for all selected pools, including array components."""

    def __init__(self, requests, *, timeout=60):
        super().__init__()
        self.cancel_by_receipt = True
        try:
            listed = _call("squeue", "--me", "--noheader", "--format=%i %T %j", timeout=timeout)
        except (Error, OSError) as exc:
            self.error, listed = str(exc), ""
        self.expected = {job: name for name, job in requests.items() if job}
        self._timeout = timeout
        missing = set(self.expected)
        for line in listed.splitlines():
            if not line.strip():
                continue
            fields = line.rstrip().split(None, 2)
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
                self._observe({parent: {name[0]}})
            if state not in ENDED:
                self.live.setdefault(parent, {})[job] = state
            elif job == parent:
                self.outcomes[parent] = state
        if missing:
            labels, states = _sacct("-j", ",".join(sorted(missing)), timeout=timeout)
            self._observe(labels)
            for job in missing & states.keys():
                target = self.outcomes if states[job].partition(" ")[0] in ENDED else self.accounting
                target[job] = states[job]

    def _observe(self, labels):
        """A lookup for one lost reply can also contradict an earlier receipt."""
        for job, names in labels.items():
            self.labels.setdefault(job, set()).update(names)

    def active_jobs(self, batch):
        # While the queue is unavailable, even a possible match vetoes confirmation.
        prefix, date = machines.job_name(batch, 0), batch.name[:8]
        labels, states = _sacct("-S", f"{date[:4]}-{date[4:6]}-{date[6:]}", timeout=self._timeout)
        self._observe(labels)
        return {job: state for job, state in states.items() if state.partition(" ")[0] not in ENDED
                and (job in self.expected or any(n == prefix or n.startswith(prefix + "-") for n in labels[job]))}

    def recover(self, batch, name, *, confirm):
        """Recover exactly one interrupted submission, never guess an ID from its position."""
        matches = self.names.get(name)
        if matches:
            job = super().recover(batch, name, confirm=confirm)
            if job:
                self.expected[job] = name
            return job
        date = batch.name[:8]
        labels, found = _sacct("-S", f"{date[:4]}-{date[4:6]}-{date[6:]}", name=name.__eq__, timeout=self._timeout)
        self._observe(labels)
        if confirm and self.live.keys() & found.keys():
            raise Error(f"Batch {batch.name} still has active jobs matching {name}")
        if len(found) == 1:
            job, state = next(iter(found.items()))
            if self.conflicts(name, job):
                return None
            if state.partition(" ")[0] in ENDED:
                self.outcomes[job] = state
            elif not confirm:
                return None
            # Explicit confirmation can override stale accounting. Only the ID was recovered.
            self.expected[job] = name
            return job
