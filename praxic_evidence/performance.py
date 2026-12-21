"""Reconstruct solver timings from their scientific runs, including warm requests."""

from __future__ import annotations

from . import dispatch, json_codec
from .instruments import reframe
from .policy import Policy
from .records import require, typed
from .store import Error, canonical, digest, parse

# Both the Python decision and the ReFrame input select precisely these fields.
MATCH = (
    "cpu_model",
    "architecture",
    "affinity",
    "topology",
    "threads",
    "ranks",
    "libraries",
    "software",
    "degree",
    "problem",
    "solver",
    "configuration",
    "environment",
    "timer",
    "instrumentation",
)
LINKS = ("manager_run", "scheduled_step", "request", "execution", "measurement")


def sample(store, report, degree=2):
    """Use only the original producer's facts, keeping the requesting step separately."""
    require(type(degree) is int and degree in (1, 2), "Invalid finite element degree")
    job = report["nodes"][f"p{degree}_solve_native"]
    request = typed(store, job["producer"], "request")
    argv = request["argv"]
    inputs = {f["path"]: f["blob"] for f in request["inputs"]}
    code = {f["path"]: f["blob"] for f in request["code"]}
    measured = typed(store, job["outputs"]["solver-meta.json"], "artifact")
    meta = parse(store.blob(measured["blob"]))
    facts = job["facts"]
    solver = code[argv[argv.index("--in") - 1]]
    problem = inputs[argv[argv.index("--in") + 1]]
    configuration = inputs[argv[argv.index("--config") + 1]]
    assembly = report["nodes"][f"p{degree}_assemble_native"]
    require(
        problem == typed(store, assembly["outputs"]["out.h5"], "artifact")["blob"]
        and meta["executable_digest"] == solver
        and meta["affinity"] == facts["affinity"]
        and type(meta["elapsed_ns"]) is int
        and meta["elapsed_ns"] > 0
        and type(meta["ranks"]) is int
        and meta["ranks"] == 1
        and type(meta["threads"]) is int
        and meta["threads"] == 1,
        "Measured process does not match the recorded solver, problem or placement",
        "corrupt",
    )
    wrappers = [value for path, value in code.items() if path.endswith("/solve_measured.py")]
    require(len(wrappers) == 1, "Expected the process timer in the recorded code")
    probe = "none"
    require(
        ("--adiak" in argv) == ("adiak" in meta),
        "Inconsistent instrumentation",
        "corrupt",
    )
    if "adiak" in meta:
        observed = meta["adiak"]
        binary = code[argv[argv.index("--adiak") + 1]]
        loaded = observed["library_digests"]
        require(
            observed["pid"] == meta["pid"]
            and observed["executable_digest"] == solver
            and loaded.get(observed["probe"]) == binary
            and set(facts["libraries"].values()) <= set(loaded.values()),
            "Unverified Adiak observation",
            "corrupt",
        )
        # A temporary staging directory contributes no software identity.
        probe = {
            "version": observed["version"],
            "probe": binary,
            "phase": observed["sample_phase"],
            "mapped_sha256": digest(canonical(sorted(loaded.values()))),
        }
    return {
        "manager_run": report["id"],
        "scheduled_step": job["id"],
        "request": job["request"],
        "execution": job["execution"],
        "measurement": measured["id"],
        "fresh": job["fresh"],
        "elapsed_ns": meta["elapsed_ns"] if job["fresh"] else None,
        "facts": {
            **{k: facts[k] for k in ("cpu_model", "architecture", "affinity", "libraries")},
            "topology": facts.get("hwloc", {}).get("topology_digest", "unobserved"),
            "software": facts.get("spack", {}).get("spec_digest", "unobserved"),
            "degree": degree,
            "threads": meta["threads"],
            "ranks": meta["ranks"],
            "problem": problem,
            "solver": solver,
            "configuration": configuration,
            "environment": request["environment"],
            "timer": {
                "method": "monotonic_ns/Popen-to-wait",
                "code": wrappers[0],
                "interpreter": request["executable_digest"],
            },
            "instrumentation": probe,
        },
    }


def _row(s):
    return {
        "id": s["execution"],
        "fresh": s["fresh"],
        "seconds": s["elapsed_ns"] / 1e9 if s["fresh"] else None,
        **s["facts"],
    }


def checked_rows(store, samples):
    """Refuse substituted timings or eligibility flags before the external check."""
    rows = []
    for declared in samples:
        report = dispatch.inspect_run(store, declared["manager_run"])
        actual = sample(store, report, declared["facts"]["degree"])
        require(
            canonical(actual) == canonical(declared),
            "Sample differs from the saved solve",
            "corrupt",
        )
        rows.append(_row(actual))
    return rows


def links(samples):
    return [{k: s[k] for k in LINKS} for s in samples]


def inspect_check(store, record):
    """Check the precise request, observations and comparison rule behind a performance check."""
    check = typed(store, record, "performance_check")
    raw = store.blob(check["input"])
    try:
        data = reframe._parse(raw)
        out = reframe._parse(store.blob(check["output"]))
        report = store.blob(check["native"]) if check["native"] is not None else None
        reframe.review(raw, out, report)
    except (ValueError, KeyError, TypeError, RuntimeError) as exc:
        raise Error("corrupt", f"Invalid saved ReFrame evidence: {exc}") from exc
    require(
        data["match"] == list(MATCH)
        and len(data["samples"]) == len(check["samples"])
        and check["parents"] == sorted({key for s in check["samples"] for key in s.values()})
        and out["input_sha256"] == check["input"]
        and out["match"] == data["match"]
        and out["passed"] == check["passed"]
        and out["report_sha256"] == check["native"],
        "Performance evidence is incomplete",
        "corrupt",
    )
    samples = []
    for row, ref in zip(data["samples"], check["samples"], strict=True):
        report = dispatch.inspect_run(store, ref["manager_run"])
        s = sample(store, report, row["degree"])
        require(links([s]) == [ref], "Wrong solver measurement links", "corrupt")
        # ReFrame uses floating-point seconds. Preserve JSON types in the comparison.
        require(
            json_codec.dumps(_row(s), sort_keys=True) == json_codec.dumps(row, sort_keys=True),
            "ReFrame used a different solver observation",
            "corrupt",
        )
        samples.append(s)
    rule = Policy(
        comparison={
            "match": list(MATCH),
            "fresh": True,
            "repetitions": data["repetitions"],
        }
    )
    decision = rule.compare(samples)
    if out["status"] == "ineligible":
        decision["eligible"] = False
        decision["reasons"] += out["reasons"]
    else:
        require(
            decision["eligible"] and len(samples) == data["repetitions"],
            "ReFrame and recorded comparison disagree",
            "corrupt",
        )
    return decision
