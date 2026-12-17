"""Submit two identical diamonds, or one with a failed branch, in local.py --session."""

import argparse
import json
import os
import sys
from pathlib import Path

from praxic_evidence.capture import read_artifact
from praxic_evidence.dispatch import Stage, prepare
from praxic_evidence.policy import Policy
from praxic_evidence.store import Error, Store


def stage(name, program, *parents):
    return Stage(
        name,
        {
            "name": name,
            "argv": [sys.executable, "-B", "-c", program],
            "inputs": {p: {"step": p, "output": "value"} for p in parents},
            "outputs": ["value"],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", help="absolute path to the Snakemake environment's Python")
    parser.add_argument("--fail", action="store_true", help="exit 23 in the right branch")
    args = parser.parse_args()
    root = Path.cwd()
    if os.getenv("PRAXIC_SLURM_OUTPUT") != str(root) or not Path(args.python).is_absolute():
        parser.error("use local.py --session and supply an absolute Python path")

    store = Store(root)
    store.init()
    stages = [
        stage("seed", 'open("value", "w").write("7")'),
        stage("left", 'open("value", "w").write(str(2 * int(open("seed").read())))', "seed"),
        stage(
            "right",
            "raise SystemExit(23)"
            if args.fail
            else 'open("value", "w").write(str(1 + int(open("seed").read())))',
            "seed",
        ),
        stage(
            "join",
            'open("value", "w").write(str(int(open("left").read()) + int(open("right").read())))',
            "left",
            "right",
        ),
    ]
    policy = Policy(
        placement={"cpus": sorted(os.sched_getaffinity(0))},
        record=["affinity", "hostname"],
        reuse={"*": {"mode": "content", "match": ["affinity", "hostname"]}},
    )
    runs = ["failure"] if args.fail else ["cold", "warm"]
    for run in runs:
        submission = prepare(
            store, "diamond", run, stages, cwd=root, engine="snakemake", policy=policy, jobs=2
        )
        report = submission.run(python=args.python, env={"PRAXIC_SNAKEMAKE_SLURM": "fixture"})
        artifact = store.get(report["nodes"]["join"]["outputs"]["value"])
        manifest = json.loads((submission.directory / "engine/engine.json").read_bytes())
        print(
            json.dumps(
                {
                    "run": run,
                    "id": report["id"],
                    "attempt": str(submission.directory),
                    "result": int(read_artifact(store, artifact)),
                    "jobs": {k: v["slurm"]["job_id"] for k, v in manifest["nodes"].items()},
                    "hits": [k for k, v in report["nodes"].items() if v["cached"]],
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except Error as error:
        sys.exit(str(error))
