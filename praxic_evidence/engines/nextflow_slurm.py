"""Read-only checks for historical Nextflow Slurm executor receipts.

Praxic no longer runs Nextflow. Saved receipts, the controller snapshot and
each task's worker observation are still checked offline, without Nextflow or Slurm.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..records import nonempty, require
from ..store import canonical, parse

_VERSION = "25.11.4"

# These controller fields have fixed values for a successful fixture job.
_BATCH = {
    "submit_line": "sbatch .command.run",
    "dependency": "",
    "cluster": "praxic",
    "partition": "local",
    "batch_host": "praxic",
    "job_state": ["COMPLETED"],
    "restart_cnt": 0,
    "requeue": False,
}

# The retired adapter wrote this profile into each attempt's nextflow.config.
# It only selected Slurm with the adapter's private argument directory set.
CONFIG = """profiles {
    praxicFixture {
        process.executor = env('SLURM_CONF') == '/run/praxic/slurm.conf' &&
                           env('PRAXIC_NEXTFLOW_ARGV') ? 'slurm' : 'local'
        process.queue = 'local'
        executor.pollInterval = '1 sec'
        executor.queueStatInterval = '1 sec'
    }
}"""


def _worker(directory: Path) -> dict:
    job_id, cluster, node, partition, cpu = (directory / ".praxic-slurm").read_text().splitlines()
    return {
        "job_id": int(job_id),
        "cluster": cluster,
        "node": node,
        "partition": partition,
        "affinity": [int(cpu)],
    }


def _matches(record: dict, **expected) -> bool:
    # A JSON false is not an integer exit code of zero.
    return canonical({k: record.get(k) for k in expected}) == canonical(expected)


def validate(native: dict, folder: Path | None = None) -> None:
    """Cross-check a saved success offline, optionally against the attempt files."""
    nodes = native["nodes"]
    if "slurm" not in native:
        require(
            "executor" not in native
            and not any("queue" in row for row in nodes.values())
            and (folder is None or not (folder / "slurm.json").exists()),
            "Missing Nextflow Slurm evidence",
        )
        return
    snapshot = native["slurm"]
    require(
        native.get("executor") == "slurm"
        and isinstance(snapshot, dict)
        and snapshot.get("version") == _VERSION
        and isinstance(snapshot.get("jobs"), dict)
        and len(snapshot["jobs"]) == len(nodes),
        "Invalid Nextflow Slurm inventory",
    )
    if folder is not None:
        config = (folder / "nextflow.config").read_text()
        require(
            canonical(snapshot) == canonical(parse((folder / "slurm.json").read_bytes()))
            and CONFIG in config
            and {"process.cache = false", "process.maxRetries = 0"} <= set(config.splitlines()),
            "Nextflow Slurm evidence differs from the attempt",
        )
    seen, sluids, directories = set(), set(), set()
    affinity = None
    for name, row in nodes.items():
        key = row.get("native_id")
        require(
            nonempty(key) and re.fullmatch("[1-9][0-9]*", key) and key not in seen,
            "Missing or duplicate Slurm job ID",
        )
        job = snapshot["jobs"].get(key)
        require(
            isinstance(job, dict)
            and _matches(
                job, **_BATCH, name=f"nf-px_{name}", job_id=int(key), cpus=1, exit_code=0, signal=0
            )
            and nonempty(job.get("sluid"))
            and job["sluid"] not in sluids
            and job["partition"] == row.get("queue")
            and nonempty(job.get("workdir"))
            and re.fullmatch(r"work/[0-9a-f]{2}/[0-9a-f]{30}", job["workdir"])
            and job["workdir"] not in directories
            and job["workdir"] == row.get("workdir")
            and job["workdir"].removeprefix("work/")[:9] == row.get("hash"),
            f"Unexpected Slurm allocation for {name}",
        )
        seen.add(key)
        sluids.add(job["sluid"])
        directories.add(job["workdir"])
        worker = job.get("worker")
        require(
            isinstance(worker, dict)
            and _matches(
                worker,
                job_id=job["job_id"],
                cluster=job["cluster"],
                node=job["batch_host"],
                partition=job["partition"],
            )
            and isinstance(worker.get("affinity"), list)
            and len(worker["affinity"]) == 1
            and type(worker["affinity"][0]) is int
            and worker["affinity"][0] >= 0
            and (affinity is None or affinity == worker["affinity"]),
            f"Unexpected Slurm worker for {name}",
        )
        affinity = worker["affinity"]
        if folder is not None:
            task = folder / job["workdir"]
            require(
                _worker(task) == worker and (task / ".exitcode").read_text().strip() == "0",
                f"Slurm worker evidence differs for {name}",
            )
