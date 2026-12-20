"""Controller-free native workflows.

Prepare on the machine that owns the evidence store. Start independent
workers on the shared directory, collect without executing, then explicitly
publish the checked history into the local project.
"""

from __future__ import annotations

import os
import time
from dataclasses import asdict
from pathlib import Path

from .. import flow_cache
from ..engines.scheduling import WorkerClass
from ..graph import View
from ..policy import Policy
from ..records import require
from ..store import SCHEMA, Error, canonical, digest, parse
from . import planning, runtime, slurm, spec
from .journal import Journal, Spool, commit, read
from .spec import Resources, Task
from .state import State

__all__ = ["Pool", "Resources", "Task", "WorkerClass", "prepare"]


def _cache(view, plan, policy):
    if not any(r["mode"] != "fresh" for r in policy.reuse.values()):
        return {}
    result = {}
    study = plan["study"]

    def reusable(stage):
        rule = policy.reuse.get(stage, policy.reuse.get("*", {}))
        return rule.get("mode", "fresh") != "fresh"

    commands = {
        tuple(task["step"]["argv"]) for task in plan["tasks"] if reusable(task["step"]["name"])
    }
    for key, binding in flow_cache.content_heads(view, study).items():
        producer = view.get(binding["request"])
        if "pool" not in producer:
            continue
        if tuple(producer["argv"]) not in commands:
            # A decision can discover different argv. Include previous
            # branches of this program and explicitly named reuse stages,
            # without copying an entire study because it shares a runtime.
            stage = producer["step"]
            if not plan["expand"] or not reusable(stage):
                continue
            if stage not in policy.reuse and view.get(producer["pool"])["expand"] != plan["expand"]:
                continue
        program = plan["programs"].get(producer["executable"])
        if not program or any(producer[k] != value for k, value in program.items()):
            continue
        if any(plan["files"].get(c["path"]) != c["blob"] for c in producer["code"]):
            continue
        execution = flow_cache.verify_content(view, study, binding, key)
        result[key] = {"source": {"binding": binding["id"]}, "outputs": execution["outputs"]}
    return result


def _materials(plan):
    yield from plan["files"].values()
    yield from plan["artifacts"].values()
    if plan["expand"]:
        yield plan["expand"]
    for entry in plan["cache"].values():
        yield from entry["outputs"].values()


def _submission_fields(plan, directory):
    return {
        "run_id": plan["run_id"],
        "engine": "native",
        "directory": str(directory),
        "plan": digest(canonical(plan)),
        "files": plan["files"],
        "expand": plan["expand"],
        "artifacts": plan["artifacts"],
        "programs": plan["programs"],
    }


def _parents(plan):
    return sorted(set(plan["artifacts"]) | set(plan["about"]))


def _stage(store, spool, plan, view, policy, saved):
    """Make interrupted preparation resumable without ever resetting an active queue."""
    root = spool.directory
    ready = root / "plan.json"
    pending = root / ".preparing"
    if saved or pending.exists():
        key = saved["plan"] if saved else parse(read(pending))
        plan["cache"] = parse(store.blob(key))["cache"]
        require(
            (not saved or saved["directory"] == str(root)) and digest(canonical(plan)) == key,
            "Changed pool submission. Choose a new run ID.",
            "step_conflict",
        )
        if saved and ready.exists():
            pool = Pool(root)
            require(
                saved["id"] == pool.submission and plan == pool.manifest,
                "Pool submission changed",
                "corrupt",
            )
            return pool
        # A missing queue after work may have started is never an invitation
        # to run it again. Only this specific, unfinished export can resume.
        require(
            pending.exists()
            and read(pending) == canonical(key)
            and not ready.exists()
            and not any(
                (root / k).exists() and any((root / k).iterdir())
                for k in ("events", "results", "logs", "slurm")
            ),
            "An existing submission needs its original journal",
            "missing_pool",
        )
        for content, entry in plan["cache"].items():
            binding = view.get(entry["source"]["binding"])
            execution = flow_cache.verify_content(view, plan["study"], binding, content)
            require(execution["outputs"] == entry["outputs"], "Changed cached output", "corrupt")
    else:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(
            all(p.name.startswith(".staging-") for p in root.iterdir()),
            "Use an empty pool directory",
        )
        plan["cache"] = _cache(view, plan, policy)
        key = store.put_blob(canonical(plan))
        require(commit(pending, canonical(key)), "Another export has started")
    spool.create()
    for sha in set(_materials(plan)):
        spool.put_blob(store.blob(sha))
    sub = store.add(
        "submission", plan["study"], _submission_fields(plan, root), parents=_parents(plan)
    )
    data = canonical({"submission": sub["id"], "plan": plan})
    require(commit(ready, data), "Pool already prepared")
    pending.unlink()
    return Pool(root)


def prepare(
    store,
    study,
    run_id,
    tasks,
    *,
    cwd,
    directory,
    classes,
    allocation_limit,
    policy=None,
    expand=None,
    failure_mode="fail_fast",
    max_tasks=10000,
    max_attempts=2,
    max_allocations=None,
    lease_seconds=60,
    idle_seconds=60,
    partitions=None,
    slurm_memory="per_node",
    sources=(),
    runtimes=(),
    starvation_seconds=60,
):
    """Freeze a submission, its verified reuse candidates and its dynamic decision code.

    Reopen the returned directory with Pool(path) to continue the same submission.
    No project path or database handle is passed to the workers.
    """
    policy = policy or Policy()
    plan = spec.config(
        study,
        run_id,
        classes,
        allocation_limit,
        max_allocations=max_allocations,
        failure_mode=failure_mode,
        max_tasks=max_tasks,
        max_attempts=max_attempts,
        policy=policy,
        partitions=partitions,
        slurm_memory=slurm_memory,
        lease_seconds=lease_seconds,
        idle_seconds=idle_seconds,
        starvation_seconds=starvation_seconds,
    )
    tasks = list(tasks)
    require(0 < len(tasks) <= max_tasks, "Empty or oversized pool graph")
    previous = {}
    workers = [WorkerClass(**v) for v in plan["classes"].values()]
    for task in tasks:
        spec.check_task(task, previous, policy, workers, expandable=expand is not None)
        previous[task.id] = task.step.get("outputs", [])
    plan["tasks"] = [asdict(t) for t in tasks]
    spool = Spool(directory)
    require(
        not spool.directory.is_relative_to(store.path.resolve()),
        "Keep the pool directory outside .praxic",
    )
    with store.lock("pool:" + study):
        view = View(store)
        view.require_complete()
        existing = [
            s
            for s in view.by_kind["submission"]
            if s["study"] == study and s["run_id"] == run_id and s["engine"] == "native"
        ]
        require(len(existing) <= 1, "Ambiguous pool submission", "corrupt")
        plan.update(
            spec.freeze(
                view,
                Path(cwd).resolve(strict=True),
                tasks,
                expand=expand,
                sources=sources,
                runtimes=runtimes,
            )
        )
        return _stage(store, spool, plan, view, policy, existing[0] if existing else None)


class Pool(Spool):
    """A shared transport directory. Opening, planning, status and collection are read-only."""

    def __init__(self, directory):
        super().__init__(directory)
        try:
            data = read(self.directory / "plan.json")
            saved = parse(data)
            plan = saved["plan"]
            submission = {
                **_submission_fields(plan, self.directory),
                "schema": SCHEMA,
                "kind": "submission",
                "study": plan["study"],
                "parents": _parents(plan),
            }
            require(
                saved["submission"] == digest(canonical(submission)) and canonical(saved) == data,
                "Changed pool plan or directory",
                "corrupt",
            )
        except (KeyError, AttributeError, TypeError) as exc:
            raise Error("corrupt", f"Malformed pool plan: {exc}") from exc
        self.submission = saved["submission"]
        self.manifest = plan

    def journal(self):
        return Journal(self, State(self.manifest))

    def _read(self):
        return self.journal().refresh(check=True)

    def plan(self, pending=None):
        """Propose starts, classes and retirements. Pending jobs count against both limits."""
        state = self._read()
        queued, budget = slurm.pending(self, state.workers)
        if pending is None:
            pending = queued
        require(all(c in self.manifest["classes"] for c in pending), "Unknown pending class")
        plan = planning.plan(state, pending)
        plan["remaining_allocations"] = min(plan["remaining_allocations"], budget)
        plan["launch"] = plan["launch"][:budget]
        return plan

    def worker(self, worker_class, *, cpus=None, devices=None, seconds=None):
        """Occupy one allocation in this process until the pool completes or drains."""
        affinity = os.sched_getaffinity(0)
        visible = os.environ.get("CUDA_VISIBLE_DEVICES")
        try:
            return runtime.work(self, worker_class, cpus=cpus, devices=devices, seconds=seconds)
        finally:
            # Allocation probes apply the worker's placement in this process.
            # Restore the caller's mask even when admission rejects the job.
            if visible is None:
                os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            else:
                os.environ["CUDA_VISIBLE_DEVICES"] = visible
            os.sched_setaffinity(0, affinity)

    def start_worker(self, worker_class, *, cpus=None, devices=None, seconds=None):
        """Start a local worker process. The caller owns the returned Popen handle."""
        data = {
            "directory": str(self.directory),
            "worker_class": worker_class,
            "cpus": cpus,
            "devices": devices,
            "seconds": seconds,
        }
        return runtime._spawn(data, None)

    def run_local(self, workers=None, *, cpus=None, devices=None, memory=None):
        """Respond to changing local demand within the host and lifetime budgets."""
        from . import local

        # A local supplier and an sbatch submitter must not both spend
        # the same free slots between planning and a worker joining.
        with slurm._locked(self):
            return local.run(self, workers, cpus, devices, memory)

    def recover(self, *, finished_jobs=()):
        """Reconcile dead workers. Never launch, retry or invoke the cluster scheduler."""
        runtime.recover(self, self.journal(), finished_jobs=finished_jobs)

    def retry(self, name, *, reason):
        """Authorize one new attempt after investigating an uncertain, non-repeatable task."""
        journal = self.journal()
        state = journal.refresh(check=True)
        require(
            not state.live
            and name in state.nodes
            and state.nodes[name]["status"] == "unknown_outcome"
            and isinstance(reason, str)
            and reason.strip(),
            "Expected an investigated unknown outcome",
        )
        require(
            journal.append({"op": "retry", "task": name, "reason": reason, "at": time.time_ns()}),
            "Pool changed during retry decision",
        )

    def status(self):
        state = self._read()
        return {**state.report(), "slurm": slurm.accounting(self, workers=state.workers)}

    def collect(self, expected=None):
        """Check reported bytes and, optionally, an independently derived task inventory."""
        from .evidence import verify_blobs

        state = self._read()
        if expected is not None:
            expected = list(expected)
            require(
                len(expected) == len(set(expected)) and set(expected) == set(state.tasks),
                "Task inventory mismatch",
                "incomplete_graph",
            )
        verify_blobs(self, state)
        report = state.report()
        return {
            **report,
            "slurm": slurm.accounting(self, workers=state.workers),
            "tasks": {
                k: {
                    **v,
                    "status": report["statuses"][k],
                    "outputs": v["outputs"] if v["status"] == "succeeded" else {},
                }
                for k, v in state.nodes.items()
            },
        }

    def publish(self, store):
        """Import a checked snapshot on the project host. This never launches computations."""
        from .evidence import publish

        return publish(store, self)
