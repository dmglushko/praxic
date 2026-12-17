"""Run a dispatcher diamond twice inside local.py --session, one batch job per node."""

import argparse
import json
import os
import sys
from pathlib import Path

from praxic_evidence.dispatch import Stage, prepare
from praxic_evidence.engines import receipts
from praxic_evidence.policy import Policy
from praxic_evidence.store import Error, Store


def stage(name, expression, *parents):
    program = f"from pathlib import Path\nPath('answer').write_text(str({expression}))"
    return Stage(
        name,
        {
            "name": name,
            "argv": [sys.executable, "-B", "-c", program],
            "inputs": {key: {"step": key, "output": "answer"} for key in parents},
            "outputs": ["answer"],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fail", action="store_true", help="fail one branch before the join")
    args = parser.parse_args()
    root = Path.cwd()
    if str(root) != os.environ.get("PRAXIC_SLURM_OUTPUT"):
        parser.error("run inside local.py --session")
    store = Store(root)
    store.init()
    stages = [
        stage("seed", "7"),
        stage("left", "int(Path('seed').read_text()) * 4", "seed"),
        stage("right", "1 // 0" if args.fail else "int(Path('seed').read_text()) * 2", "seed"),
        stage(
            "join",
            "int(Path('left').read_text()) + int(Path('right').read_text())",
            "left",
            "right",
        ),
    ]
    policy = Policy(
        placement={"cpus": sorted(os.sched_getaffinity(0))},
        record=["affinity", "hostname"],
        reuse={"*": {"mode": "content", "match": ["affinity", "hostname"]}},
    )
    for run_id in ["failure"] if args.fail else ["cold", "warm"]:
        submission = prepare(
            store, "diamond", run_id, stages, cwd=root, engine="nextflow", policy=policy, jobs=2
        )
        report = submission.run(python=sys.executable, env={"PRAXIC_NEXTFLOW_SLURM": "fixture"})
        artifact = store.get(report["nodes"]["join"]["outputs"]["answer"])
        print(
            json.dumps(
                {
                    "run": report["id"],
                    "directory": report["directory"],
                    "edges": receipts.check(store, report, submission.directory),
                    "answer": int(store.blob(artifact["blob"])),
                    "cache_hits": sum(row["cached"] for row in report["nodes"].values()),
                }
            )
        )


if __name__ == "__main__":
    try:
        main()
    except Error as error:
        sys.exit(str(error))
