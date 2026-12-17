"""Read-only checks for historical Parsl HTEX receipts from the local Slurm fixture.

Praxic no longer runs Parsl. Saved receipts and their raw controller and
worker logs are still checked offline, without Parsl or Slurm.
"""

import json
import re
from pathlib import Path

from ..records import nonempty, require
from ..store import canonical, digest

_VERSION = "25.11.4"


def _marker(argv, worker):
    # Bind the actual argv to this HTEX task without logging the command.
    sha = digest(json.dumps(argv, separators=(",", ":")).encode())
    return f"Praxic worker {sha} {canonical(worker).decode()}"


def _summary(raw, block_id):
    response = json.loads(raw)
    require(not response["errors"] and len(response["jobs"]) == 1, "Expected one Slurm job")
    job = response["jobs"][0]
    require(
        job["batch_flag"] is True
        and job["restart_cnt"] == 0
        and job["step_id"]["job_id"]["number"] == job["job_id"]
        and Path(job["command"]).name == job["name"]
        and job["submit_line"] == f"sbatch {job['command']}",
        "Expected an unrequeued Parsl batch job",
    )
    return {
        "block_id": block_id,
        "version": response["meta"]["slurm"]["release"],
        "sluid": job["step_id"]["sluid"],
        "cpus": job["cpus"]["number"],
        "signal": job["exit_code"]["signal"]["id"]["number"],
        **{
            k: job[k] for k in ("job_id", "name", "cluster", "batch_host", "partition", "job_state")
        },
    }


def sources(native):
    """Check the portable allocation and derive the only permitted raw source paths."""
    tasks = list(native["nodes"].values())
    if native.get("executor") != "htex":
        require(
            "slurm" not in native
            and all("worker" not in t and "executor_id" not in t for t in tasks),
            "Unexpected Slurm evidence on a local Parsl run",
        )
        return []
    job = native.get("slurm")
    require(
        tasks
        and isinstance(job, dict)
        and type(job.get("job_id")) is int
        and job["job_id"] > 0
        and nonempty(job.get("sluid"))
        and nonempty(job.get("name"))
        and job["name"].startswith("parsl.htex.block-0.")
        and job.get("version") == _VERSION
        and job.get("cluster") == job.get("batch_host") == "praxic"
        and job.get("block_id") == "0"
        and job.get("partition") == "local"
        and job.get("job_state") == ["CANCELLED"]
        and job.get("signal") == 15
        and type(job.get("cpus")) is int
        and job["cpus"] == 1
        and type(native.get("jobs")) is int
        and native["jobs"] == 1,
        "Invalid Parsl Slurm allocation",
    )
    worker = tasks[0].get("worker")
    require(isinstance(worker, dict), "Missing Parsl worker placement")
    pool = worker.get("pool_id")
    cpus = worker.get("affinity")
    require(
        isinstance(pool, str)
        and re.fullmatch("[0-9a-f]{12}", pool)
        and isinstance(cpus, list)
        and len(cpus) == 1
        and type(cpus[0]) is int
        and cpus[0] >= 0
        and worker.get("hostname") == job["batch_host"]
        and worker.get("block_id") == job["block_id"]
        and type(worker.get("rank")) is int
        and worker["rank"] == 0
        and type(worker.get("job_id")) is int
        and worker["job_id"] == job["job_id"]
        and worker.get("job_name") == job["name"]
        and all(canonical(t.get("worker")) == canonical(worker) for t in tasks),
        "Parsl workers disagree with the Slurm allocation",
    )
    ids = [t.get("executor_id") for t in tasks]
    require(
        all(type(i) is int and i > 0 for i in ids) and len(set(ids)) == len(ids),
        "Invalid HTEX task IDs",
    )
    require(re.fullmatch(r"[0-9]+/parsl\.log", native["log"]), "Invalid Parsl log path")
    directory = Path(native["log"]).parent
    return ["slurm.json", f"{directory}/htex/block-0/{pool}/worker_0.log"]


def check(folder, plan, engine, log):
    """Match DFK launches to HTEX worker events and the controller's actual job."""
    paths = sources(engine)
    if not paths:
        require(
            not re.search(r"Parsl task \d+ try \d+ launched on executor htex ", log),
            "Missing Slurm allocation for Parsl HTEX launches",
        )
        return
    controller, worker_log = paths
    job = _summary((folder / controller).read_bytes(), engine["slurm"]["block_id"])
    require(canonical(job) == canonical(engine["slurm"]), "Slurm job differs from controller")
    rows = engine["nodes"]
    launches = re.findall(
        r"Parsl task (\d+) try (\d+) launched on executor htex with executor id (\d+)", log
    )
    require(
        plan.jobs == engine["jobs"]
        and f"Run id is: {engine['run_id']}" in log
        and sorted((int(t), int(attempt), int(e)) for t, attempt, e in launches)
        == sorted((t["task_id"], 0, t["executor_id"]) for t in rows.values())
        and "provider=SlurmProvider(" in log
        and "Scaling in executor htex" in log
        and "App caching disabled for all apps" in log,
        "Unexpected Parsl HTEX launches",
    )
    # There is one worker. Its app marker must fall between that worker's
    # native receive and completion messages for the matching executor ID.
    events = re.findall(
        r"INFO: (Received executor task \d+|Praxic worker .+|Completed executor task \d+)$",
        (folder / worker_log).read_text(),
        re.MULTILINE,
    )
    expected = []
    for node in plan.nodes:
        item = rows[node.id]
        idx = item["executor_id"]
        expected.append(
            [
                f"Received executor task {idx}",
                _marker(node.argv, item["worker"]),
                f"Completed executor task {idx}",
            ]
        )
    require(
        sorted(events[i : i + 3] for i in range(0, len(events), 3)) == sorted(expected),
        "Unexpected Parsl worker evidence",
    )
