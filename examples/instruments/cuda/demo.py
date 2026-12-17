"""Check one saved Poisson solution on a local GPU in a writable copy of a Praxic project."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from praxic_evidence.dispatch import Stage
from praxic_evidence.instruments.cuda import select
from praxic_evidence.policy import Policy
from praxic_evidence.records import require
from praxic_evidence.science import Science
from praxic_evidence.store import digest


def stage(field_result, uuid=None, *, python=sys.executable):
    """Pass an explicit UUID to cross-check the policy, or use its single-device mask."""
    program = "examples/instruments/cuda/field.py"
    command = [str(python), "-I", "-B", program]
    if uuid is not None:
        command.append(uuid)
    return Stage(
        "square",
        {
            "name": "square",
            "argv": command,
            "code": [
                program,
                "praxic_evidence/__init__.py",
                "praxic_evidence/instruments/__init__.py",
                "praxic_evidence/instruments/cuda.py",
            ],
            "inputs": {"solution.h5": field_result},
            "outputs": ["check.json", "squares.f64"],
        },
    )


def run(project, source_run, uuid, run_id, *, python=sys.executable):
    """Save and run a local experiment. Check placement again on every submission."""
    uuid = select(uuid)
    policy = Policy(placement={"cuda_device": uuid}, record=["affinity", "cuda"])
    graph = Science(project, study="cuda-p2")
    graph.store.init()  # A portable handoff can omit the working directories.
    scope = {"source_run": source_run, "operation": "binary64 square of each P2 nodal value"}
    field = graph.file_result(
        text="Stored Poisson P2 solution",
        scope=scope,
        run=source_run,
        node="p2_build_solution",
        output="out.h5",
    )
    plan = graph.plan(
        "Compare CUDA and CPU squares of the stored nodal values.",
        scope=scope,
        stages=[stage(field, uuid, python=python)],
        cwd=ROOT,
        policy=policy,
    )
    attempt = plan.run(run_id)
    node = plan.report(attempt)["nodes"]["square"]
    result = plan.result(attempt, node="square", output="check.json", metric="nonzero_squares")
    squares = plan.file(
        attempt, node="square", output="squares.f64", text="CUDA squares, little-endian binary64"
    )
    check = graph.manifest(graph[result]["experiment"])["metrics"][0]
    data = graph.read_file(squares)
    observed = node["facts"]["cuda"]
    require(
        check["case_id"] == graph[field]["sha256"]
        and check["context_uuid"] == check["requested_uuid"] == check["mask"] == uuid
        and check["cuda"]["visible_uuids"] == [uuid]
        and check["cuda"]["driver_version"] == observed["driver_version"]
        and check["cuda"]["devices"] == [d for d in observed["devices"] if d["uuid"] == uuid]
        and len(data) == 8 * check["count"]
        and digest(data) == check["gpu_sha256"] == check["cpu_sha256"],
        "Stored input, device or output disagrees with the CUDA check",
    )
    return {
        "field": field,
        "plan": plan.id,
        "run": attempt,
        "fresh": node["fresh"],
        "result": result,
        "squares": squares,
        "check": check,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Writable project copy")
    parser.add_argument("--source-run", required=True, help="Manager run with p2_build_solution")
    parser.add_argument("--uuid", required=True, help="Full visible GPU UUID")
    parser.add_argument("--run-id", required=True, help="New submission name or one to resume")
    print(json.dumps(run(**vars(parser.parse_args())), indent=2))
