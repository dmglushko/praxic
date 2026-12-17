"""Submit a trusted graph to Snakemake locally or in the opt-in Slurm fixture."""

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


def _snakefile(plan: Plan, *, delegated=False) -> str:
    # Keep argv out of the Snakefile, spawned Snakemake commands and logs.
    parents = {dep for node in plan.nodes for dep in node.deps}
    targets = [_receipt(node.id) for node in plan.nodes if node.id not in parents]
    header = "from praxic_evidence.engines.snakemake import _run_worker\n"
    if delegated:
        header = (
            "from praxic_evidence.engines.snakemake_slurm import run_rule as _run_worker, save_ids\n"
            "onstart:\n    save_ids(workflow.dag.jobs)\n"
        )
    rules = [header, f"rule all:\n    input: {targets!r}\n"]
    for node in plan.nodes:
        command = repr(_argv_hash(node.argv)) if delegated else f"config['argv'][{node.id!r}]"
        rules.append(
            f"rule praxic_{node.id}:\n"
            f"    input: {[_receipt(dep) for dep in node.deps]!r}\n"
            f"    output: {_receipt(node.id)!r}\n"
            "    run:\n"
            f"        _run_worker({command}, rule, jobid, input, output[0])\n"
        )
    return "\n".join(rules)


def _argv_hash(argv: tuple[str, ...]) -> str:
    data = json.dumps(argv, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _run_worker(argv, rule, jobid, inputs, output, *, slurm=None, env=None) -> None:
    """Run inside a native rule and write its receipt only on success."""
    checksums = {str(path): hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in inputs}
    try:
        status = subprocess.run(argv, check=False, env=env).returncode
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
    if slurm is not None:
        receipt["slurm"] = slurm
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


def _submit(plan: Plan, *, slurm_plan: Path | None = None) -> None:
    if slurm_plan is not None:
        # Even importing the optional plugin can probe the local Slurm client.
        from . import snakemake_slurm

        snakemake_slurm.require_fixture(slurm_plan)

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
    snakefile.write_text(_snakefile(plan, delegated=slurm_plan is not None), encoding="utf-8")
    if slurm_plan is not None:
        resources, executor = snakemake_slurm.settings(plan.jobs)
        config = ConfigSettings()
    else:
        resources, executor = ResourceSettings(cores=plan.jobs), {"executor": "local"}
        config = ConfigSettings(config={"argv": {node.id: node.argv for node in plan.nodes}})
    with SnakemakeApi(OutputSettings(quiet={Quietness.PROGRESS}, nocolor=True)) as api:
        # Scope the source cache to this submission. Restore the original
        # environment before Snakemake starts any worker subprocess.
        with set_env(XDG_CACHE_HOME=str(plan.run_dir / ".snakemake" / "cache")):
            workflow = api.workflow(
                snakefile=snakefile,
                workdir=plan.run_dir,
                resource_settings=resources,
                config_settings=config,
            )
            dag = workflow.dag(DAGSettings(forceall=True))
        try:
            dag.execute_workflow(
                **executor,
                execution_settings=ExecutionSettings(use_threads=True, retries=0),
                scheduling_settings=SchedulingSettings(scheduler="greedy"),
                scheduler_settings=SchedulerSettings(),
            )
        except WorkflowError as error:
            # The native logger already reported the failing rule and worker.
            raise SystemExit(str(error)) from None
        finally:
            logs = [
                os.path.relpath(path, plan.run_dir) for path in api.logger_manager.get_logfile()
            ]
            if slurm_plan is not None:
                snakemake_slurm.snapshot(plan.run_dir, logs)

    record = {
        "engine": "snakemake",
        "version": snakemake.__version__,
        "logs": logs,
        "nodes": _collect(plan),
    }
    if slurm_plan is not None:
        snakemake_slurm.add_evidence(plan, record)
    temporary = manifest.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    temporary.replace(manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    slurm_plan = args.plan if "PRAXIC_SNAKEMAKE_SLURM" in os.environ else None
    _submit(read_plan(args.plan), slurm_plan=slurm_plan)


if __name__ == "__main__":
    main()
