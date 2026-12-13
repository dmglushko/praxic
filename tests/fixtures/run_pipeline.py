"""Run a two-stage pipeline (`gen` -> `down`) against a cache in its own process.

Used by the cache tests that need a separate process: interrupts (SIGTERM / SIGKILL while a
stage runs) and several processes sharing one cache. Prints one JSON line with the branch's
stage statuses, request keys and output contents.

usage: run_pipeline.py --cache DIR --bin-dir DIR --tag TAG [--sleep S] [--lock-mode MODE]

`--bin-dir` holds the `gen_bin` and `down_bin` stage programs (copies of `stage_program.py`).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from praxic import Cache, run_experiment
from stage_defs import cli_stage


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--cache", required=True)
    p.add_argument("--bin-dir", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--sleep", type=float, default=0.0)
    p.add_argument("--lock-mode", default=None)
    a = p.parse_args()

    bin_dir = Path(a.bin_dir)
    gen, down = cli_stage(bin_dir, "gen"), cli_stage(bin_dir, "down")
    cache = Cache(a.cache, lock_mode=a.lock_mode)

    def pipe(run):
        g = run.run_stage(gen, settings={"tag": a.tag, "sleep": a.sleep})
        return {"gen": g, "down": run.run_stage(down, inputs={"inp": g}, settings={"tag": "down"})}

    report = run_experiment(pipe, cache=cache)
    branch = report.branches[0]
    print(json.dumps({
        "statuses": [s.status for s in branch.stages],
        "request_keys": [s.request_key for s in branch.stages],
        "content_ids": [s.content_ids["out"] for s in branch.stages],
        "texts": [branch.outputs[k].path.read_text() for k in ("gen", "down")],
    }), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
