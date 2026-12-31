"""What an allocation service can tell Praxic. See the machine example in the guide."""

import inspect
import os
import re
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path

from ..store import Error, digest


class Rejected(Error):
    """Raise only if the service definitively refused the request without accepting it."""

    def __init__(self, message, *, later=False):
        super().__init__(message)
        self.later = later


class UnconfirmedReply(Error):
    """Keep the original reply separate from the ID confirmed by a later poll."""

    def __init__(self, message, stdout, program):
        self.message = message
        self.stdout = stdout
        self.program = program
        super().__init__(f"{message}. Unconfirmed {program} stdout: {stdout!r}")


class Machine(ABC):
    """One single-start worker per request. A job ID is meaningful only on this machine."""

    slurm_dependencies = False  # accepts --dependency on jobs of this machine
    slurm_steps = False  # srun, Slurm environment and GPU placement inside an allocation

    def check_options(self, options):
        """Check the supplied keywords even when there is no work left to size."""
        inspect.signature(self.command).bind(None, None, None, **options)
        if "extra" in options:
            self.check_extra(options["extra"])

    def check_extra(self, extra):
        """Check site options even if every result can be reused."""
        return None

    def memory(self, size, extra):
        """Return the worker's memory budget in MiB per node."""
        return size["memory"] or 2048 * size["cores"]

    @abstractmethod
    def command(self, name, script, size, **options):
        """Pure. Return argv, or a JSON object for submit, to start the supplied script once."""

    def submit(self, command):
        """Ask once and return the exact ticket. Only Rejected signals a definite refusal."""
        try:
            done = subprocess.run(command, timeout=60, text=True, capture_output=True)
        except subprocess.TimeoutExpired as exc:
            partial = (exc.stdout or b"").decode(errors="replace")
            raise UnconfirmedReply(f"{command[0]} timed out", partial, command[0]) from None
        if done.returncode:
            reason = f"{command[0]} failed: {done.stderr.strip() or done.returncode}"
            raise UnconfirmedReply(reason, done.stdout, command[0])
        try:
            return ticket(done.stdout.strip())
        except Error as exc:
            raise UnconfirmedReply(str(exc), done.stdout, command[0]) from None

    @abstractmethod
    def poll(self, requests, *, timeout):
        """Read only. Map request names to observations in a Queue. An ID can be None."""

    @abstractmethod
    def cancel(self, jobs):
        """Stop these jobs. Each ticket maps to its expected request name."""

    def hint(self, request):
        return "Check the machine's records for this request before retrying"


def ticket(value):
    if not isinstance(value, str) or not value.isprintable() or not re.fullmatch(r"[^\s-]\S*", value):
        raise Error(f"Expected a single job ID, got {value!r}")
    return value


class Queue:
    """One poll. No observation means unknown. A live observation always wins."""

    def __init__(self):
        self.live = {}  # job -> {component to cancel: state}
        self.outcomes = {}
        self.accounting = {}  # possibly stale evidence of life, insufficient for new work
        self.names = {}
        self.labels = {}  # job -> all allocation names, including those from recovery queries
        self.cancel_by_receipt = False  # Some services can cancel known IDs even if their listing failed.
        self.error = None
        self.recovered = {}
        self.blocked = None

    def _record(self, name, job, state):
        ticket(job)
        if not isinstance(state, str) or not state:
            raise Error(f"Missing job state for {job}")
        if not isinstance(name, str) or not name:
            raise Error(f"Missing request name for {job}")
        self.names.setdefault(name, set()).add(job)
        self.labels.setdefault(job, set()).add(name)

    def active(self, name, job, state="PENDING"):
        self._record(name, job, state)
        self.live.setdefault(job, {})[job] = state

    def ended(self, name, job, state="ended"):
        self._record(name, job, state)
        self.outcomes[job] = state

    def conflicts(self, name, job):
        return bool(self.labels.get(job, set()) - {name} or self.names.get(name, set()) - {job})

    def disputes(self, selected, before):
        """Keep a conflicting name by job ID until a successful poll identifies that allocation again.

        An outage can leave only stale accounting. A missing job or an unnamed row proves nothing.
        """
        found = {}
        for name, job in selected.items():
            if job is None:
                continue
            labels = self.labels.get(job, set())
            if others := labels - {name}:
                found[job] = min(others)
            elif job in before and (self.error or not labels or self.conflicts(name, job)
                                    or job not in self.live and job not in self.accounting and job not in self.outcomes):
                found[job] = before[job]
        return found

    def recover(self, batch, name, *, confirm):
        matches = self.names.get(name, ())
        if len(matches) == 1:
            job = next(iter(matches))
            if not self.conflicts(name, job):
                return job

    def active_jobs(self, batch):
        """Extra check during explicit confirmation if this poll failed."""
        return self.accounting

    def refuse_live(self, batch, selected):
        """Check every poll during confirmation, even when ownership is in doubt."""
        if self.blocked:
            raise Error(self.blocked)
        expected = {job: name for name, job in selected.items() if job}
        prefix = job_name(batch, 0)
        named = {job for job, labels in self.labels.items()
                 if any(name == prefix or name.startswith(prefix + "-") for name in labels)}
        live = self.live.keys() & (named | expected.keys())
        if self.error:
            live |= self.accounting.keys()
        if live:
            details = []
            for job in sorted(live):
                other = sorted(self.labels.get(job, set()) - {expected.get(job)})
                details.append(f"{job} (now called {other[0]!r})" if job in expected and other else job)
            raise Error(f"Pool {batch.name} still has active jobs: {', '.join(details)}")
        if self.live.keys() - set().union(*self.names.values()):
            raise Error(f"Cannot rule out active jobs for pool {batch.name}. Check the queue for job names")


def job_name(batch, slot):
    return f"praxic-{batch.name}" + (f"-{slot + 1}" if slot else "")


def requests(batch, ids, pending=None):
    known = {job_name(batch, i): job for i, job in enumerate(ids)}
    if pending:
        known.setdefault(pending, None)
    return known


def load(name, expected=None):
    """Only load code installed by the caller. Never take a path or code from a study."""
    if name == "slurm":
        from .delftblue import Adapter

        return Adapter(), {"name": name}
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise Error(f"Invalid machine name {name!r}")
    directory = Path(os.environ.get("PRAXIC_MACHINES", Path.home() / ".config/praxic/machines"))
    if not directory.is_absolute():
        raise Error("PRAXIC_MACHINES must be an absolute path")
    path = directory / f"{name}.py"
    from .adapter_process import Client

    try:
        if expected is not None:
            return Client(path, expected), expected
        ref = {"name": name, "sha256": digest(path.read_bytes())}
        client = Client(path, ref)
        client.slurm_steps, client.slurm_dependencies = client.call("capabilities")
        if type(client.slurm_steps) is not bool or type(client.slurm_dependencies) is not bool:
            raise Error("slurm_steps and slurm_dependencies must be booleans")
        return client, ref
    except Exception as exc:
        raise Error(f"Cannot load machine {name} from {path}: {exc}") from None


def installed(ref):
    adapter, _ = load(ref["name"], ref)
    return adapter


def observe(adapter, selected, timeout, recover, check):
    """Do any extra accounting queries in the same process as the queue query."""
    queue = adapter.poll(selected, timeout=timeout)
    if not isinstance(queue, Queue):
        raise Error("poll must return a Queue")
    if queue.error and check:
        queue.accounting.update(queue.active_jobs(Path(check)))
    if not queue.error:
        for name, (batch, confirm) in recover.items():
            try:
                queue.recovered[name] = queue.recover(Path(batch), name, confirm=confirm)
            except Error as exc:
                if not confirm:
                    raise
                queue.blocked = str(exc)
    return queue


def grouped(pools):
    """Poll each machine installation once. A ticket only has meaning there."""
    groups = {}
    for pool in pools:
        key = pool.machine["name"], pool.machine.get("sha256")
        groups.setdefault(key, []).append(pool)
    for group in groups.values():
        yield group, {name: job for pool in group for name, job in pool.requests.items()}


def poll(ref, selected, *, timeout=60, recover=None, check=None):
    try:
        adapter = installed(ref)
        args = selected, timeout, recover or {}, str(check) if check else None
        if isinstance(adapter, Machine):
            queue = observe(adapter, *args)
        else:
            queue = adapter.observe(*args)
    except Exception as exc:
        queue = Queue()
        queue.error = f"Cannot check {ref['name']} jobs: {exc}"
    return queue


def cancel(ref, jobs):
    try:
        installed(ref).cancel(jobs)
    except Exception as exc:
        raise Error(f"Cannot cancel {ref['name']} jobs: {exc}") from None
