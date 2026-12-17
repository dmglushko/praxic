"""Nextflow's Slurm executor for the isolated, single-node test fixture only."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from ..records import nonempty, require
from ..store import canonical, parse

_RUN = Path("/run/praxic")
_BIN = _RUN / "root/usr/bin"
_LIB = _RUN / "root/usr/lib/x86_64-linux-gnu"
_OPT_IN = "PRAXIC_NEXTFLOW_SLURM"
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

# Even replaying Nextflow's logged -profile command lacks the private
# argument directory set by the checked adapter. Never submit in that case.
CONFIG = """profiles {
    praxicFixture {
        process.executor = env('SLURM_CONF') == '/run/praxic/slurm.conf' &&
                           env('PRAXIC_NEXTFLOW_ARGV') ? 'slurm' : 'local'
        process.queue = 'local'
        executor.pollInterval = '1 sec'
        executor.queueStatInterval = '1 sec'
    }
}"""

# Record the shell's allocation just before exec. Match local.py's batch.sh
# environment so the private Slurm libraries never affect the scientific code.
WORKER = r"""    unset LD_LIBRARY_PATH
    export PATH=/usr/bin:/bin
    {
        printf '%s\\n' "$SLURM_JOB_ID" "$SLURM_CLUSTER_NAME" "$SLURMD_NODENAME" "$SLURM_JOB_PARTITION"
        awk '/^Cpus_allowed_list:/{print $2}' /proc/$$/status
    } > .praxic-slurm.tmp
    mv .praxic-slurm.tmp .praxic-slurm
"""


def configure(env: dict[str, str]) -> bool:
    """Check the live namespace before starting Nextflow or any Slurm client."""
    mode = env.pop(_OPT_IN, None)
    if mode is None:
        return False
    if mode != "fixture":
        raise ValueError(f"Expected {_OPT_IN}=fixture or unset")
    output = Path(env.get("PRAXIC_SLURM_OUTPUT", ""))
    controller = output / "slurm/controller.conf"
    conf = _RUN / "slurm.conf"
    if (
        env.get("SLURM_CONF") != str(conf)
        or not output.is_absolute()
        or "SLURM_JOB_ID" in env
        or socket.gethostname() != "praxic"
        or socket.if_nameindex() != [(1, "lo")]
        or not (_RUN / "local.py").is_file()
        or "SlurmctldHost=praxic(127.0.0.1)" not in conf.read_text().splitlines()
        or not controller.is_file()
        or f"SLURM_VERSION = {_VERSION}" not in controller.read_text().splitlines()
        or not all(
            os.access(_BIN / cmd, os.X_OK) for cmd in ("sbatch", "squeue", "scancel", "scontrol")
        )
    ):
        raise ValueError(f"{_OPT_IN}=fixture requires Slurm {_VERSION} via local.py --session")
    for key in list(env):
        if key.startswith(("SLURM_", "SBATCH_", "SQUEUE_", "SCANCEL_")) and key != "SLURM_CONF":
            del env[key]
    env.update(PATH=f"{_BIN}:/usr/bin:/bin", LD_LIBRARY_PATH=f"{_LIB}:{_LIB}/slurm-wlm")
    return True


def _worker(directory: Path) -> dict:
    job_id, cluster, node, partition, cpu = (directory / ".praxic-slurm").read_text().splitlines()
    return {
        "job_id": int(job_id),
        "cluster": cluster,
        "node": node,
        "partition": partition,
        "affinity": [int(cpu)],
    }


def _snapshot(directory: Path, env: dict[str, str]) -> dict:
    raw = subprocess.check_output(
        [_BIN / "scontrol", "--json", "show", "jobs"], env=env, timeout=15
    )
    response = json.loads(raw)
    version = response["meta"]["slurm"]["release"]
    require(not response["errors"] and version == _VERSION, "Invalid Slurm controller reply")
    jobs = {}
    for job in response["jobs"]:
        # Another run in this session may have used the same process names.
        path = Path(job["current_working_directory"]).resolve()
        if not path.is_relative_to(directory / "work"):
            continue
        key = str(job["job_id"])
        require(key not in jobs, "Duplicate Slurm job")
        code = job["exit_code"]
        jobs[key] = {k: job[k] for k in ("job_id", "name", *_BATCH)}
        jobs[key].update(
            workdir=str(path.relative_to(directory)),
            sluid=job["step_id"]["sluid"],
            cpus=job["cpus"]["number"],
            exit_code=code["return_code"]["number"] if code["return_code"]["set"] else None,
            signal=code["signal"]["id"]["number"],
            worker=_worker(path) if (path / ".praxic-slurm").exists() else None,
        )
    return {"version": version, "jobs": jobs}


def capture(directory: Path, env: dict[str, str]) -> dict:
    """Save this attempt's controller and worker evidence, including on failure."""
    # Nextflow can see .exitcode slightly before slurmctld sees batch exit.
    deadline = time.monotonic() + 15
    busy = {"PENDING", "CONFIGURING", "RUNNING", "COMPLETING"}
    while True:
        snapshot = _snapshot(directory, env)
        if time.monotonic() >= deadline or not any(
            busy.intersection(job["job_state"]) for job in snapshot["jobs"].values()
        ):
            break
        time.sleep(0.25)
    (directory / "slurm.json").write_text(json.dumps(snapshot, indent=2) + "\n")
    return snapshot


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
