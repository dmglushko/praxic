"""Praxic's serial runner: each node runs after its dependencies, one at a time."""

import json
import subprocess
import sys
import time

from . import read_plan


def main(path):
    plan = read_plan(path)
    nodes = {}
    for node in plan.nodes:
        start = time.monotonic_ns()
        subprocess.run(node.argv, cwd=plan.run_dir, check=True)
        nodes[node.id] = {"elapsed_ns": time.monotonic_ns() - start}
    report = {"engine": "local", "version": "1", "nodes": nodes}
    (plan.run_dir / "engine.json").write_text(json.dumps(report) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
