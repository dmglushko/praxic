"""Plan and reserve single-use worker slots before asking a machine to start them."""

import json
import shlex
import sys
from pathlib import Path

from ..store import Error
from . import engine, machines
from .state import Record

_MARGIN = 60  # seconds to hand back unfinished commands before the allocation ends


class Rejected(Error):
    """The built-in adapter has evidence of a refusal."""


def add_submission_details(request, report):
    """Keep the original reply separate from IDs confirmed by the scheduler."""
    if "reason" in request:
        report["submission_error"] = request["reason"]
    if "stdout" in request:
        key = "sbatch_stdout" if request["program"] == "sbatch" else "submission_stdout"
        report[key] = request["stdout"]
    if (not report["running"] and report["unfinished"] and len(report["job_ids"]) <= request["slot"]
            and request.get("reason") != "cancelled before submission"):
        hint = request.get("hint", "Inspect the requested job options with praxic submit --dry-run")
        report.setdefault("warnings", []).append(hint)


def profiles(adapter, workers, **allocation):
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
                    raise Error("Worker extra must be a list of arguments")
                try:
                    adapter.check_extra(value)
                except Exception as exc:
                    raise Error(f"Invalid machine option: {exc}") from None
            else:
                raise Error(f"Unknown worker option {key!r}. Choose cores, memory, nodes, gpus, "
                            "minutes, jobs, partition, account, constraint, qos, python or extra")
        result.append(dict(spec))
    return result


def _worker(batch, size, python, slot):
    # Pin a moving venv directory, preserving its bin/python symlink. With
    # -P the submission directory cannot shadow our package on PYTHONPATH.
    executable = Path(sys.executable)
    interpreter = python or str(executable.parent.resolve() / executable.name)
    worker = [
        interpreter, "-P", "-m", "praxic.workflow", str(batch),
        "--cores", str(size["cores"]), "--nodes", str(size["nodes"]),
        "--walltime", str(size["minutes"] * 60 - _MARGIN),
    ]
    for key in ("memory", "gpus"):
        if size[key]:
            worker += [f"--{key}", str(size[key])]
    return [*worker, "--slot", str(slot)]


def requests(adapter, batch, tasks, *, profiles, automatic):
    """Size and validate every slot without reserving work or contacting the machine."""
    defaults = dict(cores=1, nodes=1, gpus=0, memory=0)
    if automatic:
        needs = [engine.per_node(t["resources"]) for t in tasks]
        defaults = {k: max(n[k] for n in needs) for k in defaults}
    slots, capacities = [], []
    for kind, profile in enumerate(profiles, 1):
        options = dict(profile)
        size = {k: options.pop(k, v) for k, v in defaults.items()}
        jobs = options.pop("jobs", 1)
        python = options.pop("python", None)
        size["minutes"] = options.pop("minutes", 60)
        try:
            budget = adapter.memory(dict(size), options.get("extra", ()))
            if budget is not None and (type(budget) is not int or budget < 1):
                raise Error("Expected a positive memory budget in MiB")
            if (budget or 0) < size["memory"]:
                raise Error("The machine cannot lower the requested memory")
            size["memory"] = budget
            if size["nodes"] > 1 and not adapter.slurm_steps:
                raise Error("Only Slurm steps support multiple nodes in this prototype")
            for _ in range(jobs):
                slot = len(slots)
                name = machines.job_name(batch, slot)
                script = script_path(batch, slot)
                command = adapter.command(name, script, dict(size), **options)
                if (not isinstance(command, list) or not command or not command[0]
                        or not all(isinstance(a, str) and "\0" not in a for a in command)):
                    raise Error("Machine command must be a nonempty argument list")
                capacities.append({**size, "memory": budget or 0, "kind": kind, "partition": options.get("partition")})
                slots.append({"name": name, "allocation": size, adapter.preview_key: command,
                              "worker": _worker(batch, size, python, slot)})
        except Exception as exc:
            raise Error(f"Cannot plan worker kind {kind}: {exc}") from None
    engine.check_fit(tasks, capacities)
    return slots, capacities


def script_path(batch, slot):
    return batch / (f"job-{slot}.sh" if slot else "job.sh")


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


def submit(adapter, ref, batch, slots, known, state):
    """IDs follow the capacities of the pool in submission order."""
    source = Path(__file__).resolve().parents[2]
    pool = batch.name
    for slot, job in enumerate(slots):
        capacity = job["allocation"]
        script = script_path(batch, slot)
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
            job_id = machines.ticket(adapter.submit(job[adapter.preview_key]))
            if job_id in known:
                raise Error(f"Duplicate job ID {job_id}")
        except Exception as exc:
            request["reason"] = str(exc) or type(exc).__name__
            if isinstance(exc, machines.UnconfirmedReply) and exc.stdout:
                request.update(stdout=exc.stdout, program=exc.program)
            try:
                request["hint"] = str(adapter.hint(dict(request)))
            except Exception:
                request["hint"] = "Check the submission with the machine before retrying"
            refused = isinstance(exc, Rejected) and ref["name"] == "slurm"
            if refused:
                # A worker contradicts even a recognized controller refusal.
                reached = (batch / f"started-{slot}").exists() or any(
                    engine._claim_owner(path).get("slot") == slot for path in (batch / "workers").iterdir())
                if reached or (not known and any(any((batch / d).iterdir())
                                                 for d in ("workers", "results", "claims", "logs"))):
                    request["reason"] += ". A worker reached the batch"
                else:
                    request["refused"] = True
            state.update(pool, request=request)
            announce(batch, known, request)
            if request.get("refused"):
                raise Rejected(f"{exc}. {request['hint']}") from None
            raise Error(f"{request['reason']}. Submission uncertain. Run praxic collect {pool}. "
                        f"Resolve the batch before retrying. {request['hint']}") from None
        known.append(job_id)
        state.update(pool, jobs=known, request=None)
        if (batch / "cancel").exists():
            announce(batch, known)
            machines.cancel(ref, known)
            raise Error(f"Batch {pool} was cancelled during submission")
    announce(batch, known)
    return known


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
        starting = [r for r in fits if r["eligible"] or r["state"] in {"awaiting worker", "submitting"}]
        if starting:
            kinds = ", ".join(dict.fromkeys(str(r["kind"]) for r in starting))
            states = ", ".join(dict.fromkeys(r["state"] for r in starting))
            waiting[name] = f"Waiting for kind {kinds} to start ({states})"
        elif any(r["state"] == "unconfirmed" for r in fits):
            waiting[name] = "Submission unconfirmed. Resolve the job before retrying"
        elif any(r["lifetime"] == "unknown" for r in fits):
            waiting[name] = "Worker status unknown. Check the machine and retry collection"
        else:
            details = ", ".join(dict.fromkeys(f"kind {r['kind']} {r['state']}" for r in fits))
            waiting[name] = f"No present worker fits. {details}. Submit unfinished targets after the pool ends"
    for name, twin in manifest["twins"].items():
        if twin["of"] in waiting:
            waiting[name] = waiting[twin["of"]]
    return waiting
