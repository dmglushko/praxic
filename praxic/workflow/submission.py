"""Plan and reserve single-use worker slots before asking a machine to start them."""

import json
import os
import shlex
import sys
from pathlib import Path

from ..store import Error
from . import engine, machines, slurm
from .state import Record

_MARGIN = 60  # seconds to hand back unfinished commands before the allocation ends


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
    result, checked = [], []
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
            else:
                raise Error(f"Unknown worker option {key!r}. Choose cores, memory, nodes, gpus, "
                            "minutes, jobs, partition, account, constraint, qos, python or extra")
        options = {k: v for k, v in spec.items() if k in ("account", "partition", "constraint", "qos", "extra")}
        try:
            if options not in checked:
                adapter.check_options(options)
                checked.append(options)
        except machines.AdapterTimeout:
            raise
        except Exception as exc:
            raise Error(f"Invalid machine option: {exc}") from None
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


def requests(adapter, batch, tasks, *, profiles, automatic, after=None, prepared=None):
    """Size and validate every slot without reserving work or contacting the machine.

    For one pool and set of profiles, only the automatic sizes and dependency can change
    between checking individual commands, preparing the whole batch and retrying a reservation.
    """
    defaults = dict(cores=1, nodes=1, gpus=0, memory=0)
    if automatic:
        needs = [engine.per_node(t["resources"]) for t in tasks]
        defaults = {k: max(n[k] for n in needs) for k in defaults}
    key = tuple(defaults.items()), after
    if prepared is not None and key in prepared:
        slots, capacities = prepared[key]
        engine.check_fit(tasks, capacities)
        return slots, capacities
    slots, capacities = [], []
    for kind, profile in enumerate(profiles, 1):
        options = dict(profile)
        size = {k: options.pop(k, v) for k, v in defaults.items()}
        if after:
            options["extra"] = [*options.get("extra", ()), f"--dependency={after}"]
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
                argv = (isinstance(command, list) and command and command[0]
                        and all(isinstance(a, str) and "\0" not in a for a in command))
                if not argv and not isinstance(command, dict):
                    raise Error("Expected a nonempty argument list or a JSON object")
                field = "sbatch" if argv and command[0] == "sbatch" else "command"
                capacities.append({**size, "memory": budget or 0, "kind": kind, "partition": options.get("partition")})
                slots.append({"name": name, "allocation": size, field: command,
                              "worker": _worker(batch, size, python, slot)})
        except Exception as exc:
            raise Error(f"Cannot plan worker kind {kind}: {exc}") from None
    if prepared is not None:
        prepared[key] = slots, capacities
    engine.check_fit(tasks, capacities)
    return slots, capacities


def script_path(batch, slot):
    return batch / (f"job-{slot}.sh" if slot else "job.sh")


def announce(batch, jobs, request=None, outcomes=None, cluster=None, *, before=lambda: None):
    """Tell the workers which jobs to expect, once nobody submits any more."""
    news = {"jobs": jobs, "request": request or None, "outcomes": outcomes or {}, "cluster": cluster}
    told, current = announced(batch), Record(**news)
    if told != current:
        if receipt(batch, current, told):
            raise NewReceipt(f"More jobs or clusters became visible for {batch.name}. Try again")
        before()
        try:
            engine.save(batch / "jobs.json", news)
        except OSError as exc:
            raise Error(f"Cannot update jobs.json for {batch.name} ({exc})") from None


def announced(batch):
    """What a worker, or a client without a record of this pool, knows about its jobs."""
    try:
        news = json.loads((batch / "jobs.json").read_bytes())
        jobs, request, outcomes = news["jobs"], news.get("request"), news.get("outcomes", {})
        if not isinstance(jobs, list) or not all(machines.ticket(job) for job in jobs):
            raise ValueError
        if request is not None and (not isinstance(request, dict) or type(request.get("slot")) is not int
                                    or not isinstance(request.get("name"), str)
                                    or "refused" in request and not isinstance(request.get("reason"), str)
                                    or "stdout" in request and not isinstance(request.get("program"), str)):
            raise ValueError
        if (not isinstance(outcomes, dict) or not isinstance(outcomes.get("disputes", {}), dict)
                or any(not isinstance(value, str) for key, value in outcomes.items() if key != "disputes")
                or any(not isinstance(label, str) for label in outcomes.get("disputes", {}).values())):
            raise ValueError
        cluster = news.get("cluster")
        if cluster is not None and not isinstance(cluster, str):
            raise ValueError
        return Record(jobs=jobs, request=request, outcomes=outcomes, cluster=cluster)
    except (Error, OSError, ValueError, KeyError, TypeError):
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


def other_tickets(records, machine, pool):
    """A ticket is unique across active pools on the machine, even across adapter edits."""
    return {job for name, record in records.items()
            if name != pool and record.machine and record.machine["name"] == machine["name"]
            for job in record.jobs or ()}


def submit(adapter, ref, batch, slots, known, state):
    """IDs follow the capacities of the pool in submission order."""
    source = Path(__file__).resolve().parents[2]
    pool = batch.name
    owner = state.active()[pool]
    where = owner.cluster

    def still_ours():
        state.records.check_fence()
        current = state.active().get(pool)
        if not current or current.submitter != owner.submitter:
            raise Error(f"Pool {pool} no longer expects this submitter. Check its jobs before continuing")
        return current

    def tell(request=None):
        # A collector on another machine may already know the fate of earlier
        # slots. Never replace that evidence with a bare list of tickets.
        while True:
            outcomes = still_ours().outcomes
            announce(batch, known, request, outcomes, where, before=still_ours)
            if still_ours().outcomes == outcomes:
                return

    for slot, job in enumerate(slots):
        capacity = job["allocation"]
        script = script_path(batch, slot)
        command = shlex.join(job["worker"])
        log = batch / "logs" / f"worker-{job['name']}"
        environment = f"export PYTHONPATH={shlex.quote(str(source))}\n"
        # A Slurm job can also need an installed adapter to check another pool.
        directory = str(adapter.path.parent) if "sha256" in ref else os.environ.get("PRAXIC_MACHINES")
        if directory is not None:
            environment += f"export PRAXIC_MACHINES={shlex.quote(directory)}\n"
        # Slurm can start its copy of this script before the pool is visible.
        # Keep the scheduler's output stream then, so the worker can wait for the pool.
        redirect = f"if [ -d {shlex.quote(str(log.parent))} ]; then exec >>{shlex.quote(str(log))} 2>&1; fi"
        still_ours()
        script.write_text(f"#!/bin/sh\n{redirect}\n{environment}exec {command}\n")
        script.chmod(0o700)
        # Only one request can be in flight. Without it in the database, no job of this slot exists.
        request = {"name": job["name"], "slot": slot, "cores": capacity["cores"], "memory": capacity["memory"] or None}
        if (batch / "cancel").exists():
            request.update(refused=True, reason="cancelled before submission")
            state.update(pool, request=request)
            tell(request)
            raise Error(f"Batch {pool} was cancelled during submission")
        state.update(pool, request=request)
        still_ours()
        try:
            payload = job.get("sbatch") or job["command"]
            job_id = machines.ticket(adapter.submit(payload))
            told = getattr(adapter, "receipt_cluster", None)
            elsewhere = False
            if not where and not told and not known and adapter.slurm_steps:
                where = slurm.cluster()
            if told and told != where:
                elsewhere = bool(known) or told != slurm.cluster()
                where = f"{where or 'an unknown one'} and {told}" if known else told

            if job_id in known or job_id in other_tickets(state.active(), ref, pool):
                raise Error(f"Duplicate job ID {job_id} on {ref['name']}")
        except Exception as exc:
            request["reason"] = str(exc) or type(exc).__name__
            if isinstance(exc, machines.UnconfirmedReply) and exc.stdout:
                request.update(stdout=exc.stdout, program=exc.program)
            try:
                request["hint"] = str(adapter.hint(dict(request)))
            except Exception:
                request["hint"] = "Check the submission with the machine before retrying"
            if isinstance(exc, machines.Rejected):
                # A worker contradicts even a recognized controller refusal.
                still_ours()
                reached = not engine.prevent_start(batch, slot) or any(
                    engine._claim_owner(path).get("slot") == slot for path in (batch / "workers").iterdir())
                if reached or (not known and any(any((batch / d).iterdir())
                                                 for d in ("workers", "results", "claims", "logs"))):
                    request["reason"] += ". A worker reached the batch"
                else:
                    request["refused"] = True
            state.update(pool, request=request)
            tell(request)
            if request.get("refused"):
                raise machines.Rejected(f"{exc}. {request['hint']}", later=exc.later) from None
            raise Error(f"{request['reason']}. Submission uncertain. Run praxic collect {pool}. "
                        f"Resolve the batch before retrying. {request['hint']}") from None
        known.append(job_id)
        last = elsewhere or slot + 1 == len(slots)

        def check(job_id=job_id):
            if job_id in other_tickets(state.active(), ref, pool):
                raise Error(f"Duplicate job ID {job_id} on {ref['name']}")

        try:
            if last:
                tell()
        finally:
            # A collector can archive the pool as soon as we release it. Keep it
            # while we still have to stop jobs for a cancellation made during submit.
            release = last and not (batch / "cancel").exists()
            state.update(pool, jobs=known, request=None, cluster=where, check=check,
                         **({"submitter": None} if release else {}))
        if elsewhere:
            raise Error(f"Slurm gave job {job_id} of pool {pool} to the cluster {told}, and this machine uses "
                        f"{slurm.cluster() or 'an unknown one'}. Nothing more was submitted. Manage the pool on {told}, or "
                        f"stop the job with scancel --clusters={told} {job_id}")
        if (batch / "cancel").exists():
            if not last:
                tell()
            selected = machines.requests(batch, known)
            queue = machines.poll(ref, selected)
            records = state.active()
            if pool not in records:
                raise Error(f"Pool {pool} was already collected. Check jobs {', '.join(known)} on {ref['name']}")
            saved = state.remember_disputes(batch, records[pool], selected, queue)
            others = other_tickets(records, ref, pool)
            safe = {ticket: name for name, ticket in selected.items()
                    if ticket not in others and ticket not in saved.get("disputes", {}) and not queue.conflicts(name, ticket)
                    and (queue.cancel_by_receipt or ticket in queue.live)}
            try:
                if safe:
                    state.records.check_fence()
                    state.check_disputes(pool, saved.get("disputes", {}))
                    machines.cancel(ref, safe)
            finally:
                # A failed receipt update must not prevent stopping the jobs we have identified.
                if saved != records[pool].outcomes and batch.is_dir():
                    announce(batch, known, outcomes=saved, cluster=where, before=state.records.check_fence)
            raise Error(f"Batch {pool} was cancelled during submission")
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
