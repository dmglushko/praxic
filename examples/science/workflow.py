"""From a workflow to a conditional Lean conclusion using only a local interpreter and Lean."""

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from praxic_evidence.dispatch import Stage
from praxic_evidence.policy import Policy
from praxic_evidence.records import require
from praxic_evidence.science import Science, quantity, readout


def stages():
    program = "midpoints.py"
    command = [sys.executable, "-I", "-B", "-S", program]
    partials = [
        Stage(
            name,
            {
                "name": "sum",
                "code": [program],
                "outputs": ["part"],
                "argv": [*command, str(start), str(start + 25)],
            },
        )
        for name, start in (("left", 0), ("right", 25))
    ]
    inputs = {s.id: {"step": s.id, "output": "part"} for s in partials}
    combine = Stage(
        "combine",
        {
            "name": "combine",
            "code": [program],
            "argv": command,
            "inputs": inputs,
            "outputs": ["reading.json"],
        },
    )
    return [*partials, combine]


def run(root, toolchain):
    root.mkdir(parents=True, exist_ok=False)
    science = Science(root, study="integration")
    scope = "Composite midpoint rule on x² over [0,1] with 50 equal subintervals"
    plan = science.plan(
        "Combine two sums of odd squares.",
        scope=scope,
        stages=stages(),
        cwd=HERE,
        jobs=2,
        policy=Policy(reuse={"*": {"mode": "content"}}),
    )
    restored = Science(root).open_experiment(plan.id)
    run_id = restored.run("n50")
    report = restored.report(run_id)
    reading = restored.result(run_id, node="combine", output="reading.json", metric="numerator")
    experiment = science[reading]["experiment"]
    assumption = science.assume(
        "The reported integer represents the intended midpoint numerator.",
        f"{quantity(reading)} = {readout(reading)}",
        scope=scope,
    )
    science.accept(assumption, reasoning="Assume the quadrature output has the stated meaning.")
    statement = science.hypothesis(
        "The estimate divided by 500000 differs from 1/3 by less than 0.0001.",
        f"Int.natAbs (3 * {quantity(reading)} - 500000) < 150",
        scope=scope,
    )
    proof = science.prove(
        statement, "by rw [h0, h1]; decide", using=[assumption, reading], toolchain=toolchain
    )
    require(proof["status"] == "accepted", "Lean rejected the conditional bound")
    note = science.note(
        "Lean checks the scaled integer inequality. The quadrature implementation remains an assumption.",
        about=[statement, assumption],
    )
    trace = science.trace(statement)
    require(
        all(node["worker"] in trace["records"] for node in report["nodes"].values()),
        "Expected the conclusion to trace back to all three workers",
    )
    return {
        "engine": report["engine"],
        "run": report["id"],
        "plan": plan.id,
        "experiment": experiment,
        "result": reading,
        "numerator": science[reading]["value"],
        "assumption": assumption,
        "statement": statement,
        "proof": proof["id"],
        "note": note,
        "snapshot": trace["snapshot"],
        "status": trace["objects"][statement]["status"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--toolchain", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.project, args.toolchain), indent=2))
