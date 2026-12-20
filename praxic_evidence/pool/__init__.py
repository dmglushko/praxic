"""Controller-free native workflows.

Prepare on the machine that owns the evidence store. Start independent
workers on the shared directory, collect without executing, then explicitly
publish the checked history into the local project.
"""

from __future__ import annotations

import os
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .. import flow_cache
from ..engines.scheduling import WorkerClass
from ..graph import View
from ..policy import Policy
from ..records import require
from ..store import SCHEMA, Error, canonical, digest, parse
from . import planning, retry, runtime, slurm, spec
from .journal import Journal, Spool, commit, read
from .spec import Resources, Task
from .state import State

__all__ = ["Pool", "Resources", "Task", "WorkerClass", "prepare"]


def _candidate(view, study, binding, slot, *, refresh_only=False, index_retry=True):
    if refresh_only:
        # A writer needs the prior head's ID for conditional publication.
        # It never consumes the old output, which may no longer be available.
        require(
            binding["study"] == study
            and "pool" not in binding
            and flow_cache.pool_slot(binding, binding["key"]) == slot,
            "Invalid previous cache binding",
            "corrupt",
        )
        return {"source": {"binding": binding["id"]}, "refresh_only": True, "outputs": {}}
    execution = flow_cache.verify_pool(view, study, binding, slot)
    entry = {"source": {"binding": binding["id"]}, "outputs": execution["outputs"]}
    if binding["cache_name"] is not None:
        # A named slot can serve a different computation. Workers need
        # the pinned identity to disclose drift before accepting a hit.
        producer = view.get(binding["request"])
        entry["identity"] = flow_cache.identity(producer)
        entry["observed"] = producer.get("observed", {})
    elif index_retry:
        key = retry.candidate_key(view.get(binding["request"]), slot)
        if key != slot:
            entry["retry_key"] = key
    return entry


def _cache(view, plan, policy):
    if not any(r["mode"] != "fresh" for r in policy.reuse.values()):
        return {}
    result = {}
    study = plan["study"]

    def content_mode(stage):
        rule = policy.reuse.get(stage, policy.reuse.get("*", {}))
        if "cache_name" not in rule and rule.get("mode") in ("content", "read_only", "refresh"):
            return rule["mode"]
        return None

    commands = {}
    for task in plan["tasks"]:
        step = task["step"]
        if mode := content_mode(step["name"]):
            commands.setdefault(tuple(step["argv"]), set()).add(mode)
    rules = policy.reuse.values()
    reads = {r.get("cache_name") for r in rules if r["mode"] in ("content", "named", "read_only")}
    writes = {r.get("cache_name") for r in rules if r["mode"] == "refresh"}
    selected = None if plan["cache_slots"] is None else set(plan["cache_slots"])
    if selected == set() and not writes:
        return {}
    for key, binding in flow_cache.pool_heads(view, study, names=reads | writes).items():
        include = selected is None or key in selected
        if not include and binding["cache_name"] not in writes:
            continue
        if binding["cache_name"] is not None:
            result[key] = _candidate(
                view,
                study,
                binding,
                key,
                refresh_only=not include or binding["cache_name"] not in reads,
            )
            continue
        if None not in reads and None not in writes:
            continue
        producer = view.get(binding["request"])
        if "pool" not in producer:
            continue
        modes = commands.get(tuple(producer["argv"]), set())
        # A decision can discover different argv. Include previous
        # branches of this program and explicitly named reuse stages,
        # without copying an entire study because it shares a runtime.
        stage = producer["step"]
        if (
            plan["expand"]
            and (mode := content_mode(stage))
            and (stage in policy.reuse or view.get(producer["pool"])["expand"] == plan["expand"])
        ):
            modes = modes | {mode}
        if not modes or (not include and "refresh" not in modes):
            continue
        program = plan["programs"].get(producer["executable"])
        if not program or any(producer[k] != value for k, value in program.items()):
            continue
        if any(plan["files"].get(c["path"]) != c["blob"] for c in producer["code"]):
            continue
        result[key] = _candidate(
            view, study, binding, key, refresh_only=not include or modes == {"refresh"}
        )
    return result


def _materials(plan, *, include_cache=True):
    yield from plan["files"].values()
    yield from plan["artifacts"].values()
    if plan["expand"]:
        yield plan["expand"]
    if include_cache:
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
    parents = set(plan["artifacts"]) | set(plan["about"])
    if "experiment" in plan:
        parents.add(plan["experiment"])
    return sorted(parents)


def _stage(store, spool, plan, view, policy, saved):
    """Make interrupted preparation resumable without ever resetting an active queue."""
    root = spool.directory
    ready = root / "plan.json"
    pending = root / ".preparing"
    if saved or pending.exists():
        key = saved["plan"] if saved else parse(read(pending))
        previous = parse(store.blob(key))
        plan["cache"] = previous["cache"]
        # Reopening an existing v2 export retains its original plan ID.
        if previous["version"] == 2:
            plan["version"] = 2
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
        for slot, entry in plan["cache"].items():
            binding = view.get(entry["source"]["binding"])
            require(
                _candidate(
                    view,
                    plan["study"],
                    binding,
                    slot,
                    refresh_only=entry.get("refresh_only"),
                    index_retry="retry_key" in entry,
                )
                == entry,
                "Changed cached output or identity",
                "corrupt",
            )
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
        store.transfer_blob(sha, spool)
    sub = store.add(
        "submission", plan["study"], _submission_fields(plan, root), parents=_parents(plan)
    )
    data = canonical({"submission": sub["id"], "plan": plan})
    require(commit(ready, data), "Pool already prepared")
    pending.unlink()
    return Pool(root)


def _freeze(
    view,
    study,
    run_id,
    tasks,
    *,
    cwd,
    classes,
    allocation_limit,
    policy=None,
    expand=None,
    failure_mode="fail_fast",
    max_tasks=10000,
    max_attempts=2,
    max_allocations=None,
    max_compute_seconds=None,
    max_storage_bytes=None,
    sharing=None,
    cache_slots=None,
    lease_seconds=60,
    idle_seconds=60,
    partitions=None,
    slurm_memory="per_node",
    slurm_mpi=None,
    sources=(),
    runtimes=(),
    starvation_seconds=60,
):
    """Capture a recipe independent of any worker directory or reuse snapshot."""
    policy = policy or Policy()
    plan = spec.config(
        study,
        run_id,
        classes,
        allocation_limit,
        max_allocations=max_allocations,
        max_compute_seconds=max_compute_seconds,
        max_storage_bytes=max_storage_bytes,
        sharing=sharing,
        cache_slots=cache_slots,
        failure_mode=failure_mode,
        max_tasks=max_tasks,
        max_attempts=max_attempts,
        policy=policy,
        partitions=partitions,
        slurm_memory=slurm_memory,
        slurm_mpi=slurm_mpi,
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
    return plan


def _submit(store, plan, directory):
    """Give a frozen pool its unique study name, queue and reuse snapshot."""
    spool = Spool(directory)
    require(
        not spool.directory.is_relative_to(store.path.resolve()),
        "Keep the pool directory outside .praxic",
    )
    if plan.get("sharing"):
        shared = Path(plan["sharing"]).resolve()
        require(
            not shared.is_relative_to(store.path.resolve())
            and not shared.is_relative_to(spool.directory)
            and (not shared.exists() or shared.is_dir()),
            "Use a separate sharing directory outside the pool and .praxic",
        )
    study, run_id = plan["study"], plan["run_id"]
    key = digest(canonical([study, run_id]))
    # Fixed local graphs and pool submissions share the study's run names.
    with store.lock(f"submit:{key}"):
        view = View(store)
        view.require_complete()
        existing = [
            s for s in view.by_kind["submission"] if s["study"] == study and s["run_id"] == run_id
        ]
        require(
            not existing or (len(existing) == 1 and existing[0]["engine"] == "native"),
            "Run ID already used for a different graph. Choose a new run ID.",
            "run_conflict",
        )
        saved = existing[0] if existing else None
        if saved and "experiment" in plan:
            require(
                plan["experiment"] in saved["parents"]
                and saved["directory"] == str(spool.directory),
                "Run ID already used for a different experiment or location. Choose a new run ID.",
                "run_conflict",
            )
        return _stage(store, spool, plan, view, Policy(**plan["policy"]), saved)


def prepare(store, study, run_id, tasks, *, cwd, directory, classes, allocation_limit, **options):
    """Freeze a submission, its verified reuse candidates and its dynamic decision code.

    Reopen the returned directory with Pool(path) to continue the same submission.
    No project path or database handle is passed to the workers.
    """
    view = View(store)
    view.require_complete()
    plan = _freeze(
        view,
        study,
        run_id,
        tasks,
        cwd=cwd,
        classes=classes,
        allocation_limit=allocation_limit,
        **options,
    )
    return _submit(store, plan, directory)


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
        return Journal(self, State(self.manifest, hints=planning.Hints()))

    def _read(self):
        return self.journal().refresh(check=True)

    def plan(self, pending=None, *, _journal=None):
        """Propose starts, classes and retirements. Pending jobs count against both limits."""
        state = _journal.refresh() if _journal is not None else self._read()
        queued, budget = slurm.pending(self, state.workers, state.budget.max_allocations)
        if pending is not None:
            pending = tuple(pending)
            require(all(c in self.manifest["classes"] for c in pending), "Unknown pending class")
            # The submitter can supply the same jobs the ledger already holds.
            extra = Counter(pending) - Counter(queued)
            budget -= extra.total()
            queued.extend(extra.elements())
        return planning.plan(state, queued, budget=budget)

    def worker(self, worker_class, *, cpus=None, devices=None, seconds=None, numa=None):
        """Occupy one allocation in this process until the pool completes or drains.

        ``numa`` is the host layout ``[[node, [cpu, ...]], ...]`` a launcher used
        to choose ``cpus``. By default the worker reads it from Linux sysfs.
        """
        affinity = os.sched_getaffinity(0)
        visible = os.environ.get("CUDA_VISIBLE_DEVICES")
        try:
            return runtime.work(
                self, worker_class, cpus=cpus, devices=devices, seconds=seconds, numa=numa
            )
        finally:
            # Allocation probes apply the worker's placement in this process.
            # Restore the caller's mask even when admission rejects the job.
            if visible is None:
                os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            else:
                os.environ["CUDA_VISIBLE_DEVICES"] = visible
            os.sched_setaffinity(0, affinity)

    def start_worker(
        self,
        worker_class,
        *,
        cpus=None,
        devices=None,
        seconds=None,
        numa=None,
        _local_classes=None,
        _worker_id=None,
    ):
        """Start a local worker process. The caller owns the returned Popen handle."""
        data = {
            "directory": str(self.directory),
            "worker_class": worker_class,
            "cpus": cpus,
            "devices": devices,
            "seconds": seconds,
            "numa": numa,
            "local_classes": _local_classes,
            "worker_id": _worker_id,
        }
        require(worker_class in self.manifest["classes"], f"Unknown worker class {worker_class}")
        return runtime._spawn(data, None, python=self.manifest["classes"][worker_class]["python"])

    def run_local(self, workers=None, *, cpus=None, devices=None, memory=None, timeout=None):
        """Respond to changing local demand within the host and lifetime budgets."""
        from . import local

        # A local supplier and an sbatch submitter must not both spend
        # the same free slots between planning and a worker joining.
        with slurm.supplier(self, local=True):
            return local.run(self, workers, cpus, devices, memory, timeout=timeout)

    def recover(self, *, finished_jobs=(), _journal=None):
        """Reconcile dead workers and clean up their steps without submitting new work."""
        runtime.recover(self, _journal or self.journal(), finished_jobs=finished_jobs)

    def extend(self, max_allocations, *, reason):
        """Raise the lifetime job budget without changing the concurrent limit."""
        journal = self.journal()
        state = journal.refresh(check=True)
        while True:
            require(
                type(max_allocations) is int
                and max_allocations > state.budget.max_allocations
                and isinstance(reason, str)
                and reason.strip()
                and not state.cancellation,
                "Supply a larger allocation budget and a reason for an uncancelled pool",
            )
            if journal.append(
                {
                    "op": "extend",
                    "at": time.time_ns(),
                    "max_allocations": max_allocations,
                    "reason": reason,
                }
            ):
                return self.status()

    def cancel(self, *, reason, force=False):
        """Stop admission immediately, then drain workers and withdraw Slurm jobs."""
        require(
            isinstance(reason, str) and reason.strip() and type(force) is bool,
            "Supply a cancellation reason and a boolean force flag",
        )
        slurm.claim_controller(self)
        journal = self.journal()
        state = journal.refresh(check=True)
        while not state.complete or state.live:
            if state.cancellation and (not force or state.cancellation["force"]):
                break
            if journal.append(
                {"op": "cancel", "at": time.time_ns(), "reason": reason, "force": force}
            ):
                break
        requests = slurm.cancel(self, force=force)
        self.recover()
        return {
            **self.status(),
            "requested": requests["requested"],
            "unresolved": requests["unresolved"],
        }

    def retry(self, name, *, reason):
        """Authorize one new attempt after investigating an uncertain, non-repeatable task."""
        journal = self.journal()
        state = journal.refresh(check=True)
        token = retry.check_retry(state, name, reason)
        require(
            journal.append(
                {
                    "op": "retry",
                    "task": name,
                    "reason": reason,
                    "at": time.time_ns(),
                    "prior": token,
                }
            ),
            "Pool changed during retry decision",
        )

    def status(self, *, _journal=None):
        state = _journal.refresh() if _journal is not None else self._read()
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

    def publish(self, store, *, partial=False):
        """Import a checked snapshot on the project host. This never launches computations."""
        from .evidence import publish

        return publish(store, self, partial=partial)
