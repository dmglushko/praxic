"""Re-evaluate a comparison policy on the workers behind saved manager runs."""

from dataclasses import asdict

from . import performance
from .engines import valid_id
from .policy import Policy
from .pool import origins
from .records import require, typed
from .store import canonical, digest, parse

_SOLVERS = {"p1_solve_native": 1, "p2_solve_native": 2}


def _files(entries):
    files = {f["path"]: f["blob"] for f in entries}
    require(len(files) == len(entries), "Ambiguous staged paths", "corrupt")
    return files


def _producer(store, study, report, node, job, pools):
    """The requesting manager may have reused another manager's work."""
    request = typed(store, job["producer"], "request")
    if report["engine"] == "native":
        return origins.producer(store, study, report, node, job, request, pools)
    workflow = typed(store, request["workflow"], "workflow_run")
    submission = typed(store, workflow["run_id"], "submission")
    stage = submission["stages"][node]
    policy = Policy(**submission["policy"])
    cpus = policy.cpus(node)
    observed = request["observed"]
    require(
        submission["study"] == study
        and workflow["study"] == request["study"] == f"{study}/stage/{node}"
        and workflow["id"] in request["parents"]
        and stage["id"] == node
        and stage["step"]["name"] == request["step"]
        and stage["step"]["argv"] == request["argv"]
        and canonical(stage["step"].get("conditions", {}))
        == canonical(request["conditions"]["declared"])
        and canonical(observed) == canonical(job["facts"])
        and observed.keys() <= set(policy.record)
        and (
            not cpus
            or "affinity" not in policy.record
            or canonical(observed["affinity"]) == canonical(sorted(cpus))
        ),
        "Inconsistent producer submission or worker observations",
        "corrupt",
    )
    placement = {"requested_jobs": submission["jobs"]}
    if cpus:
        placement["cpus"] = sorted(cpus)
    return request, submission, placement


def _argument(argv, flag):
    require(
        argv.count(flag) == 1 and not any(arg.startswith(flag + "=") for arg in argv),
        f"Missing or ambiguous {flag} in Poisson command",
        "corrupt",
    )
    return argv[argv.index(flag) + 1]


def _check_interval(meta, execution):
    """The solver timer runs inside the worker command on the same monotonic clock."""
    offset = 0
    if "started_monotonic_ns" in meta and "started_monotonic_ns" in execution:
        start = meta["started_monotonic_ns"]
        outer = execution["started_monotonic_ns"]
        require(type(start) is int and type(outer) is int, "Invalid process clock", "corrupt")
        offset = start - outer
    require(
        offset >= 0 and offset + meta["elapsed_ns"] <= execution["elapsed_ns"],
        "Solver interval outside the worker command",
        "corrupt",
    )


def _solver(store, report, node, request, execution, row):
    degree = _SOLVERS[node]
    assembly = report["nodes"][f"p{degree}_assemble_native"]
    source = typed(store, assembly["producer"], "request")
    config = _argument(source["argv"], "--config")
    actual = parse(store.blob(_files(source["inputs"])[config]))["degree"]
    require(
        type(actual) is int and actual == degree, "Assembly degree differs from node", "corrupt"
    )

    argv = request["argv"]
    problem = _argument(argv, "--in")
    configuration = _argument(argv, "--config")
    if any(arg == "--adiak" or arg.startswith("--adiak=") for arg in argv):
        _argument(argv, "--adiak")
    (wrapper,) = (f["path"] for f in request["code"] if f["path"].endswith("/solve_measured.py"))
    require(
        argv.count(wrapper) == 1
        and 0 < argv.index(wrapper) < argv.index("--in") - 1
        and all(
            a.startswith("-") and not a.startswith(("-c", "-m"))
            for a in argv[1 : argv.index(wrapper)]
        ),
        "Expected the recorded Poisson process timer to be invoked",
        "corrupt",
    )
    sample = performance.sample(store, report, degree)
    artifact = typed(store, report["nodes"][node]["outputs"]["solver-meta.json"], "artifact")
    meta = parse(store.blob(artifact["blob"]))
    _check_interval(meta, execution)
    elapsed = meta["elapsed_ns"] if row["fresh"] else None
    facts = {k: sample["facts"][k] for k in performance.MATCH}
    require(
        all(sample[k] == row[k] for k in ("manager_run", "scheduled_step", "request", "execution"))
        and sample["measurement"] == artifact["id"]
        and sample["fresh"] is row["fresh"]
        and type(facts["degree"]) is int
        and facts["degree"] == degree
        and canonical(facts["affinity"]) == canonical(meta["affinity"])
        and facts["solver"] == meta["executable_digest"]
        and facts["problem"] == row["facts"]["inputs"][problem]
        and facts["configuration"] == row["facts"]["inputs"][configuration]
        and facts["timer"]["code"] == row["facts"]["code"][wrapper]
        and canonical(sample["elapsed_ns"]) == canonical(elapsed),
        "Solver measurement differs from the selected worker or command",
        "corrupt",
    )
    # A missing optional probe is not a shared software or hardware identity.
    missing = [k for k in ("topology", "software") if facts[k] == "unobserved"]
    return {
        **row,
        "measurement": artifact["id"],
        "elapsed_ns": elapsed,
        "facts": row["facts"] | facts | dict.fromkeys(missing),
        "missing": missing,
    }


def _sample(store, study, report, node, measurement, pools):
    job = report["nodes"][node]
    require(job.get("status", "succeeded") == "succeeded", "Select a successful task")
    request, origin, placement = _producer(store, study, report, node, job, pools)
    ordered = origin["kind"] == "step_result"
    execution = typed(store, job["execution"], "execution")
    require(
        job["fresh"] is (not job["cached"] and not job["duplicate"])
        and job["cached"] is (job["request"] != request["id"])
        and execution["status"] == "succeeded"
        and execution["worker"] == job["worker"]
        and execution["request"] == request["id"]
        and (job["cached"] or origin["id"] == report["submission"])
        and canonical(job["elapsed_ns"])
        == canonical(execution["elapsed_ns"] if job["fresh"] else None),
        "Inconsistent execution or freshness",
        "corrupt",
    )
    if job["fresh"] and report["placement"]:
        placement.update(report["placement"])
    inputs, code = _files(request["inputs"]), _files(request["code"])
    facts = {
        "manager": None if ordered else origin["engine"],
        "manager_version": report["version"] if job["fresh"] else None,
        "placement": placement,
        "conditions": request["conditions"] if ordered else request["conditions"]["declared"],
        "upstream": None if ordered else request["conditions"].get("upstream"),
        "inputs": inputs,
        "inputs_digest": digest(canonical(inputs)),
        "code": code,
        "code_digest": digest(canonical(code)),
        "argv": request["argv"],
        "executable": request["executable"],
        "executable_target": request["executable_target"],
        "executable_digest": request["executable_digest"],
        "environment": request["environment"],
        "timer": None if ordered else "command/monotonic_ns",
    }
    sample = {
        "manager_run": report["id"],
        "submission": report["submission"],
        "engine": report["engine"],
        "version": report["version"],
        "placement": report["placement"],
        "scheduled_step": job["id"],
        "request": job["request"],
        "allocation": job["allocation"],
        "producer_submission": None if ordered else origin["id"],
        "producer": request["id"],
        "worker": job["worker"],
        "execution": execution["id"],
        "fresh": job["fresh"],
        "cached": job["cached"],
        "duplicate": job["duplicate"],
        "elapsed_ns": job["elapsed_ns"],
        "facts": facts,
    }
    if ordered:
        sample.update(
            producer_workflow=request["workflow"],
            producer_step=request["step"],
            producer_result=origin["id"],
        )
    # Ordered observations are caller-supplied. A dotted key such as
    # placement.cpus must not shadow a field derived from the receipt.
    reserved = facts.keys() | sample.keys()
    facts.update({k: v for k, v in job["facts"].items() if k.partition(".")[0] not in reserved})
    if measurement == "poisson-solver":
        return _solver(store, report, node, request, execution, sample)
    return sample


def project(store, study, reports, projection):
    """Derive both selectable integer readings and a replayable policy decision."""
    require(
        projection.keys() == {"comparison", "node", "measurement"}
        and valid_id(projection["node"])
        and projection["measurement"] in ("command", "poisson-solver")
        and isinstance(projection["comparison"], dict),
        "Expected a comparison policy, node and measurement",
    )
    node, measurement = projection["node"], projection["measurement"]
    require(
        measurement == "command" or node in _SOLVERS, "Select p1_solve_native or p2_solve_native"
    )
    policy = Policy(**projection["comparison"])
    require(
        canonical(asdict(policy)) == canonical(projection["comparison"]),
        "Expected a complete comparison policy",
    )
    reports = tuple(reports)
    pools = origins.Reports(store, reports)
    samples = [_sample(store, study, r, node, measurement, pools) for r in reports]
    fresh = [s["execution"] for s in samples if s["fresh"]]
    require(len(fresh) == len(set(fresh)), "One execution claimed fresh twice", "corrupt")
    decision = policy.compare(samples)
    provenance = {
        "study": study,
        "node": node,
        "measurement": measurement,
        "policy": asdict(policy),
        "samples": samples,
        "decision": decision,
    }
    rows = [
        {
            "case_id": "comparison",
            "eligible": int(decision["eligible"]),
            "executions": decision["executions"],
        }
    ]
    for sample in samples:
        row = {"case_id": sample["manager_run"]}
        if sample["fresh"]:
            row["elapsed_ns"] = sample["elapsed_ns"]
        rows.append(row)
    return provenance, rows
