"""Serial control for testing the same graph without an external scheduler."""

import json
import subprocess
import sys
import time

from . import read_plan, slurm_bridge


def main(path):
    plan = read_plan(path)
    bridge = slurm_bridge.connect(plan)
    nodes = {}
    for node in plan.nodes:
        start = time.monotonic_ns()
        if bridge:
            result = bridge(node.id, node.argv, cwd=plan.run_dir)
        else:
            subprocess.run(node.argv, cwd=plan.run_dir, check=True)
        nodes[node.id] = {"elapsed_ns": time.monotonic_ns() - start}
        if bridge:
            nodes[node.id]["slurm"] = result
    report = {"engine": "local", "version": "1", "nodes": nodes}
    if bridge:
        report["slurm_bridge"] = slurm_bridge.MODE
        slurm_bridge.validate(plan, report)
    (plan.run_dir / "engine.json").write_text(json.dumps(report) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
