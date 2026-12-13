"""Experiment script for the pool tests (`experiment_main` command line).

Two meshes, each shared by two solvers; the `b`/`y` result opens a further choice that depends on
a stage output, so the workers find two more branches while running. The stage program lives in
`$PRAXIC_TEST_BIN_DIR/work_bin`.
"""

from __future__ import annotations

import os
from pathlib import Path

from praxic import compare, experiment_main
from stage_defs import cli_stage

work = cli_stage(Path(os.environ["PRAXIC_TEST_BIN_DIR"]), "work")


def pipe(run):
    m = compare("mesh", ["a", "b"])
    mesh = run.run_stage(work, settings={"tag": m, "sleep": 0.3})
    s = compare("solver", ["x", "y"])
    out = run.run_stage(work, inputs={"inp": mesh}, settings={"tag": m + s, "sleep": 0.2})
    if out.path.read_text().endswith(">by"):
        late = compare("late", ["p", "q"])
        out = run.run_stage(work, inputs={"inp": out}, settings={"tag": "by" + late, "sleep": 0.1})
    return {"out": out}


if __name__ == "__main__":
    raise SystemExit(experiment_main(pipe))
