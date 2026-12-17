"""Run a dispatcher diamond twice, or fail its source, inside local.py --session."""

import argparse
import json
import os
import sys
from pathlib import Path

from praxic_evidence.capture import read_artifact
from praxic_evidence.dispatch import Stage, prepare
from praxic_evidence.engines import read_plan, receipts, slurm_bridge
from praxic_evidence.policy import Policy
from praxic_evidence.records import require
from praxic_evidence.store import Store


def stage(name, expression, *deps):
    code = (
        "import sys\nfrom pathlib import Path\n"
        "def read(key): return int(Path(key).read_text())\n"
        f"Path('value').write_text(str({expression}))"
    )
    return Stage(
        name,
        {
            "name": name,
            "argv": [sys.executable, "-IB", "-c", code],
            "inputs": {key: {"step": key, "output": "value"} for key in deps},
            "outputs": ["value"],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=("local", "redun", "poisson"))
    parser.add_argument("--python", default=sys.executable, help="manager interpreter")
    parser.add_argument("--fail", action="store_true", help="expect a nonzero manager exit")
    args = parser.parse_args()
    root = Path(os.environ["PRAXIC_SLURM_OUTPUT"]) / args.engine
    root.mkdir()
    store = Store(root)
    store.init()
    stages = [
        stage("source", "sys.exit(17)" if args.fail else "10"),
        stage("left", "read('source') + 2", "source"),
        stage("right", "read('source') * 3", "source"),
        stage("join", "read('left') + read('right')", "left", "right"),
    ]
    policy = Policy(
        placement={"cpus": sorted(os.sched_getaffinity(0))},
        record=["affinity", "hostname"],
        reuse={"*": {"mode": "content"}},
    )
    runs = ["failure"] if args.fail else ["fresh", "reuse"]
    for label in runs:
        submission = prepare(
            store, "diamond", label, stages, cwd=root, engine=args.engine, policy=policy, jobs=2
        )
        report = submission.run(python=args.python, env={"PRAXIC_SLURM_BRIDGE": slurm_bridge.MODE})
        nodes = report["nodes"]
        native = json.loads(store.blob(store.get(report["id"])["native"]))
        slurm_bridge.validate(
            read_plan(submission.plan),
            native,
            folder=submission.directory / "engine",
            allocations={name: row["allocation"] for name, row in nodes.items()},
        )
        edges = receipts.check(store, report, submission.directory)
        answer = read_artifact(store, store.get(nodes["join"]["outputs"]["value"]))
        hits = sum(row["cached"] for row in nodes.values())
        require(answer == b"42" and edges == 4, "Unexpected diamond result")
        require(hits == (4 if label == "reuse" else 0), "Unexpected reuse")
        jobs = {k: v["slurm"]["job_id"] for k, v in native["nodes"].items()}
        result = {
            "run": report["id"],
            "jobs": jobs,
            "hits": hits,
            "answer": int(answer),
            "edges": edges,
        }
        print(json.dumps(result))


if __name__ == "__main__":
    main()
