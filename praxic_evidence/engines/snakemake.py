"""Submit one trusted command graph to the local Snakemake executor."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

from . import Plan, read_plan


def _receipt(name: str) -> str:
    return f"receipts/{name}.json"


def _snakefile(plan: Plan) -> str:
    # Only IDs validated by read_plan enter the source. Keep argv in memory.
    parents = {dep for node in plan.nodes for dep in node.deps}
    targets = [_receipt(node.id) for node in plan.nodes if node.id not in parents]
    rules = [
        "from praxic_evidence.engines.snakemake import _run_worker\n",
        f"rule all:\n    input: {targets!r}\n",
    ]
    for node in plan.nodes:
        rules.append(
            f"rule praxic_{node.id}:\n"
            f"    input: {[_receipt(dep) for dep in node.deps]!r}\n"
            f"    output: {_receipt(node.id)!r}\n"
            "    run:\n"
            f"        _run_worker(config['argv'][{node.id!r}], rule, jobid, input, output[0])\n"
        )
    return "\n".join(rules)


def _argv_hash(argv: tuple[str, ...]) -> str:
    data = json.dumps(argv, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _run_worker(argv, rule, jobid, inputs, output) -> None:
    """Run inside a native rule and write its receipt only on success."""
    checksums = {str(path): hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in inputs}
    try:
        status = subprocess.run(argv, check=False).returncode
    except OSError as error:
        raise RuntimeError(f"{rule} could not start the worker ({error.strerror})") from None
    if status:
        # CalledProcessError would expose the entire command in the engine log.
        raise RuntimeError(f"{rule} worker exited with status {status}")
    receipt = {
        "rule": rule,
        "jobid": jobid,
        "argv_sha256": _argv_hash(argv),
        "inputs": checksums,
        "returncode": status,
    }
    Path(output).write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")


def _collect(plan: Plan) -> dict:
    """Check each output against the plan and the recorded hashes of its parents."""
    nodes = {}
    jobs = set()
    for node in plan.nodes:
        path = _receipt(node.id)
        data = (plan.run_dir / path).read_bytes()
        receipt = json.loads(data)
        jobid = receipt["jobid"]
        if (
            type(jobid) is not int
            or jobid < 0
            or jobid in jobs
            or receipt["rule"] != f"praxic_{node.id}"
            or receipt["argv_sha256"] != _argv_hash(node.argv)
            or type(receipt["returncode"]) is not int
            or receipt["returncode"] != 0
            or receipt["inputs"] != {_receipt(dep): nodes[dep]["sha256"] for dep in node.deps}
        ):
            raise ValueError(f"Invalid Snakemake receipt for {node.id}")
        jobs.add(jobid)
        nodes[node.id] = {
            "rule": receipt["rule"],
            "jobid": jobid,
            "receipt": path,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    return nodes


def _submit(plan: Plan) -> None:
    import snakemake
    from snakemake.api import SnakemakeApi
    from snakemake.common import set_env
    from snakemake.exceptions import WorkflowError
    from snakemake.scheduling.greedy import SchedulerSettings
    from snakemake.settings.enums import Quietness
    from snakemake.settings.types import (
        ConfigSettings,
        DAGSettings,
        ExecutionSettings,
        OutputSettings,
        ResourceSettings,
        SchedulingSettings,
    )

    manifest = plan.run_dir / "engine.json"
    manifest.unlink(missing_ok=True)
    snakefile = plan.run_dir / "Snakefile"
    snakefile.write_text(_snakefile(plan), encoding="utf-8")
    commands = {node.id: node.argv for node in plan.nodes}
    with SnakemakeApi(OutputSettings(quiet={Quietness.PROGRESS}, nocolor=True)) as api:
        # Scope the source cache to this submission. Restore the original
        # environment before Snakemake starts any worker subprocess.
        with set_env(XDG_CACHE_HOME=str(plan.run_dir / ".snakemake" / "cache")):
            workflow = api.workflow(
                snakefile=snakefile,
                workdir=plan.run_dir,
                resource_settings=ResourceSettings(cores=plan.jobs),
                config_settings=ConfigSettings(config={"argv": commands}),
            )
            dag = workflow.dag(DAGSettings(forceall=True))
        try:
            dag.execute_workflow(
                executor="local",
                execution_settings=ExecutionSettings(use_threads=True, retries=0),
                scheduling_settings=SchedulingSettings(scheduler="greedy"),
                scheduler_settings=SchedulerSettings(),
            )
        except WorkflowError as error:
            # The native logger already reported the failing rule and worker.
            raise SystemExit(str(error)) from None
        logs = [os.path.relpath(path, plan.run_dir) for path in api.logger_manager.get_logfile()]

    record = {
        "engine": "snakemake",
        "version": snakemake.__version__,
        "logs": logs,
        "nodes": _collect(plan),
    }
    temporary = manifest.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    temporary.replace(manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    _submit(read_plan(args.plan))


if __name__ == "__main__":
    main()
