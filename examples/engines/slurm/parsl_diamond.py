"""Submit a diamond twice in a local.py --session, or fail one branch."""

import argparse
import json
import os
import sys
from pathlib import Path

from praxic_evidence.dispatch import Stage, prepare
from praxic_evidence.policy import Policy
from praxic_evidence.store import Error, Store


def stage(name, expression, *parents):
    program = (
        "import sys\nfrom pathlib import Path\n"
        "def read(key): return int(Path(key).read_text())\n"
        f"Path('out').write_text(str({expression}))"
    )
    return Stage(
        name,
        {
            "name": name,
            "argv": [sys.executable, "-B", "-c", program],
            "inputs": {p: {"step": p, "output": "out"} for p in parents},
            "outputs": ["out"],
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", type=Path, help="absolute Parsl interpreter")
    parser.add_argument("--fail", action="store_true", help="exit 17 in the left branch")
    args = parser.parse_args()
    if not args.python.is_absolute() or os.getenv("PRAXIC_SLURM_OUTPUT") != str(Path.cwd()):
        parser.error("use local.py --session and an absolute Parsl interpreter")

    stages = [
        stage("seed", "7"),
        stage("left", "sys.exit(17)" if args.fail else "2 * read('seed')", "seed"),
        stage("right", "3 * read('seed')", "seed"),
        stage("join", "read('left') + read('right')", "left", "right"),
    ]
    policy = Policy(
        placement={"cpus": sorted(os.sched_getaffinity(0))},
        record=["affinity", "hostname"],
        reuse={} if args.fail else {"*": {"mode": "content", "match": ["affinity"]}},
    )
    store = Store(Path.cwd())
    store.init()
    for key in ["bad"] if args.fail else ["cold", "warm"]:
        submission = prepare(
            store, "diamond", key, stages, cwd=Path.cwd(), engine="parsl", policy=policy, jobs=1
        )
        try:
            report = submission.run(python=args.python, env={"PRAXIC_PARSL_SLURM": "fixture"})
        except Error as error:
            sys.exit(str(error))
        run = store.get(report["id"])
        native = json.loads(store.blob(run["native"]))
        artifact = store.get(report["nodes"]["join"]["outputs"]["out"])
        print(
            json.dumps(
                {
                    "run": report["id"],
                    "directory": report["directory"],
                    "allocation": native["slurm"],
                    "result": int(store.blob(artifact["blob"])),
                    "cache_hits": sum(row["cached"] for row in report["nodes"].values()),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
