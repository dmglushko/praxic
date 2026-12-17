"""Submit a trusted command graph to a run-local redun scheduler."""

import argparse
import hashlib
import json
import sqlite3
import subprocess
from contextlib import chdir, closing
from pathlib import Path

from . import Plan, read_plan, slurm_bridge


def _run(plan: Plan) -> dict:
    bridge = slurm_bridge.connect(plan)
    import redun
    from redun.backends.db import Execution
    from redun.config import Config
    from redun.task import CacheScope, scheduler_task

    config = Config(
        {
            "backend": {"db_uri": "sqlite:///redun.db"},
            "executors.default": {"type": "local", "mode": "thread", "max_workers": plan.jobs},
        }
    )
    with Path("redun.ini").open("x", encoding="utf-8") as handle:
        config.parser.write(handle)
    # Redun commits many small provenance records per job.
    with closing(sqlite3.connect("redun.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
    scheduler = redun.Scheduler(config=config)
    scheduler.load()

    # Local threads can look up the original argv without serializing it into
    # redun logs, call arguments or cached values.
    commands = {node.id: node.argv for node in plan.nodes}
    digests = {
        key: hashlib.sha256(json.dumps(argv).encode()).hexdigest() for key, argv in commands.items()
    }

    @redun.task(namespace="praxic", cache_scope=CacheScope.NONE)
    def worker(node_id: str, argv_sha256: str, parents: tuple[str, ...]) -> str:
        if bridge:
            result = bridge(node_id, commands[node_id], cwd=plan.run_dir)
            return redun.apply_tags(node_id, job_tags=[(slurm_bridge.TAG, result)])
        try:
            code = subprocess.run(commands[node_id], check=False).returncode
        except OSError as exc:
            raise RuntimeError(f"Could not launch {node_id} ({exc.strerror})") from None
        if code:
            raise RuntimeError(f"Worker {node_id} returned {code}")
        return node_id

    # Keep one expression per argument while redun hashes the graph. A list of
    # nested expressions would serialize shared subgraphs once per path. Group
    # the resolved IDs into one named argument for redun's logs and lineage.
    @scheduler_task(namespace="praxic")
    def dependencies(scheduler, parent_job, _expr, *parents):
        return scheduler.evaluate(parents, parent_job=parent_job)

    # All references to a node share its expression. The ID distinguishes
    # deliberate replicas, even when both the command and parents are identical.
    expressions = {}
    for node in plan.nodes:
        parents = dependencies(*(expressions[dep] for dep in node.deps))
        expressions[node.id] = worker(node.id, digests[node.id], parents)

    # Submit the whole graph together without storing it as a nested task result.
    @scheduler_task(namespace="praxic")
    def graph(scheduler, parent_job, _expr):
        return scheduler.evaluate(expressions, parent_job=parent_job)

    try:
        scheduler.run(graph())
    except RuntimeError as exc:
        # Redun has already logged the failing job and its task traceback.
        raise SystemExit(str(exc)) from None

    with scheduler.backend.with_session() as session:
        execution = session.query(Execution).one()
        workers = [job for job in execution.jobs if job.task_hash == worker.hash]
        if len(workers) != len(plan.nodes) or any(job.cached for job in workers):
            raise RuntimeError("Expected one fresh redun worker job per node")
        jobs = {job.call_hash: job for job in workers}
        nodes = {}
        for node in plan.nodes:
            job = jobs[expressions[node.id].call_hash]
            nodes[node.id] = {
                "job_id": job.id,
                "call_hash": job.call_hash,
                "argv_sha256": digests[node.id],
                "cached": job.cached,
                "deps": node.deps,
                "start_time": job.start_time.isoformat(),
                "end_time": job.end_time.isoformat(),
            }
            if bridge:
                (result,) = [t.value for t in job.tags if t.key == slurm_bridge.TAG]
                nodes[node.id]["slurm"] = result
        report = {
            "engine": "redun",
            "version": redun.__version__,
            "execution_id": execution.id,
            "database": "redun.db",
            "jobs": plan.jobs,
            "nodes": nodes,
        }
        if bridge:
            report["slurm_bridge"] = slurm_bridge.MODE
            slurm_bridge.validate(plan, report)
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    plan = read_plan(parser.parse_args().plan)
    with chdir(plan.run_dir):
        report = _run(plan)
        Path("engine.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
