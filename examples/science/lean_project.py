"""Run an experiment, use its observation in ordinary Lean and review the resulting graph."""

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from examples.science.workflow import stages
from praxic_evidence.records import require
from praxic_evidence.science import Science, quantity


def run(root, toolchain):
    root.mkdir(parents=True, exist_ok=False)
    g = Science(root, study="midpoint")
    scope = "Midpoint rule on x² over [0,1], 50 equal subintervals"
    plan = g.plan("Sum odd squares", scope=scope, stages=stages(), cwd=HERE, jobs=2)
    run_id = plan.run("n50")
    reading = plan.result(run_id, node="combine", output="reading.json", metric="numerator")
    goal = g.hypothesis(
        "The midpoint estimate is within 0.0001 of one third.",
        f"Int.natAbs (3 * {quantity(reading)} - 500000) < 150",
        scope=scope,
    )

    project = shutil.copytree(HERE / "lean", root / "research")
    g.export_lean(project, {"numerator": reading, "accurate": goal})
    imported = g.import_lean(
        project,
        toolchain=toolchain,
        reasoning={"Midpoint.bound": "Transfer the computed error using the interpretation."},
    )
    require(imported["statements"]["Midpoint.bound"] == goal, "The original target changed")
    assumption = imported["assumptions"]["Midpoint.interpretation"]
    downstream = imported["statements"]["Midpoint.usable"]
    before = g.status(downstream)
    require(before["deduction"] == "verified" and not before["usable"], "Unexpected support")

    reference = g.reference(
        "Midpoint implementation",
        locator="The two partial sums and their reduction",
        source=HERE / "midpoints.py",
        scope=scope,
    )
    support = g.support(
        assumption,
        evidence=[reference],
        reasoning="For n = 50 the odd-square sum is the numerator with denominator 500000.",
    )
    note = g.note(
        "The interpretation of the program output is a scientific judgement.",
        about=[goal, assumption],
    )
    trace = g.trace(downstream)
    workers = [node["worker"] for node in plan.report(run_id)["nodes"].values()]
    require(
        {*workers, plan.id, run_id, reading, reference, assumption, goal} <= set(trace["records"]),
        "Incomplete path to the recorded experiment",
    )
    preview = g.what_if(reference)
    require(
        {c["id"] for c in preview["conclusions"] if c["outcome"] == "lost"} == {goal, downstream},
        "Unexpected effect of the withdrawal",
    )
    return {
        "plan": plan.id,
        "run": run_id,
        "workers": workers,
        "reading": reading,
        "value": g[reading]["value"],
        "statement": goal,
        "downstream": downstream,
        "assumption": assumption,
        "reference": reference,
        "support": support,
        "note": note,
        "proof": imported["proofs"]["Midpoint.bound"],
        "justification": imported["justifications"]["Midpoint.bound"],
        "before_acceptance": before["status"],
        "status": g.status(downstream)["status"],
        "lost_if_reference_withdrawn": [c["id"] for c in preview["conclusions"]],
        "snapshot": trace["snapshot"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--toolchain", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.project, args.toolchain), indent=2))
