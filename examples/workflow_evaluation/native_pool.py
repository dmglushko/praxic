"""Prepare and independently check a native pool trial on one Linux host.

The trial can run under real Slurm allocations. This tool neither submits
jobs nor publishes evidence. The fixed interval verifier needs one clock.
"""

import argparse
import json
import shutil
from dataclasses import asdict
from pathlib import Path

from praxic_evidence.pool import Pool, Task, WorkerClass

from . import graphs, native, suite


def make(root, *, probes, jobs, delay, walltime, rounds):
    if min(probes, jobs, rounds) <= 0 or delay < 0 or walltime <= 1:
        raise ValueError("Invalid trial size, delay or budget")
    root.mkdir(mode=0o700, parents=True)
    graphs.install_payload(root)
    shutil.copyfile(native._EXPAND, root / "expand.py")
    graph, _, _ = suite.dynamic_oracle(probes)
    seeds = [Task("mesh", native._step("mesh", (), delay), repeatable=True)]
    for i in range(probes):
        name = f"probe{i}"
        seeds.append(Task(name, native._step(name, ("mesh",), delay), repeatable=True, expand=True))
    plan = {
        "run_id": "dynamic",
        "allocation_limit": jobs,
        "max_allocations": jobs * rounds,
        "classes": [asdict(WorkerClass("cpu", 1, 256, walltime=walltime))],
        "tasks": [asdict(task) for task in seeds],
        "expand": "expand.py",
    }
    (root / "plan.json").write_text(json.dumps(plan, indent=2))
    (root / "expected.json").write_text(json.dumps(list(graph)))
    parameters = {"probes": probes, "jobs": jobs, "delay": delay}
    (root / "parameters.json").write_text(json.dumps(parameters))
    return {**parameters, "expected": len(graph), "directory": str(root)}


def check(root):
    options = json.loads((root / "parameters.json").read_text())
    graph, expected, leaves = suite.dynamic_oracle(options["probes"])
    before = graphs.read_journal(root / "events")
    pool = Pool(root / "queue")
    result = pool.collect(expected=graph)
    if result["status"] != "succeeded" or not result["complete"]:
        raise ValueError("Expected a complete successful run")
    if result["slurm"]["outstanding"]:
        raise ValueError("Confirm the Slurm results with pool sync")
    if len({w["boot_id"] for w in result["workers"].values()}) != 1:
        raise ValueError("The fixed payload interval verifier needs a single host clock")
    outputs = {k: pool.blob(row["outputs"]["out"]) for k, row in result["tasks"].items()}
    if expected != outputs:
        raise ValueError("Payload output mismatch")
    if graphs.read_journal(root / "events") != before:
        raise ValueError("Journal changed during collection")
    measurements = suite.verify_dynamic(
        outputs={k: outputs[k] for k in leaves}, events=before, **options
    )
    return {
        **measurements,
        "peak_allocations": result["peak_allocations"],
        "workers": len(result["workers"]),
        "zero_work": result["zero_work"],
        "failed_jobs": result["slurm"]["failed"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    setup = commands.add_parser("make", help="Write the plan in a new directory")
    setup.add_argument("root", type=Path)
    setup.add_argument("--probes", type=int, default=16)
    setup.add_argument("--jobs", type=int, default=8)
    setup.add_argument("--delay", type=int, default=900, help="milliseconds")
    setup.add_argument("--walltime", type=int, default=180, help="seconds")
    setup.add_argument("--rounds", type=int, default=4)
    commands.add_parser("check", help="Verify successful launches and bytes").add_argument(
        "root", type=Path
    )
    args = vars(parser.parse_args())
    command = make if args.pop("action") == "make" else check
    args["root"] = args["root"].resolve()
    print(json.dumps(command(**args), indent=2))


if __name__ == "__main__":
    main()
