"""Run a dispatcher diamond inside examples/engines/slurm/local.py --session."""

import argparse
import json
import os
from pathlib import Path

from praxic_evidence.capture import read_artifact
from praxic_evidence.dispatch import Stage, prepare
from praxic_evidence.engines import receipts
from praxic_evidence.policy import Policy
from praxic_evidence.store import Store


def stage(name, expression, *parents):
    program = f"from pathlib import Path\nPath('value').write_text(str({expression}))"
    return Stage(
        name,
        {
            "name": name,
            "argv": ["/usr/bin/python3", "-IB", "-c", program],
            "inputs": {key: {"step": key, "output": "value"} for key in parents},
            "outputs": ["value"],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", help="absolute Python interpreter with aiida-core")
    parser.add_argument("--fail", action="store_true", help="fail the right branch before join")
    args = parser.parse_args()
    store = Store(Path.cwd())
    store.init()
    stages = [
        stage("seed", "3"),
        stage("left", "int(Path('seed').read_text()) ** 2", "seed"),
        stage("right", "1 // 0" if args.fail else "int(Path('seed').read_text()) * 11", "seed"),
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
        reuse={"*": {"mode": "content", "match": ["affinity"]}},
    )
    for run_id in ("cold", "warm"):
        submission = prepare(
            store, "diamond", run_id, stages, cwd=Path.cwd(), engine="aiida", jobs=2, policy=policy
        )
        report = submission.run(python=args.python, env={"PRAXIC_AIIDA_SLURM": "fixture"})
        edges = receipts.check(store, report, submission.directory)
        artifact = store.get(report["nodes"]["join"]["outputs"]["value"])
        result = {
            "id": report["id"],
            "directory": report["directory"],
            "edges": edges,
            "answer": int(read_artifact(store, artifact)),
            "cached": [node for node, row in report["nodes"].items() if row["cached"]],
        }
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
