"""Publish pool evidence once locally and reconstruct it offline without a worker.

The native receipt preserves the event order, even for attempts that never
returned. Publication and inspection use the same projection. On inspection
each expected row must already exist at its exact content address.
"""

from __future__ import annotations

from graphlib import TopologicalSorter

from .. import capture, dispatch, flow_cache, workflow
from ..graph import View
from ..records import require, typed
from ..store import SCHEMA, Error, canonical, digest, parse
from . import _materials, _parents, _submission_fields, slurm
from .state import State, check, check_captures


def verify_blobs(source, state, *, destination=None):
    """Check all declared input and output bytes, including diagnostic streams."""
    sizes = {}

    def size(key):
        if key not in sizes:
            data = source.blob(key)
            sizes[key] = len(data)
            if destination is not None:
                destination.put_blob(data)
        return sizes[key]

    for key in _materials(state.manifest):
        size(key)
    for row in state.nodes.values():
        for attempt in row["attempts"]:
            run = (attempt["result"] or {}).get("execution")
            if run:
                check_captures(run, size)
        for key in row["outputs"].values():
            size(key)


class _Records:
    """Route ordinary workflow publication to a transaction or to exact read-only checks."""

    def __init__(self, source, *, write):
        self.source = source
        self.write = write
        self.get = source.get
        self.blob = source.blob
        self.view = View(source) if write else source
        self.view.require_complete()
        self.heads = None

    def add(self, kind, study, fields, *, parents=()):
        if self.write:
            return self.source.add(kind, study, fields, parents=parents)
        expected = {
            **fields,
            "kind": kind,
            "study": study,
            "schema": SCHEMA,
            "parents": sorted(set(parents)),
        }
        return typed(self.source, digest(canonical(expected)), kind)

    def bind(self, req, run, artifacts):
        # A pool can be republished after another submission's publication.
        # Reconstruct its original scope without changing a later head.
        saved = [
            b for b in self.view.related("cache_binding", req["id"]) if b["execution"] == run["id"]
        ]
        if saved:
            check(len(saved) == 1, "Ambiguous producer binding")
            private = "pool" in saved[0]
        else:
            check(self.write, "Missing producer binding")
            if self.heads is None:
                self.heads = flow_cache.content_heads(self.view, req["study"])
            private = flow_cache.key(req) in self.heads
        result = flow_cache.bind_pool(self, req, run, artifacts, private=private)
        if self.heads is not None and not private:
            self.heads[result["key"]] = result
        return result


def _request(records, sub, task, fields, nodes):
    inputs = []
    for entry in fields["inputs"]:
        ref = task.step.get("inputs", {}).get(entry["path"])
        if isinstance(ref, dict):
            artifact = nodes[ref["step"]]["outputs"][ref["output"]]
            check(records.get(artifact)["blob"] == entry["blob"], "Input bytes changed")
            entry = {**entry, "artifact": artifact}
        inputs.append(entry)
    parents = [sub["id"], *fields["about"], *(f["artifact"] for f in inputs if "artifact" in f)]
    return records.add(
        "request",
        sub["study"],
        {**fields, "inputs": inputs, "pool": sub["id"], "node": task.id},
        parents=parents,
    )


def _attempt(records, req, claim):
    study = req["study"]
    result = claim["result"] or {}
    identity = result.get("worker")
    details = None if not identity else {k: identity[k] for k in ("python", "package")}
    check(flow_cache.key(req) == claim["key"], "Wrong attempt identity")
    attempt = records.add(
        "attempt",
        study,
        {
            "request": req["id"],
            "nonce": claim["token"],
            "worker": details,
            "started_ns": claim["at"],
            "timeout_ms": claim["timeout_ms"],
            "allocation": claim["worker"],
            "cpus": claim["cpus"],
            "devices": claim["devices"],
            "memory_mib": claim["memory"],
        },
        parents=[req["id"]],
    )
    run = None
    if identity:
        proc = records.add(
            "worker",
            study,
            {
                **identity,
                "request": req["id"],
                "attempt": attempt["id"],
            },
            parents=[attempt["id"]],
        )
        run = records.add(
            "execution",
            study,
            {
                **result["execution"],
                "request": req["id"],
                "attempt": attempt["id"],
                "worker": proc["id"],
                "peak_mib": result["peak_mib"],
                "oom": result["oom"],
                "oom_kills": result["oom_kills"],
            },
            parents=[req["id"], attempt["id"], proc["id"]],
        )
    return attempt, run


def _step(records, req, row, run, nodes):
    """A hit has its own request and artifacts but never a new timing."""
    study = req["study"]
    hit, binding = None, None
    if "reuse" in row:
        source = row["reuse"]["source"]
        key = source.get("binding")
        if "task" in source:
            key = nodes[source["task"]]["binding"]
        binding = typed(records, key, "cache_binding")
        run = flow_cache.verify_content(
            records,
            study,
            binding,
            flow_cache.key(req),
            pool=req["pool"] if "task" in source else None,
        )
        check(run["outputs"] == row["outputs"], "Reuse substituted different bytes")
        match = {"binding": binding, "drift": [], "artifacts": binding["artifacts"]}
        hit = flow_cache.hit(records, req, match)
    if run is None:
        return {}, []
    artifacts = workflow._publish_artifacts(records, req, run, hit)
    if not hit and row["status"] == "succeeded" and req["cache"] == "use":
        binding = records.bind(req, run, artifacts)
    hit_id = hit["id"] if hit else None
    binding_id = binding["id"] if binding else None
    outputs = {k: v for k, v in artifacts.items() if k not in capture.STREAMS}
    fields = {
        "request": req["id"],
        "execution": run["id"],
        "hit": hit_id,
        "binding": binding_id,
        "stdout": artifacts["stdout"],
        "stderr": artifacts["stderr"],
        "outputs": outputs,
    }
    parents = [req["id"], run["id"], hit_id, binding_id, *artifacts.values()]
    receipt = records.add("step_result", study, fields, parents=[k for k in parents if k])
    producer = typed(records, run["request"], "request")
    if run["status"] == "succeeded":
        dispatch._worker(records, run, producer)
        for key in artifacts.values():
            capture.read_artifact(records, typed(records, key, "artifact"))
    return {
        **fields,
        "result": receipt["id"],
        "cached": bool(hit),
        "fresh": not hit,
        "producer": producer["id"],
        "worker": run.get("worker"),
        "elapsed_ns": None if hit else run["elapsed_ns"],
        "facts": producer["observed"],
    }, [receipt["id"]]


def _project(records, sub, state):
    report = state.report()
    order = {}
    for name, task in state.tasks.items():
        row = state.nodes[name]
        extra = (
            row["origin"],
            row.get("blocked_by"),
            row.get("reuse", {}).get("source", {}).get("task"),
        )
        order[name] = sorted({*task.dependencies, *(v for v in extra if v)})
    nodes = {}
    for name in TopologicalSorter(order).static_order():
        task, row = state.tasks[name], state.nodes[name]
        parents = [sub["id"], *(nodes[p]["id"] for p in order[name])]
        attempts = []
        req = run = None
        for claim in row["attempts"]:
            req = _request(records, sub, task, claim["request"], nodes)
            attempt, run = _attempt(records, req, claim)
            parents.append(attempt["id"])
            if run:
                parents.append(run["id"])
            attempts.append(
                {
                    "id": attempt["id"],
                    "execution": run["id"] if run else None,
                    "status": claim["status"],
                }
            )
        if "request" in row and (not req or "reuse" in row or "blocked_by" in row):
            req = _request(records, sub, task, row["request"], nodes)
            run = None
        detail = {
            "outputs": {},
            "result": None,
            "execution": None,
            "fresh": False,
            "cached": False,
            "elapsed_ns": None,
            "request": req["id"] if req else None,
        }
        if req:
            parents.append(req["id"])
            extra, links = _step(records, req, row, run, nodes)
            parents.extend(links)
            detail.update(extra, key=flow_cache.key(req), allocation=row["allocation"])
        status = report["statuses"][name]
        if status != "succeeded":
            detail.update(fresh=False, elapsed_ns=None, outputs={})
        check(
            status != "succeeded"
            or (detail["result"] and set(detail["outputs"]) == set(task.step.get("outputs", []))),
            "Missing step result",
        )
        fields = {
            "submission": sub["id"],
            "node": name,
            "status": status,
            "attempts": attempts,
            "decision": row.get("decision"),
            "result": detail["result"],
            "duplicate": False,
            "retries": row["retries"],
            "decisions": [
                {k: a[k] for k in ("token", "worker", "status", "at", "finished_ns")}
                for a in row["decisions"]
            ],
            "origin": row["origin"],
            "children": row.get("children"),
            "error": row.get("error"),
            "blocked_by": row.get("blocked_by"),
        }
        saved = records.add("scheduled_step", sub["study"], fields, parents=parents)
        nodes[name] = {**fields, **detail, "id": saved["id"]}
    return nodes


def _submission(source, key, plan):
    sub = typed(source, key, "submission")
    fields = _submission_fields(plan, sub["directory"])
    check(
        sub["study"] == plan["study"]
        and source.blob(sub["plan"]) == canonical(plan)
        and all(sub[k] == v for k, v in fields.items())
        and sub["parents"] == _parents(plan),
        "Pool differs from the frozen submission",
    )
    for artifact, sha in plan["artifacts"].items():
        row = typed(source, artifact, "artifact")
        check(row["blob"] == sha, "Changed external artifact")
        capture.read_artifact(source, row)
    return sub


def _fields(sub, nodes, native, status):
    return {
        "engine": "native",
        "version": 1,
        "submission": sub["id"],
        "status": status,
        "nodes": {k: v["id"] for k, v in nodes.items()},
        "native": native,
        "plan": sub["plan"],
    }


def publish(store, pool):
    state = pool._read()
    require(
        not state.live and state.complete,
        "Pool still has live workers or outstanding work",
        "incomplete_graph",
    )
    sub = _submission(store, pool.submission, pool.manifest)
    verify_blobs(pool, state, destination=store)
    accounting = slurm.accounting(pool, workers=state.workers)
    require(
        not accounting["outstanding"],
        "Run pool sync to confirm outstanding Slurm jobs",
        "incomplete_graph",
    )
    slurm.verify(accounting, state.workers, pool.manifest, sub["directory"])
    native = store.put_blob(canonical({"events": state.history, "slurm": accounting}))
    with store.lock("workflow:" + sub["study"]), store.batch():
        nodes = _project(_Records(store, write=True), sub, state)
        fields = _fields(sub, nodes, native, state.report()["status"])
        run = store.add(
            "manager_run", sub["study"], fields, parents=[sub["id"], *fields["nodes"].values()]
        )
        report = inspect_run(View(store), run)
    return report


def inspect_run(source, run):
    """Rebuild the independent inventory from the frozen inputs and recorded decisions."""
    try:
        if not isinstance(source, View):
            source = View(source)
        plan = parse(source.blob(run["plan"]))
        sub = _submission(source, run["submission"], plan)
        receipt = parse(source.blob(run["native"]))
        check(
            receipt.keys() == {"events", "slurm"} and isinstance(receipt["events"], list),
            "Invalid pool receipt",
        )
        state = State(plan)
        for event in receipt["events"]:
            state.apply(event)
        check(state.complete and not state.live, "Unfinished pool")
        slurm.verify(receipt["slurm"], state.workers, plan, sub["directory"])
        verify_blobs(source, state)
        report = state.report()
        checked = _Records(source, write=False)
        nodes = _project(checked, sub, state)
        fields = _fields(sub, nodes, run["native"], report["status"])
        expected = checked.add(
            "manager_run", sub["study"], fields, parents=[sub["id"], *fields["nodes"].values()]
        )
        check(run["id"] == expected["id"], "Inconsistent pool inventory or scheduler evidence")
        return {
            **report,
            "id": run["id"],
            "submission": sub["id"],
            "engine": "native",
            "version": "1",
            "nodes": nodes,
            "slurm": receipt["slurm"],
            "placement": {
                "allocation_limit": plan["allocation_limit"],
                "peak_allocations": state.peak_allocations,
            },
        }
    except (AttributeError, KeyError, TypeError, IndexError, ValueError) as exc:
        raise Error("corrupt", f"Invalid native pool receipt: {exc}") from exc
