"""Does a heated rod stay below its temperature limit?

Run ``python3 study.py DIRECTORY``. Running it again repeats nothing, because
declaring the same thing twice changes nothing and results are reused.
"""

import json
import os
import shutil
import sys
from pathlib import Path

import praxic

HERE = Path(__file__).resolve().parent
ME = "example author"


def prepare(directory):
    """Copy the programs, so that you can edit them without touching the example."""
    directory = Path(directory)
    for source in [*HERE.glob("*.py"), *HERE.glob("proof/*.lean")]:
        target = directory / source.relative_to(HERE)
        if source.name != "study.py" and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    return praxic.open_study(directory, create=True)


def compute(s):
    for program in ("solver.py", "residual.py", "compare.py", "converge.py"):
        s.file(program)
    s.value("rod", {"length": 1.0, "conductivity": 40.0, "heat": 60000.0, "heater": 0.3,
                    "width": 0.1, "ends": 20.0}, about="SI units and °C")
    s.value("limit", 80, about="°C, from the data sheet")

    s.template("solve", "python3 {code:path} {rod:path} {panels:value} {threads:value} {solution} {timing}",
               inputs={"rod": "rod.json"},
               outputs={"solution": "solution.json", "timing": "timing.json"},
               resources={"cores": "threads", "seconds": 600})
    s.template("residual", "python3 {code:path} {rod:path} {solution:path} {report}",
               inputs={"rod": "rod.json"}, outputs={"report": "report.json"})
    s.template("compare", "python3 {code:path} {a:path} {b:path} {report}",
               inputs={"a": "a.json", "b": "b.json"}, outputs={"report": "report.json"})
    s.template("converge", "python3 {code:path} {rod:path} {coarse:path} {medium:path} {fine:path} {report}",
               inputs={"rod": "rod.json", "coarse": "coarse.json", "medium": "medium.json",
                       "fine": "fine.json"}, outputs={"report": "report.json"})

    def solve(panels, threads):
        name = f"solve-{panels}-t{threads}"
        s.use("solve", name=name,
              inputs={"code": "solver.py", "rod": "rod", "panels": panels, "threads": threads},
              outputs={"solution": f"solution-{panels}-t{threads}"})

    # Two claims about the solver, each judged from a small case.
    solve(40, 1)
    solve(40, 4)
    s.use("compare", name="compare-threads",
          inputs={"code": "compare.py", "a": "solution-40-t1", "b": "solution-40-t4"},
          outputs={"report": "thread-difference"})
    s.use("residual", name="check-residual",
          inputs={"code": "residual.py", "rod": "rod", "solution": "solution-40-t1"},
          outputs={"report": "residual-40"})
    s.run("thread-difference", "residual-40")
    s.judge("threads-irrelevant", "The number of threads does not matter to the solution",
            evidence=["thread-difference"], who=ME,
            reasoning="Only rounding differs, far below the accuracy we need")
    s.judge("solver-correct", "solver.py solves the discrete equations",
            evidence=["residual-40"], who=ME,
            reasoning="The equations hold almost to machine precision when we put the solution back")
    s.cover("threads-irrelevant", "threads", template="solve", outputs=["solution"], ignore=True)
    s.cover("solver-correct", "code", template="solve", outputs=["solution"])

    # The real calculation.
    for panels in (80, 160):
        solve(panels, 4)
    # Nothing runs for this one. Its solution is reused, thanks to the first claim.
    s.use("solve", name="solve-160-t8", outputs={"solution": "solution-160-t8"},
          inputs={"code": "solver.py", "rod": "rod", "panels": 160, "threads": 8})
    s.use("converge", name="converge",
          inputs={"code": "converge.py", "rod": "rod", "coarse": "solution-40-t1",
                  "medium": "solution-80-t4", "fine": "solution-160-t4"},
          outputs={"report": "convergence"})
    return s.run("convergence", "solution-160-t8")


def conclude(s):
    s.judge("mesh-error", "The exact peak is at most twice the estimated error above the computed one",
            lean="exactPeak ≤ peak + 2 * error", evidence=["convergence"], who=ME,
            reasoning="The observed order is close to 2, as the method promises, so the estimate holds")
    s.claim("model-holds", "The real rod is never hotter than the heat equation says",
            lean="realPeak ≤ exactPeak")
    s.claim("safe", "The rod stays below its limit", lean="realPeak < limit")
    s.lean_export("proof", {
        "peak": "convergence:/peak", "error": "convergence:/error", "limit": "limit",
        "mesh_error": "mesh-error", "model_holds": "model-holds", "safe": "safe",
    }, imports=["Model"])
    return s.lean_check("proof")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    with prepare(sys.argv[1]) as study:
        print(json.dumps(compute(study), indent=2))
        print(study.read("convergence").decode())
        if "PRAXIC_LEAN" in os.environ or shutil.which("lean"):
            print(json.dumps(conclude(study), indent=2))
        else:
            print("Install Lean or set PRAXIC_LEAN to see the proof")
