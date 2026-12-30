"""What an allocation service can tell Praxic. See the machine example in the guide."""

import os
import re
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from types import ModuleType

from ..store import Error, digest


class UnconfirmedReply(Error):
    """Keep the original reply separate from the ID confirmed by a later poll."""

    def __init__(self, message, stdout, program):
        self.stdout = stdout
        self.program = program
        super().__init__(f"{message}. Unconfirmed {program} stdout: {stdout!r}")


class Machine(ABC):
    """One single-start worker per request. A job ID is meaningful only on this machine."""

    slurm_steps = False  # srun, Slurm environment and GPU placement inside an allocation
    preview_key = "command"

    def check_extra(self, extra):
        """Check site options even if every result can be reused."""
        return None

    def memory(self, size, extra):
        """Return the worker's memory budget in MiB per node."""
        return size["memory"] or 2048 * size["cores"]

    @abstractmethod
    def command(self, name, script, size, **options):
        """Pure. Return argv to arrange one execution of 'sh SCRIPT'."""

    def submit(self, command):
        """Ask once and return the exact ticket. Any exception leaves the request open."""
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
        """Ask the service to stop these tickets. Workers also check a stop file."""

    def hint(self, request):
        return "Check the machine's records for this request before retrying"


def ticket(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:@/+\-]*", value):
        raise Error(f"Expected a single job ID, got {value!r}")
    return value


class Queue:
    """One poll. No observation means unknown. A live observation always wins."""

    def __init__(self):
        self.live = {}  # job -> {component to cancel: state}
        self.outcomes = {}
        self.accounting = {}  # possibly stale evidence of life, insufficient for new work
        self.names = {}
        self.error = None

    def _record(self, name, job, state):
        ticket(job)
        if not isinstance(state, str) or not state:
            raise Error(f"Missing job state for {job}")
        if not isinstance(name, str) or not name:
            raise Error(f"Missing request name for {job}")
        self.names.setdefault(name, set()).add(job)

    def active(self, name, job, state="PENDING"):
        self._record(name, job, state)
        self.live.setdefault(job, {})[job] = state

    def ended(self, name, job, state="ended"):
        self._record(name, job, state)
        self.outcomes[job] = state

    def recover(self, batch, name, *, confirm):
        matches = self.names.get(name, ())
        if len(matches) == 1:
            job = next(iter(matches))
            if all(job not in jobs for other, jobs in self.names.items() if other != name):
                return job

    def active_jobs(self, batch):
        """Extra check during explicit confirmation if this poll failed."""
        return self.accounting


def job_name(batch, slot):
    return f"praxic-{batch.name}" + (f"-{slot + 1}" if slot else "")


def requests(batch, ids, pending=None):
    known = {job_name(batch, i): job for i, job in enumerate(ids)}
    if pending:
        known[pending] = None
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
    try:
        source = path.read_bytes()
        ref = {"name": name, "sha256": digest(source)}
        if expected is not None and ref != expected:
            raise Error(f"Machine {name} changed. Restore {path} with SHA-256 {expected.get('sha256')}")
        module = ModuleType(name)
        module.__file__ = str(path)
        # Execute exactly the bytes checked above, even after a same-size edit within one second.
        exec(compile(source, str(path), "exec"), module.__dict__)
        adapter = module.Adapter()
        if not isinstance(adapter, Machine):
            raise Error("Adapter must inherit from Machine")
        return adapter, ref
    except Exception as exc:
        raise Error(f"Cannot load machine {name} from {path}: {exc}") from None


def installed(ref):
    adapter, _ = load(ref["name"], ref)
    return adapter


def poll(ref, selected, *, timeout=60):
    try:
        queue = installed(ref).poll(selected, timeout=timeout)
        if not isinstance(queue, Queue):
            raise Error("poll must return a Queue")
    except Exception as exc:
        queue = Queue()
        queue.error = f"Cannot check {ref['name']} jobs: {exc}"
    return queue


def cancel(ref, jobs):
    try:
        installed(ref).cancel(jobs)
    except Exception as exc:
        raise Error(f"Cannot cancel {ref['name']} jobs: {exc}") from None
