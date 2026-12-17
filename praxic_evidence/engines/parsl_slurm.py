"""One Parsl worker block in the private, single-CPU local.py Slurm session."""

import json
import logging
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from ..records import nonempty, require
from ..store import canonical, digest

_RUN = Path("/run/praxic")
_BIN = _RUN / "root/usr/bin"
_VERSION = "25.11.4"


def _guard(plan):
    # SlurmProvider runs sacct during construction. Check the namespace and all
    # shell-resolved clients before importing Parsl or constructing a provider.
    output = Path(os.environ.get("PRAXIC_SLURM_OUTPUT", ""))
    if (
        os.environ.get("PRAXIC_PARSL_SLURM") != "fixture"
        or os.environ.get("SLURM_CONF") != str(_RUN / "slurm.conf")
        or "SLURM_JOB_ID" in os.environ
        or not (_RUN / "local.py").is_file()
        or socket.gethostname() != "praxic"
        or socket.if_nameindex() != [(1, "lo")]
        or len(os.sched_getaffinity(0)) != 1
        or any(shutil.which(c) != str(_BIN / c) for c in ("sacct", "squeue", "sbatch", "scancel"))
        or not output.is_absolute()
    ):
        raise ValueError("PRAXIC_PARSL_SLURM=fixture requires local.py --session")
    controller = (output / "slurm/controller.conf").read_text().splitlines()
    if f"SLURM_VERSION = {_VERSION}" not in controller:
        raise ValueError(f"expected Slurm {_VERSION} in local.py --session")
    if plan.jobs != 1:
        raise ValueError("the single-CPU Slurm fixture requires jobs=1")
    plan.run_dir.mkdir(parents=True, exist_ok=True)
    if any(plan.run_dir.iterdir()):
        raise ValueError("use a fresh run directory for each Parsl Slurm allocation")


def _marker(argv, worker):
    # Bind the actual argv to this HTEX task without logging the command.
    sha = digest(json.dumps(argv, separators=(",", ":")).encode())
    return f"Praxic worker {sha} {canonical(worker).decode()}"


def _allocated_worker(argv, *_parents):
    from .parsl import _worker

    env = os.environ
    worker = {
        "job_id": int(env["SLURM_JOB_ID"]),
        "job_name": env["SLURM_JOB_NAME"],
        "block_id": env["PARSL_WORKER_BLOCK_ID"],
        "pool_id": env["PARSL_WORKER_POOL_ID"],
        "rank": int(env["PARSL_WORKER_RANK"]),
        "hostname": socket.gethostname(),
        "affinity": sorted(os.sched_getaffinity(0)),
    }
    logging.getLogger("parsl.praxic").info(_marker(argv, worker))
    _worker(argv)
    return worker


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


def _released(directory, executor):
    # Closing the DFK scales in its idle block via scancel. Wait for Slurm
    # to finish cleanup, including the intermediate CANCELLED+COMPLETING state.
    ((block_id, job_id),) = executor.blocks_to_job_id.items()
    deadline = time.monotonic() + 30
    while True:
        raw = subprocess.check_output(
            [_BIN / "scontrol", "--json", "show", "job", job_id], timeout=10
        )
        job = _summary(raw, block_id)
        require(str(job["job_id"]) == job_id, "Slurm returned an unrelated job")
        active = {"PENDING", "RUNNING", "COMPLETING", "CONFIGURING"}
        if active.isdisjoint(job["job_state"]) or time.monotonic() >= deadline:
            (directory / "slurm.json").write_bytes(raw)
            require(job["job_state"] == ["CANCELLED"], "Parsl worker block was not released")
            return job
        time.sleep(0.25)


def run_fixture(plan):
    _guard(plan)
    from parsl import HighThroughputExecutor
    from parsl.launchers import SimpleLauncher
    from parsl.providers import SlurmProvider

    from .parsl import _execute, _finish

    scripts = Path(sys.executable).parent
    for program in ("interchange.py", "process_worker_pool.py"):
        if not os.access(scripts / program, os.X_OK):
            raise ValueError(f"missing executable {program} in the Parsl environment")
    provider = SlurmProvider(
        partition="local",
        cores_per_node=1,
        exclusive=False,
        init_blocks=1,
        max_blocks=1,
        launcher=SimpleLauncher(),
        scheduler_options="#SBATCH --no-requeue",
        worker_init=(
            "unset LD_LIBRARY_PATH PRAXIC_PARSL_SLURM\n"
            f"export PATH={shlex.quote(str(scripts))}:/usr/bin:/bin"
        ),
    )
    executor = HighThroughputExecutor(
        label="htex",
        provider=provider,
        address="127.0.0.1",
        interchange_launch_cmd=[str(scripts / "interchange.py")],
        max_workers_per_node=1,
        heartbeat_period=5,
        heartbeat_threshold=20,
    )
    # SlurmProvider interpolates unquoted paths into sbatch and its script.
    # This private alias also keeps Slurm's % expansions out of user paths.
    with TemporaryDirectory(dir=_RUN) as tmp:
        alias = Path(tmp) / "engine"
        alias.symlink_to(plan.run_dir, target_is_directory=True)
        receipt, futures = _execute(
            plan,
            executor,
            _allocated_worker,
            run_dir=str(alias),
            strategy="none",
            strategy_period=1,
        )
        if not executor.blocks_to_job_id:
            raise ValueError("Parsl failed to allocate a Slurm block")
        job = _released(plan.run_dir, executor)
    if receipt is None:
        return 1
    receipt["slurm"] = job
    for name, future in futures.items():
        task = receipt["nodes"][name]
        task["worker"] = future.result()
        task["executor_id"] = future.task_record["exec_fu"].parsl_executor_task_id
        require(
            task["worker"]["affinity"] == sorted(os.sched_getaffinity(0)),
            "The Parsl worker left the fixture CPU",
        )
    check(plan.run_dir, plan, receipt, (plan.run_dir / receipt["log"]).read_text())
    return _finish(plan, receipt)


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
