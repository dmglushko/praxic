"""Run one call in a separate process with a timeout and the caller's permissions."""

import json
import os
import signal
import subprocess
import sys
import traceback
from contextlib import suppress
from pathlib import Path
from types import ModuleType

from ..store import Error, digest
from . import machines

_TIMEOUT = 30  # Includes starting Python and importing the adapter on a busy login node.


class Client:
    def __init__(self, path, ref):
        self.path = path
        self.ref = ref

    def call(self, method, *args):
        timeout = {"observe": machines.POLL_TIMEOUT, "cancel": machines.POLL_TIMEOUT, "submit": 65}.get(method, _TIMEOUT)
        source = Path(__file__).resolve().parents[2]
        payload = json.dumps([str(self.path), self.ref, method, args], allow_nan=False).encode()
        with subprocess.Popen([sys.executable, "-P", "-m", "praxic.workflow.adapter_process"],
                              env={**os.environ, "PYTHONPATH": str(source)},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True) as process:
            try:
                reply, _ = process.communicate(payload, timeout=timeout)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                if method in ("check_options", "memory", "command"):
                    advice = "No jobs were submitted for this request. Check the adapter and try again with --dry-run"
                else:
                    advice = "Check the jobs on the machine before retrying"
                raise machines.AdapterTimeout(
                    f"Machine {self.ref['name']} {method} timed out. The adapter did not answer within {timeout} seconds. "
                    f"{advice}") from None
        if process.returncode or not reply:
            raise Error(f"Machine {self.ref['name']} {method} exited without a reply")
        response = json.loads(reply)
        if "rejected" in response:
            raise machines.Rejected(response["rejected"], later=response["later"])
        if "unconfirmed" in response:
            raise machines.UnconfirmedReply(*response["unconfirmed"])
        if "error" in response:
            raise Error(response["error"])
        return response["result"]

    def check_options(self, options):
        # Every plan checks options first. Ask for the capabilities in the same process.
        self.slurm_steps, self.slurm_dependencies = self.call("check_options", options)
        if type(self.slurm_steps) is not bool or type(self.slurm_dependencies) is not bool:
            raise Error("slurm_steps and slurm_dependencies must be booleans")

    def memory(self, size, extra):
        return self.call("memory", size, extra)

    def command(self, name, script, size, **options):
        return self.call("command", name, str(script), size, options)

    def submit(self, command):
        job, self.receipt_cluster = self.call("submit", command)
        return job

    def hint(self, request):
        return self.call("hint", request)

    def observe(self, selected, timeout, recover, check):
        data = self.call("observe", selected, min(timeout, machines.POLL_TIMEOUT), recover, check)
        queue = machines.Queue()
        for key in vars(queue):
            setattr(queue, key, data[key])
        for key in ("names", "labels"):
            setattr(queue, key, {name: set(items) for name, items in data[key].items()})
        return queue

    def cancel(self, jobs):
        self.call("cancel", jobs)


def _load(path, ref):
    try:
        source = path.read_bytes()
    except OSError as exc:
        raise Error(f"Cannot load machine {ref['name']} from {path}: {exc}") from None
    if digest(source) != ref["sha256"]:
        raise Error(f"Machine {ref['name']} changed. Restore {path} with SHA-256 {ref['sha256']}")
    sys.path.insert(0, str(path.parent))  # Allow helpers beside the trusted adapter.
    module = ModuleType("_praxic_machine")
    sys.modules[module.__name__] = module  # Needed by dataclasses with postponed annotations.
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec"), module.__dict__)
    adapter = module.Adapter()
    if not isinstance(adapter, machines.Machine):
        raise Error("Adapter must inherit from Machine")
    return adapter


def _invoke(path, ref, method, args):
    adapter = _load(Path(path), ref)
    if method == "check_options":
        adapter.check_options(*args)
        return adapter.slurm_steps, adapter.slurm_dependencies
    if method == "command":
        name, script, size, options = args
        request = adapter.command(name, Path(script), size, **options)
        if isinstance(request, dict) and type(adapter).submit is machines.Machine.submit:
            raise Error("Provide submit(request) to handle a structured request")
        return request
    if method == "submit":
        return adapter.submit(*args), getattr(adapter, "receipt_cluster", None)
    if method == "observe":
        queue = machines.observe(adapter, *args)
        return {**{k: getattr(queue, k) for k in vars(machines.Queue())},
                **{key: {k: sorted(v) for k, v in getattr(queue, key).items()} for key in ("names", "labels")}}
    return getattr(adapter, method)(*args)


def main():
    # Keep one private reply descriptor. Even a command run by the adapter may print.
    with os.fdopen(os.dup(1), "w") as reply:
        os.dup2(2, 1)
        path, *args = json.load(sys.stdin)
        try:
            result = _invoke(path, *args)
            response = json.dumps({"result": result}, allow_nan=False)
        except machines.Rejected as exc:
            response = json.dumps({"rejected": str(exc), "later": exc.later})
        except machines.UnconfirmedReply as exc:
            response = json.dumps({"unconfirmed": [exc.message, exc.stdout, exc.program]})
        except Error as exc:
            response = json.dumps({"error": str(exc)})
        except BaseException as exc:
            frames = traceback.extract_tb(exc.__traceback__)
            fallback = exc if isinstance(exc, SyntaxError) else frames[-1]
            where = next((frame for frame in reversed(frames) if frame.filename == path), fallback)
            response = json.dumps({"error": f"{where.filename}:{where.lineno}: {type(exc).__name__}: {exc}"})
        reply.write(response)


if __name__ == "__main__":
    main()
