"""Run a local file graph and preserve its original producers.

The submitted graph is immutable. Every scheduler attempt gets a separate
directory, while the same submission and node reuse a durable Workflow receipt.
Older submissions from the manager comparison remain readable offline.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import capture, flow_cache, flow_spec, workflow
from .engines import read_plan, receipts, valid_id
from .graph import View
from .instruments import slurm
from .policy import Policy
from .records import nonempty, require, typed
from .store import Error, Store, canonical, digest, parse

ENGINES = ("local",)
RECORDED_ENGINES = (*ENGINES, "poisson", "parsl", "snakemake", "aiida", "redun", "nextflow")
_SOURCE = Path(__file__).resolve().parents[1]
_BOOTSTRAP = (
    "import sys; sys.path.insert(0,sys.argv.pop(1)); "
    "from praxic_evidence.dispatch import execute_node; execute_node(*sys.argv[1:])"
)


@dataclass(frozen=True)
class Stage:
    """A Workflow step with optional worker-side measurements.

    Input references name an earlier graph node and one of its declared outputs.
    A stage name such as 'solve' selects its policy across different node IDs.
    """

    id: str
    step: dict
    probes: dict | None = None

    @property
    def dependencies(self):
        return sorted(
            {v["step"] for v in self.step.get("inputs", {}).values() if isinstance(v, dict)}
        )


def _node_study(study, node):
    # Different graph nodes can execute concurrently. Each keeps its own
    # workflow lock and cache scope across submissions in this study.
    return f"{study}/stage/{node}"


def _receipt(store, submission, directory, node):
    """Resolve an attempt-local pointer back to the checked immutable records."""
    token = (directory / f"{node}.id").read_text().strip()
    return _load_node(store, submission, node, token)


def _worker(store, execution, producer, *, legacy):
    """Check the successful process, including its link back to the original request."""
    attempt = typed(store, execution["attempt"], "attempt")
    require(
        attempt["request"] == producer["id"]
        and producer["id"] in attempt["parents"]
        and {attempt["id"], producer["id"]} <= set(execution["parents"])
        and execution["status"] == "succeeded"
        and type(execution.get("exit_code")) is int
        and execution["exit_code"] == 0
        and execution["signal"] is None
        and execution["error"] is None
        and type(execution["elapsed_ns"]) is int
        and execution["elapsed_ns"] > 0
        and type(execution["finished_ns"]) is int,
        "Inconsistent successful execution",
        "corrupt",
    )
    if legacy and "worker" not in execution:
        # Early stores indexed the claim by attempt only.
        view = store if isinstance(store, View) else View(store)
        claims = [w for w in view.by_kind["worker"] if w["attempt"] == attempt["id"]]
        require(len(claims) == 1, "Missing or ambiguous worker identity", "corrupt")
        worker = claims[0]
    else:
        require(execution.get("worker") in execution["parents"], "Unlinked worker", "corrupt")
        worker = typed(store, execution["worker"], "worker")
    require(
        worker["attempt"] == attempt["id"]
        and worker["parents"] == [attempt["id"]]
        and worker["request"] == producer["id"]
        and worker["study"] == attempt["study"] == execution["study"] == producer["study"]
        and type(worker["pid"]) is int
        and worker["pid"] > 0
        and nonempty(worker["boot_id"])
        and type(worker["start_ticks"]) is int
        and worker["start_ticks"] >= 0
        and attempt["worker"] == {k: worker[k] for k in ("package", "python")},
        "Worker identity does not match the producing attempt",
        "corrupt",
    )
    return worker["id"]


def _load_node(store, submission, node, token):
    record = typed(store, token, "scheduled_step")
    require(
        record["submission"] == submission["id"] and record["node"] == node,
        "Receipt belongs to another submission or node",
        "corrupt",
    )
    result = typed(store, record["result"], "step_result")
    request = typed(store, result["request"], "request")
    run = typed(store, request["workflow"], "workflow_run")
    require(
        run["run_id"] == submission["id"]
        and run["study"] == _node_study(submission["study"], node)
        and request["step"] == submission["stages"][node]["step"]["name"],
        "Mismatched workflow receipt",
        "corrupt",
    )
    execution = typed(store, result["execution"], "execution")
    producer = typed(store, execution["request"], "request")
    worker_id = _worker(store, execution, producer, legacy="dispatcher" not in submission)
    require(
        flow_cache.key(producer) == flow_cache.key(request)
        and producer["study"] == request["study"] == run["study"] == result["study"]
        and {
            request["id"],
            execution["id"],
            result["stdout"],
            result["stderr"],
            *result["outputs"].values(),
        }
        <= set(result["parents"])
        and type(record["duplicate"]) is bool,
        "Ineligible cached producer",
        "corrupt",
    )
    if result["hit"]:
        hit = typed(store, result["hit"], "cache_hit")
        require(
            hit["request"] == request["id"]
            and hit["execution"] == execution["id"]
            and hit["binding"] == result["binding"]
            and hit["id"] in result["parents"]
            and not hit["drift"],
            "Mismatched cache hit",
            "corrupt",
        )
    else:
        require(producer["id"] == request["id"], "Mismatched execution", "corrupt")
    require(
        set(result["outputs"]) == set(request["outputs"]) == set(execution["outputs"]),
        "Missing declared output",
    )
    for stream in capture.STREAMS:
        artifact = typed(store, result[stream], "artifact")
        require(
            artifact["stream"] == stream
            and artifact["execution"] == execution["id"]
            and artifact.get("hit") == result["hit"],
            "Stream producer mismatch",
            "corrupt",
        )
        capture.read_artifact(store, artifact)
    for name, key in result["outputs"].items():
        artifact = typed(store, key, "artifact")
        require(
            artifact["execution"] == execution["id"]
            and artifact["source"] == name
            and artifact.get("hit") == result["hit"],
            "Output producer mismatch",
            "corrupt",
        )
        capture.read_artifact(store, artifact)
    require(
        result["id"] in record["parents"] and submission["id"] in record["parents"],
        "Unlinked scheduled step",
        "corrupt",
    )
    fresh = not result["hit"] and not record["duplicate"]
    allocation = request["observed"]
    if "slurm" in record:
        require(
            "slurm" in allocation
            and (record["duplicate"] or record["slurm"] == allocation["slurm"]),
            "Slurm worker and submission disagree",
            "corrupt",
        )
        allocation = {**allocation, "slurm": record["slurm"]}
    return {
        "id": token,
        "result": result["id"],
        "request": request["id"],
        "execution": execution["id"],
        "producer": producer["id"],
        "worker": worker_id,
        "cached": bool(result["hit"]),
        "duplicate": record["duplicate"],
        "fresh": fresh,
        "elapsed_ns": execution["elapsed_ns"] if fresh else None,
        "outputs": result["outputs"],
        "key": flow_cache.key(request),
        "facts": producer["observed"],
        "allocation": allocation,
        "decision": record["decision"],
    }


def _placement(native, jobs, cpus):
    require(
        isinstance(cpus, list)
        and cpus
        and all(type(cpu) is int and cpu >= 0 for cpu in cpus)
        and sorted(set(cpus)) == cpus,
        "Invalid coordinator CPU affinity",
        "corrupt",
    )
    engine = native["engine"]
    serial = engine in ("poisson", "aiida") or (engine == "local" and native["version"] == "1")
    placement = {
        "coordinator_affinity": cpus,
        "requested_jobs": jobs,
        "effective_jobs": 1 if serial else jobs,
    }
    if engine == "local" and native["version"] == "2":
        placement["peak_jobs"] = receipts.peak(native["nodes"].values())
    return placement


def _check_times(store, native, nodes, run):
    """Tie fresh computations to this scheduler attempt on the same host clock."""
    if native["engine"] != "local":
        return
    if native["version"] == "1":
        require("started_monotonic_ns" not in run, "Unexpected serial scheduler timing", "corrupt")
        return
    start, elapsed = run.get("started_monotonic_ns"), run.get("elapsed_ns")
    require(
        type(start) is int and start > 0 and type(elapsed) is int and elapsed > 0,
        "Invalid local scheduler interval",
        "corrupt",
    )
    for name, row in nodes.items():
        wrapper = native["nodes"][name]
        begin = wrapper["started_monotonic_ns"]
        end = begin + wrapper["elapsed_ns"]
        require(
            start <= begin < end <= start + elapsed,
            f"Task {name} ran outside the scheduler interval",
            "corrupt",
        )
        # A recovered or cached producer can predate this attempt, even by a reboot.
        if row["fresh"]:
            launched = store.get(row["execution"]).get("started_monotonic_ns")
            require(
                type(launched) is int and begin <= launched and launched + row["elapsed_ns"] <= end,
                f"Fresh execution outside the task interval at {name}",
                "corrupt",
            )


def inspect_run(store: Store, run_id: str) -> dict:
    """Reconstruct a completed graph from the immutable store, without the managers.

    Verify the producer of every output, input wiring, declared code/configuration,
    policy identity, and scheduler coverage. This reads no live source or library.
    """
    run = typed(store, run_id, "manager_run")
    sub = typed(store, run["submission"], "submission")
    native = receipts.inventory(store.blob(run["native"]), sub)
    if "dispatcher" in sub:
        receipts.verify(store, run, sub, native)
        placement = run.get("placement")
        require(
            isinstance(placement, dict)
            and canonical(placement)
            == canonical(_placement(native, sub["jobs"], placement.get("coordinator_affinity"))),
            "Inconsistent manager placement",
            "corrupt",
        )
    else:
        require(
            not {"plan", "receipts", "placement"}.intersection(run),
            "Missing dispatcher identity",
            "corrupt",
        )
        if not isinstance(store, View):
            store = View(store)
    require(
        run["study"] == sub["study"]
        and set(run["nodes"]) == set(sub["stages"])
        and set(run["parents"]) == {sub["id"], *run["nodes"].values()},
        "Invalid graph inventory",
        "corrupt",
    )
    nodes = {k: _load_node(store, sub, k, v) for k, v in run["nodes"].items()}
    policy = Policy(**sub["policy"])
    receipts.check_workers(native, nodes, policy.record)
    _check_times(store, native, nodes, run)
    require(
        policy.placement.get("nodes", {}).keys() <= nodes.keys(),
        "Placement names an unknown node",
        "corrupt",
    )
    for name, row in nodes.items():
        cpus = policy.cpus(name)
        if cpus and "affinity" in policy.record:
            require(
                row["allocation"].get("affinity") == sorted(cpus),
                f"Worker placement differs from request at {name}",
                "corrupt",
            )
        scheduled = store.get(row["id"])
        stage = Stage(**sub["stages"][name])
        req = store.get(row["request"])
        if "slurm" in policy.record:
            for facts in (req["observed"], row["allocation"]):
                if "slurm" in facts or "slurm" in policy.placement:
                    slurm.check(facts.get("slurm"), policy.placement.get("slurm", {}))
            require(
                ("slurm" in req["observed"]) == ("slurm" in scheduled),
                "Missing scheduler observation",
                "corrupt",
            )
        devices = policy.cuda_devices(req["observed"])
        require(
            req.get("cuda_devices") == devices
            and req["environment"] == capture.worker_environment(devices),
            f"Program environment differs from the policy at {name}",
            "corrupt",
        )
        step = flow_spec.resolve(stage.step, {k: v["outputs"] for k, v in nodes.items()})
        actual = {f["path"]: f["artifact"] for f in req["inputs"] if "artifact" in f}
        files = {f["path"] for f in req["inputs"] if "artifact" not in f}
        require(
            actual == step["inputs"]
            and files == set(step.get("files", []))
            and req["argv"] == step["argv"]
            and req["outputs"] == sorted(step.get("outputs", []))
            and {f["path"] for f in req["code"]} == set(step.get("code", [])),
            f"Request differs from submitted graph at {name}",
            "corrupt",
        )
        require(
            set(scheduled["parents"])
            == {sub["id"], row["result"], *(nodes[k]["id"] for k in stage.dependencies)},
            f"Unlinked dependencies at {name}",
            "corrupt",
        )
        for f in (*req["inputs"], *req["code"]):
            store.blob(f["blob"])
            if "artifact" in f:
                artifact = typed(store, f["artifact"], "artifact")
                require(artifact["blob"] == f["blob"], "Input bytes changed", "corrupt")
        decision = policy.decision(step["name"], req["observed"])
        identity = _conditions(step, decision, {k: nodes[k] for k in stage.dependencies})
        require(
            canonical(decision) == canonical(row["decision"])
            and canonical(decision) == canonical(policy.decision(step["name"], row["allocation"]))
            and req["cache"] == decision["cache"]
            and req["conditions"] == identity
            and (not row["cached"] or decision["cache"] in ("read_only", "use")),
            f"Invalid reuse decision at {name}",
            "corrupt",
        )
    if sub["parents"]:
        from .experiments import verify_submission

        verify_submission(store, sub, nodes)
    return {
        "id": run["id"],
        "submission": sub["id"],
        "engine": sub["engine"],
        "version": native["version"],
        "placement": run.get("placement"),
        "native_receipts": run.get("receipts"),
        "elapsed_ns": run["elapsed_ns"],
        "nodes": nodes,
    }


def _conditions(step, decision, parents):
    identity = {"declared": step.get("conditions", {}), "match": decision["match"]}
    if decision["upstream"] == "identity":
        identity["upstream"] = {k: r["key"] for k, r in parents.items()}
    return identity


def require_local(engine):
    """Keep archived plans inspectable without silently changing their scheduler."""
    require(engine in RECORDED_ENGINES, f"Unknown workflow manager {engine}")
    require(
        engine in ENGINES,
        f"Historical {engine} plans are read-only. Configure a local copy and use a new run ID.",
        "archived_engine",
    )


def execute_node(root, submission_id, directory, node):
    """The manager launches one dedicated worker per node."""
    store = Store(root)
    directory = Path(directory)
    sub = typed(store, submission_id, "submission")
    require_local(sub["engine"])
    stage = Stage(**sub["stages"][node])
    parents = {k: _receipt(store, sub, directory, k) for k in stage.dependencies}
    step = flow_spec.resolve(stage.step, {k: r["outputs"] for k, r in parents.items()})
    name = step.pop("name")
    policy = Policy(**sub["policy"])
    observed = policy.observe(stage.probes, node=node)
    decision = policy.decision(name, observed)
    step.update(
        conditions=_conditions(step, decision, parents), observed=observed, cache=decision["cache"]
    )
    run = workflow.Workflow(
        store,
        _node_study(sub["study"], node),
        submission_id,
        cwd=sub["cwd"],
        max_steps=1,
        wall_seconds=sub["stage_seconds"],
        cuda_devices=policy.cuda_devices(observed),
    )
    receipt = run.step(name, **step)
    if receipt["status"] == "pending":
        raise Error(
            "stage_pending",
            f"{node} still has a pending attempt for request {receipt['request']}. "
            "Wait for the worker to finish and retry the same run ID.",
        )
    if receipt["status"] != "succeeded":
        raise Error(
            "stage_failed",
            f"{node} {receipt['status']}: {receipt['error']} "
            f"(request {receipt['request']}, stderr {receipt['stderr']})",
        )
    require(not receipt["drift"], "A cache hit with drift is ineligible")
    row = store.add(
        "scheduled_step",
        sub["study"],
        {
            "submission": submission_id,
            "node": node,
            "result": receipt["result"],
            "decision": decision,
            "duplicate": receipt["duplicate"],
            **({"slurm": observed["slurm"]} if "slurm" in observed else {}),
        },
        parents=[submission_id, receipt["result"], *(r["id"] for r in parents.values())],
    )
    # The scheduler makes an output visible to descendants only after exit 0.
    # An unexpected second launch in the same attempt must never replace it.
    with (directory / f"{node}.id").open("x") as stream:
        stream.write(row["id"] + "\n")


@dataclass(frozen=True)
class Submission:
    store: Store
    record: dict
    directory: Path

    @property
    def plan(self):
        return self.directory / "plan.json"

    def run(self, *, python=sys.executable, env=None, timeout=600):
        """Start the local scheduler in a separate process and inspect every result."""
        engine = self.record["engine"]
        require_local(engine)
        command = [
            str(python),
            "-B",
            "-m",
            "praxic_evidence.engines.local",
            "--supervised",
            str(os.getpid()),
            str(self.plan),
        ]
        environment = {**os.environ, **(env or {}), "PYTHONPATH": str(_SOURCE)}
        if "CUDA_VISIBLE_DEVICES" in os.environ:
            mask = environment["CUDA_VISIBLE_DEVICES"]
            require(
                mask in ("", "-1")
                or (
                    mask == os.environ["CUDA_VISIBLE_DEVICES"]
                    and environment.get("CUDA_DEVICE_ORDER") == os.environ.get("CUDA_DEVICE_ORDER")
                ),
                "Keep the inherited CUDA mask and use policy placement to narrow it",
                "cuda_placement",
            )
        cpus = sorted(os.sched_getaffinity(0))
        with (self.directory / "manager.log").open("xb") as log:
            try:
                require(
                    canonical(typed(self.store, self.record["id"], "submission"))
                    == canonical(self.record),
                    "Submission changed after preparation",
                    "corrupt",
                )
                submitted = self.plan.read_bytes()
                receipts.validate_plan(submitted, self.record, attempt=self.directory)
                start = time.monotonic_ns()
                # The scheduler and its stage coordinators share a private session.
                # Workers have independent sessions so a retry can recover their results.
                with subprocess.Popen(
                    command,
                    cwd=self.directory,
                    env=environment,
                    stdin=subprocess.PIPE,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                ) as scheduler:
                    try:
                        status = scheduler.wait(timeout=timeout)
                    except BaseException:
                        if scheduler.returncode is None:
                            capture._kill(scheduler)
                        raise
            except (OSError, ValueError, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                self._failure(str(exc) or type(exc).__name__)
                raise
        elapsed = time.monotonic_ns() - start
        if status:
            self._failure(f"exit {status}")
            raise Error(
                "manager_failed",
                f"{engine} exited {status}, see {self.directory / 'manager.log'}",
            )
        timing = {"started_monotonic_ns": start, "elapsed_ns": elapsed}
        try:
            raw = (self.directory / "engine" / "engine.json").read_bytes()
            plan, evidence = receipts.collect(self.directory, self.record, raw)
            require(plan == submitted, "Worker plan changed during execution", "corrupt")
            native = parse(raw)
            require(native["version"] == "2", "Expected a version 2 local report", "corrupt")
            stages = self.record["stages"]
            nodes = {k: _receipt(self.store, self.record, self.directory, k) for k in stages}
            _check_times(self.store, native, nodes, timing)
            placement = _placement(native, self.record["jobs"], cpus)
        except (OSError, ValueError) as exc:
            self._failure(str(exc))
            raise
        summary = self.store.add(
            "manager_run",
            self.record["study"],
            {
                "submission": self.record["id"],
                "native": self.store.put_blob(raw),
                "plan": self.store.put_blob(plan),
                "receipts": self.store.put_blob(evidence),
                "placement": placement,
                **timing,
                "nodes": {k: r["id"] for k, r in nodes.items()},
            },
            parents=[self.record["id"], *(r["id"] for r in nodes.values())],
        )
        return {**inspect_run(self.store, summary["id"]), "directory": str(self.directory)}

    def _failure(self, reason):
        self.store.add(
            "manager_failure",
            self.record["study"],
            {"submission": self.record["id"], "reason": reason, "attempt_dir": str(self.directory)},
            parents=[self.record["id"]],
        )


def validate(stages, engine, policy, jobs, stage_seconds):
    """Validate a graph, including historical records, without launching a worker."""
    require(engine in RECORDED_ENGINES, f"Unknown workflow manager {engine}")
    require(isinstance(stages, (tuple, list)) and stages, "Supply at least one stage")
    require(type(jobs) is int and jobs > 0, "Invalid job limit")
    flow_spec.limits(1, stage_seconds)
    require(isinstance(policy, Policy), "Supply a worker policy")
    Policy(**asdict(policy))
    previous = {}
    for stage in stages:
        require(isinstance(stage, Stage) and isinstance(stage.step, dict), "Invalid stage")
        step = stage.step
        require(nonempty(step.get("name")), "A stage needs a name")
        require(valid_id(stage.id) and stage.id not in previous, "Invalid or duplicate stage ID")
        require(
            not {"cache", "cache_name", "observed", "refresh_reason"}.intersection(step),
            "Use the policy to control reuse and observation",
        )
        require(
            stage.probes is None
            or isinstance(stage.probes, dict)
            and stage.probes.keys() <= {"libraries", "spack"},
            "Unknown worker probes",
        )
        probes = stage.probes or {}
        paths = probes.get("libraries", {})
        require(
            isinstance(paths, dict)
            and all(
                nonempty(k) and nonempty(v) and Path(v).is_absolute() for k, v in paths.items()
            ),
            "Invalid library paths",
        )
        if "spack" in probes:
            binding = probes["spack"]
            require(
                isinstance(binding, list)
                and len(binding) == 2
                and all(nonempty(v) and Path(v).is_absolute() for v in binding),
                "Expected an absolute Spack manifest and solver path",
            )
        rule = policy.reuse.get(step.get("name"), policy.reuse.get("*", {}))
        cache = "off" if rule.get("mode", "fresh") == "fresh" else "use"
        flow_spec.validate({**step, "cache": cache}, previous)
        previous[stage.id] = set(step.get("outputs", []))
    require(
        policy.placement.get("nodes", {}).keys() <= previous.keys(),
        "Placement names an unknown node",
    )


def default_jobs(stage_count, policy):
    """Choose a conservative limit for a new plan or a changed placement."""
    if "cuda_device" in policy.placement or "cuda" in policy.record:
        # All stages see the same allocation. Sharing it requires an explicit limit.
        return 1
    available = os.sched_getaffinity(0)
    if cpus := policy.cpus():
        available = available.intersection(cpus)
    for limit in range(min(4, len(available), stage_count), 1, -1):
        # A mask with at least 'limit' CPUs can accommodate any other active
        # stages. Require narrower masks to be disjoint at this limit.
        pinned = set()
        for mask in policy.placement.get("nodes", {}).values():
            eligible = available.intersection(mask)
            if len(eligible) >= limit:
                continue
            if not eligible or not pinned.isdisjoint(eligible):
                break
            pinned.update(eligible)
        else:
            return limit
    return 1


def local_jobs(stages, policy, jobs, stage_seconds):
    """Resolve the default once when saving a new local graph."""
    validate(stages, "local", policy, 1 if jobs is None else jobs, stage_seconds)
    return default_jobs(len(stages), policy) if jobs is None else jobs


def prepare(
    store: Store,
    study: str,
    run_id: str,
    stages: list[Stage],
    *,
    cwd: Path,
    engine: str = "local",
    policy: Policy | None = None,
    jobs: int | None = None,
    stage_seconds: int = 120,
    parents=(),
) -> Submission:
    """Validate a whole graph before submission. Identical run IDs resume one graph.

    A new run ID asks the policy to decide reuse again. A new stage ID creates a
    separate cache namespace. Only the local scheduler accepts new submissions.
    """
    require(nonempty(study) and nonempty(run_id), "Missing study or run ID")
    require_local(engine)
    parents = tuple(parents)
    cwd = Path(cwd).resolve(strict=True)
    require(cwd.is_dir(), "Expected a working directory")
    policy = Policy() if policy is None else policy
    limit = local_jobs(stages, policy, jobs, stage_seconds)
    fields = {
        "run_id": run_id,
        "engine": engine,
        "jobs": limit,
        "stage_seconds": stage_seconds,
        "dispatcher": {
            "source": str(_SOURCE),
            "root": str(store.root.resolve()),
            "python": sys.executable,
            "bootstrap": digest(_BOOTSTRAP.encode()),
        },
        "cwd": str(cwd),
        "policy": asdict(policy),
        "stages": {s.id: asdict(s) for s in stages},
    }
    key = digest(canonical([study, run_id]))
    base = store.root.resolve() / "dispatch" / key
    with store.lock(f"submit:{key}"):
        # A portable project omits launch directories. The durable records
        # still reserve a name, even if the original coordinator disappeared.
        view = View(store)
        view.require_complete()
        history = [
            row
            for row in view.by_kind["submission"]
            if row["study"] == study and row["run_id"] == run_id
        ]
        marker = base / "submission.id"
        require(
            len(history) <= 1,
            "More than one submission already uses this run ID. Choose a new run ID.",
            "run_conflict",
        )
        if marker.exists():
            require(
                history and marker.read_text().strip() == history[0]["id"],
                "The submission marker disagrees with the project history",
                "run_conflict",
            )
        if history:
            record = history[0]
            if jobs is None:
                # The original submission owns its limit, even after an affinity change.
                require(type(record.get("jobs")) is int and record["jobs"] > 0, "Invalid job limit")
                fields["jobs"] = record["jobs"]
            require(
                record["parents"] == sorted(set(parents))
                and all(canonical(record.get(k)) == canonical(v) for k, v in fields.items()),
                f"Run ID already used for a different graph or location ({record['id']}). "
                "Inspect the saved run or choose a new run ID.",
                "run_conflict",
            )
        else:
            record = store.add("submission", study, fields, parents=parents)
        base.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix="attempt-", dir=base))
        (directory / "engine").mkdir()
        submission = Submission(store, record, directory)
        prefix = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            _BOOTSTRAP,
            str(_SOURCE),
            str(store.root.resolve()),
            record["id"],
            str(directory),
        ]
        plan = {
            "version": 1,
            "jobs": record["jobs"],
            "run_dir": str(directory / "engine"),
            "nodes": [
                {"id": s.id, "argv": [*prefix, s.id], "deps": s.dependencies} for s in stages
            ],
        }
        submission.plan.write_bytes(canonical(plan))
        read_plan(submission.plan)
        if not marker.exists():
            temporary = directory / "submission.id"
            temporary.write_text(record["id"] + "\n")
            os.link(temporary, marker)
    return submission
