"""One local reduction, an exact bound and a handoff. Run with an installed Praxic."""

import argparse
import sys
from pathlib import Path

from praxic_evidence import client as px


def example(work, toolchain):
    work.mkdir(parents=True, exist_ok=False)
    (work / "sample").write_text("7")
    (work / "reduce.py").write_text(
        "from pathlib import Path\n"
        "import json\n"
        "n = int(Path('sample').read_text())\n"
        "Path('out.json').write_text(json.dumps({'count': n}))\n"
    )
    p = px.open(work / "project", study="example")
    sample = p.capture(work / "sample", scope="batch", key="sample", origin="test fixture")
    plan = p.plan(
        "Read one integer",
        scope=sample.scope,
        cwd=work,
        stages=[
            px.Stage(
                "count",
                {
                    "name": "count",
                    "argv": [sys.executable, "-I", "-S", "reduce.py"],
                    "code": ["reduce.py"],
                    "inputs": {"sample": sample},
                    "outputs": ["out.json"],
                },
            )
        ],
    )
    preview = plan.preview()
    if preview.blockers:
        raise RuntimeError(preview.blockers)
    run = plan.run("first")
    output = run.file("count", "out.json")
    chosen = p.select(output, case="one", fields={"n": px.decimal("/count", unit="items")})
    reading = chosen["n"]
    check = p.verify(reading, snapshot=p.snapshot(), require_support=True)
    print("Reading", reading.id, check.value)
    print("Submission", run.launch.submission, run.launch.fresh_timings_ns)
    print("Run", run.id, output.provenance().workflow.reuse)
    print("Selection", chosen.id)
    change = px.Retraction(root=sample, reason="Sensor calibration questioned")
    (effect,) = p.preview_change(change, snapshot=p.snapshot()).stage_effects
    print("Affected stages", effect.stages.count.path)
    if toolchain is None:
        return
    target = p.state("Count below eight", f"{px.readout(reading)} < 8", scope=output.scope)
    sources = work / "Proof"
    p.lean.export(sources, names={"count": reading}, targets={"bound": target})
    (sources / "Check.lean").write_text(
        "import Praxic\nopen Praxic\n"
        "theorem small : bound := by\n"
        "  rw [bound_spec, count_eq]\n"
        "  decide\n"
    )
    checked = p.lean.import_project(sources, toolchain=toolchain, targets={"small": target})
    proof = checked.proofs["small"]
    pin = p.snapshot()
    p.pack(target, work / "copy", snapshot=pin)
    recipient = px.open(work / "copy")
    result = recipient.verify(
        target.id,
        snapshot=pin,
        require_support=True,
        handoff=True,
        toolchain=toolchain,
        include="paths",
    )
    print("Statement", target.id, result.support)
    print("Proof", proof.id)
    print("Snapshot", pin)
    print("Arguments at risk", p.preview_change(change, snapshot=pin).lost_arguments)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="A new directory")
    parser.add_argument("--toolchain", type=Path, help="Trusted Lean 4.37.0 toolchain")
    args = parser.parse_args()
    example(args.work.resolve(), args.toolchain)
