"""Cross-check the local scheduler's report against its plan and saved projection.

Only the local runner writes receipts. Receipts from the retired manager
adapters and the loopback Slurm bridge are checked by revision d50d0d5.
"""

import json
import re

from praxic_evidence.engines import parse_plan
from praxic_evidence.graph import ARCHIVE
from praxic_evidence.records import require
from praxic_evidence.store import canonical, digest, parse

ENGINE = "local"
_SOURCES = ["engine.json"]


def _hex(value, size=64):
    return isinstance(value, str) and len(value) == size and re.fullmatch("[0-9a-f]+", value)


def _command(argv):
    return digest(json.dumps(list(argv), separators=(",", ":")).encode())


def _deps(stage):
    return sorted(
        {x["step"] for x in stage["step"].get("inputs", {}).values() if isinstance(x, dict)}
    )


def peak(intervals):
    """Count overlapping half-open intervals on one host's monotonic clock."""
    events = []
    for row in intervals:
        start, duration = row.get("started_monotonic_ns"), row.get("elapsed_ns")
        require(
            type(start) is int and start > 0 and type(duration) is int and duration > 0,
            "Invalid process interval",
            "corrupt",
        )
        events.extend(((start, 1), (start + duration, -1)))
    active = maximum = 0
    for _, delta in sorted(events):  # Equal timestamps finish before they start.
        active += delta
        maximum = max(maximum, active)
    return maximum


def require_local(sub):
    require(
        sub.get("engine") == ENGINE and "dispatcher" in sub,
        f"Receipts from the {sub.get('engine')} manager are checked by Praxic revision {ARCHIVE}",
        "archived_engine",
    )


def inventory(raw, sub):
    """Check task identities, dependencies and the job limit on every read.

    Version 1 recorded durations only, even when several slots were requested.
    """
    require_local(sub)
    native = parse(raw)
    require(
        isinstance(native, dict)
        and native.get("engine") == ENGINE
        and isinstance(native.get("version"), str)
        and isinstance(native.get("nodes"), dict)
        and native["nodes"].keys() == sub["stages"].keys(),
        "Missing or inconsistent native task inventory",
        "incomplete_graph",
    )
    nodes = native["nodes"]
    for name, item in nodes.items():
        require(
            isinstance(item, dict)
            and type(item.get("elapsed_ns")) is int
            and item["elapsed_ns"] > 0,
            f"Invalid or unsuccessful local task {name}",
            "incomplete_graph",
        )
    if native.get("version") == "1":
        require(
            native.keys() == {"engine", "version", "nodes"}
            and all(item.keys() == {"elapsed_ns"} for item in nodes.values()),
            "Unexpected serial scheduler evidence",
            "corrupt",
        )
        return native
    require(native.get("version") == "2", "Unsupported local scheduler version", "corrupt")
    require(
        native.keys() == {"engine", "version", "nodes", "jobs"}
        and type(native["jobs"]) is int
        and type(sub.get("jobs")) is int
        and native["jobs"] == sub["jobs"] > 0
        and nodes,
        "Invalid local scheduler job limit or inventory",
        "corrupt",
    )
    require(peak(nodes.values()) <= native["jobs"], "Local job limit exceeded", "corrupt")
    for name, row in nodes.items():
        require(
            row.keys() == {"parents", "started_monotonic_ns", "elapsed_ns"}
            and row["parents"] == _deps(sub["stages"][name]),
            f"Wrong local dependencies at {name}",
            "corrupt",
        )
        for parent in row["parents"]:
            require(
                parent in nodes
                and nodes[parent]["started_monotonic_ns"] + nodes[parent]["elapsed_ns"]
                <= row["started_monotonic_ns"],
                f"Local task {name} started before {parent} finished",
                "corrupt",
            )
    return native


def validate_plan(blob, sub, *, attempt=None):
    """Match commands and dependencies before launch and on offline inspection."""
    require_local(sub)
    plan = parse_plan(blob)
    require(
        {n.id for n in plan.nodes} == set(sub["stages"])
        and type(sub["jobs"]) is int
        and plan.jobs == sub["jobs"],
        "Plan mismatch",
        "corrupt",
    )
    if attempt is not None:
        require(
            plan.run_dir == (attempt / "engine").resolve(), "Plan belongs to a different attempt"
        )
    spec = sub["dispatcher"]
    for node in plan.nodes:
        require(
            list(node.deps) == _deps(sub["stages"][node.id])
            and len(node.argv) == 10
            and node.argv[-1] == node.id
            and node.argv[-3] == sub["id"]
            and node.argv[1:4] == ("-I", "-B", "-c")
            and digest(node.argv[4].encode()) == spec["bootstrap"]
            and node.argv[0] == spec["python"]
            and node.argv[5:7] == (spec["source"], spec["root"])
            and node.argv[-2] == str(plan.run_dir.parent)
            and plan.run_dir.name == "engine",
            f"Worker command changed at {node.id}",
            "corrupt",
        )
    return plan


def _projection(sub, plan, native, sources):
    """Keep the checked dependency identities, without logs or environment dumps."""
    return {
        "version": 1,
        "engine": ENGINE,
        "release": native["version"],
        "submission": sub["id"],
        "sources": sources,
        "tasks": {
            n.id: {
                "id": n.id,
                "parents": list(n.deps),
                "argv_sha256": _command(n.argv),
                "exit": 0,
            }
            for n in plan.nodes
        },
    }


def collect(attempt, sub, raw):
    """Accept an edge or successful task only after checking the scheduler report."""
    folder = attempt / "engine"
    require((folder / "engine.json").read_bytes() == raw, "Manager report bytes changed")
    native = inventory(raw, sub)
    plan_blob = (attempt / "plan.json").read_bytes()
    plan = validate_plan(plan_blob, sub, attempt=attempt)
    sources = {key: digest((folder / key).read_bytes()) for key in _SOURCES}
    return plan_blob, canonical(_projection(sub, plan, native, sources))


def verify(store, run, sub, native):
    """Replay the portable checks. Original file hashes also allow a full local recheck."""
    require("plan" in run and "receipts" in run, "Missing plan or native receipts", "corrupt")
    plan = validate_plan(store.blob(run["plan"]), sub)
    raw = store.blob(run["receipts"])
    projection = parse(raw)
    sources = projection.get("sources") if isinstance(projection, dict) else None
    require(
        isinstance(sources, dict)
        and sources.keys() == set(_SOURCES)
        and sources["engine.json"] == run["native"]
        and all(_hex(v) for v in sources.values())
        and raw == canonical(_projection(sub, plan, native, sources)),
        "Saved native task evidence differs from plan or inventory",
        "corrupt",
    )
    return plan


def check(store, report, attempt):
    """Recheck the raw scheduler files against both the plan and the portable projection."""
    run = store.get(report["id"])
    sub = store.get(report["submission"])
    plan, projection = collect(attempt, sub, store.blob(run["native"]))
    require(
        plan == store.blob(run["plan"]) and projection == store.blob(run["receipts"]),
        "Raw scheduler files differ from recorded evidence",
        "corrupt",
    )
    return sum(len(n.deps) for n in parse_plan(plan).nodes)
