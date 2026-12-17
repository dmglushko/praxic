"""One official Snakemake Slurm executor job per rule, only in local.py --session."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
from importlib.metadata import version
from pathlib import Path

from ..records import nonempty, require
from ..store import Error, canonical, parse
from . import read_plan

_RUN = Path("/run/praxic")
_BIN = _RUN / "root/usr/bin"
_OPT_IN = "PRAXIC_SNAKEMAKE_SLURM"
_PLAN = "_PRAXIC_SNAKEMAKE_PLAN"
_RELEASE = "25.11.4"
_TIMES = ("submit_time", "start_time", "end_time")
_RUN_ID = re.compile(r"^SLURM run ID: (\S+)$", re.MULTILINE)


def require_fixture(plan_path: Path) -> None:
    """Check the namespace and fixed client paths before importing the executor."""
    if (
        os.getenv(_OPT_IN) != "fixture"
        or not os.getuid()
        or socket.gethostname() != "praxic"
        or socket.if_nameindex() != [(1, "lo")]
        or os.getenv("SLURM_CONF") != str(_RUN / "slurm.conf")
        or any(key in os.environ for key in ("SLURM_JOB_ID", "SLURM_JOBID", "SLURM_STEP_ID"))
        or not (_RUN / "local.py").is_file()
        or not (_RUN / "streams").is_symlink()
        or not all((_BIN / name).is_file() for name in ("sbatch", "srun", "squeue", "scontrol"))
        or "SlurmctldHost=praxic(127.0.0.1)" not in (_RUN / "slurm.conf").read_text().splitlines()
        or not {f"SLURM_VERSION = {_RELEASE}", "MinJobAge = 3600 sec"}.issubset(
            (_RUN / "streams/controller.conf").read_text().splitlines()
        )
    ):
        raise SystemExit(f"Use {_OPT_IN}=fixture inside Slurm {_RELEASE} local.py --session")
    # The plugin invokes Slurm commands by name. Do not inherit site profiles,
    # client overrides, or the coordinator's opt-in in the spawned rules.
    for key in list(os.environ):
        if key.startswith(("SBATCH_", "SRUN_", "SNAKEMAKE_", "SLURM_")) and key != "SLURM_CONF":
            del os.environ[key]
    del os.environ[_OPT_IN]
    os.environ["PATH"] = f"{_BIN}:/usr/bin:/bin"
    os.environ[_PLAN] = str(plan_path.resolve(strict=True))


def settings(jobs):
    from snakemake.settings.types import RemoteExecutionSettings, ResourceSettings
    from snakemake_executor_plugin_slurm import ExecutorSettings

    resources = ResourceSettings(
        nodes=jobs,
        local_cores=1,
        default_resources={"slurm_partition": "local", "runtime": 10, "mem_mb": 1024},
    )
    return resources, {
        "executor": "slurm",
        "executor_settings": ExecutorSettings(
            status_command="squeue",
            no_account=True,
            no_requeue=True,
            keep_successful_logs=True,
            pass_command_as_script=True,
            init_seconds_before_status_checks=10,
        ),
        "remote_execution_settings": RemoteExecutionSettings(seconds_between_status_checks=10),
    }


def save_ids(jobs):
    # Snakemake rebuilds a one-job DAG inside each srun step. Its jobid starts
    # at zero again. Save the original IDs before the coordinator submits jobs.
    ids = {j.name: j.jobid for j in jobs if j.name != "all"}
    Path("jobids.json").write_bytes(canonical(ids))


def run_rule(argv_sha256, rule, jobid, inputs, output):
    """Run inside srun, leaving the trusted command vector on the shared filesystem."""
    from .snakemake import _argv_hash, _receipt, _run_worker

    plan = read_plan(os.environ[_PLAN])
    node = next(n for n in plan.nodes if rule == f"praxic_{n.id}")
    require(
        plan.run_dir == Path.cwd()
        and _argv_hash(node.argv) == argv_sha256
        and list(inputs) == [_receipt(dep) for dep in node.deps]
        and output == _receipt(node.id),
        f"Plan changed for {rule}",
    )
    allocation = {
        "job_id": int(os.environ["SLURM_JOB_ID"]),
        "step_id": int(os.environ["SLURM_STEP_ID"]),
        "inner_jobid": jobid,
        "hostname": socket.gethostname(),
        "affinity": sorted(os.sched_getaffinity(0)),
        "cluster": os.environ["SLURM_CLUSTER_NAME"],
        "partition": os.environ["SLURM_JOB_PARTITION"],
    }
    coordinator_id = parse(Path("jobids.json").read_bytes())[rule]
    # Match batch.sh for the payload. Keep Slurm's allocation variables and
    # remove the private client binaries and libraries from its search paths.
    env = dict(os.environ, PATH="/usr/bin:/bin")
    env.pop("LD_LIBRARY_PATH", None)
    env.pop(_PLAN)
    _run_worker(node.argv, rule, coordinator_id, inputs, output, slurm=allocation, env=env)


def snapshot(folder, logs):
    """Keep terminal controller evidence, including failed jobs, before teardown."""
    raw = subprocess.check_output([_BIN / "scontrol", "--json", "show", "jobs"], timeout=15)
    response = json.loads(raw)
    # A fixture session can host more than one submission. Retain only this
    # attempt's records, including any job that failed before writing a receipt.
    runs = _RUN_ID.findall((folder / logs[0]).read_text()) if logs else []
    response["jobs"] = [
        job
        for job in response["jobs"]
        if job["current_working_directory"] == str(folder) and (not runs or job["name"] in runs)
    ]
    (folder / "slurm.json").write_text(json.dumps(response, indent=2) + "\n")


def sources(native):
    if "slurm" not in native:
        return []
    logs = native.get("logs")
    require(
        isinstance(logs, list)
        and len(logs) == 1
        and isinstance(logs[0], str)
        and re.fullmatch(r"\.snakemake/log/[\w.:-]+\.snakemake\.log", logs[0]),
        "Invalid Snakemake coordinator log path",
    )
    return ["slurm.json", "jobids.json", logs[0]]


def _number(field):
    # scontrol also emits a numeric placeholder for unset and infinite values.
    require(
        field["set"] is True and field["infinite"] is False and type(field["number"]) is int,
        "Expected a finite integer from Slurm",
    )
    return field["number"]


def _evidence(folder, plan, native):
    """Join coordinator submissions, controller records and worker receipts."""
    controller, ids, log = sources(native)
    response = json.loads((folder / controller).read_bytes())
    mapping = parse((folder / ids).read_bytes())
    text = (folder / log).read_text()
    runs = _RUN_ID.findall(text)
    submitted = re.findall(
        r"^Job (\d+) has been submitted with SLURM jobid (\d+) ", text, re.MULTILINE
    )
    nodes = native["nodes"]
    jobs = {job["job_id"]: job for job in response["jobs"]}
    require(
        response["errors"] == []
        and response["meta"]["slurm"]["release"] == _RELEASE
        and response["meta"]["slurm"]["cluster"] == "praxic"
        and len(runs) == 1
        and len(submitted) == len(nodes) == len(jobs) == len(response["jobs"])
        and canonical(mapping)
        == canonical({item["rule"]: item["jobid"] for item in nodes.values()}),
        "Incomplete Snakemake Slurm submission",
    )
    allocations = {}
    for node in plan.nodes:
        item = nodes[node.id]
        worker = parse((folder / "receipts" / f"{node.id}.json").read_bytes())["slurm"]
        job = jobs[worker["job_id"]]
        times = {key: _number(job[key]) for key in _TIMES}
        status = _number(job["exit_code"]["return_code"])
        require(
            (str(item["jobid"]), str(job["job_id"])) in submitted
            and _number(job["step_id"]["job_id"]) == job["job_id"]
            and job["name"] == runs[0]
            and job["comment"] == f"rule_{item['rule']}"
            and job["current_working_directory"] == str(plan.run_dir)
            and job["cluster"] == worker["cluster"]
            and job["partition"] == worker["partition"]
            and job["nodes"] == job["batch_host"] == worker["hostname"]
            and job["requeue"] is False
            and type(job["restart_cnt"]) is int
            and job["restart_cnt"] == 0
            and job["job_state"] == ["COMPLETED"]
            and job["exit_code"]["status"] == ["SUCCESS"]
            and status == 0
            and job["exit_code"]["signal"]["id"]["number"] == 0
            and _number(job["cpus"]) == _number(job["tasks"]) == 1
            and all(allocations[dep]["end_time"] <= times["submit_time"] for dep in node.deps),
            f"Missing or mismatched Slurm job for {node.id}",
        )
        allocations[node.id] = {
            **worker,
            "sluid": job["step_id"]["sluid"],
            "state": job["job_state"][0],
            "exit_code": status,
            **times,
        }
    return runs[0], allocations


def add_evidence(plan, native):
    native["slurm"] = {
        "version": _RELEASE,
        "executor_version": version("snakemake-executor-plugin-slurm"),
        "jobstep_version": version("snakemake-executor-plugin-slurm-jobstep"),
        "status_command": "squeue",
    }
    run_id, allocations = _evidence(plan.run_dir, plan, native)
    native["slurm"]["run_id"] = run_id
    for name, allocation in allocations.items():
        native["nodes"][name]["slurm"] = allocation
    validate_inventory(native)


def validate_inventory(native):
    """Validate portable allocation identities without a live Slurm installation."""
    nodes = native["nodes"]
    if "slurm" not in native:
        require(all("slurm" not in item for item in nodes.values()), "Missing Slurm inventory")
        return
    info = native["slurm"]
    require(
        isinstance(info, dict)
        and info.get("version") == _RELEASE
        and info.get("status_command") == "squeue"
        and all(nonempty(info.get(k)) for k in ("run_id", "executor_version", "jobstep_version")),
        "Invalid Snakemake Slurm executor",
    )
    ids, sluids = set(), set()
    for name, item in nodes.items():
        allocation = item.get("slurm")
        require(
            isinstance(allocation, dict)
            and all(
                type(allocation.get(k)) is int
                for k in ("job_id", "step_id", "inner_jobid", "exit_code", *_TIMES)
            )
            and allocation["job_id"] > 0
            and allocation["step_id"] == allocation["exit_code"] == 0
            and allocation["inner_jobid"] >= 0
            and allocation.get("state") == "COMPLETED"
            and allocation.get("hostname") == allocation.get("cluster") == "praxic"
            and allocation.get("partition") == "local"
            and isinstance(allocation.get("affinity"), list)
            and len(allocation["affinity"]) == 1
            and type(allocation["affinity"][0]) is int
            and allocation["affinity"][0] >= 0
            and 0 < allocation["submit_time"] <= allocation["start_time"] <= allocation["end_time"]
            and nonempty(allocation.get("sluid"))
            and allocation["job_id"] not in ids
            and allocation["sluid"] not in sluids,
            f"Invalid or duplicate Slurm allocation for {name}",
        )
        ids.add(allocation["job_id"])
        sluids.add(allocation["sluid"])


def validate_files(folder, plan, native):
    """Recheck against this attempt's saved controller and Snakemake records."""
    if "slurm" not in native:
        return
    try:
        run_id, allocations = _evidence(folder, plan, native)
        require(
            run_id == native["slurm"]["run_id"]
            and canonical(allocations)
            == canonical({k: v["slurm"] for k, v in native["nodes"].items()}),
            "Slurm allocation differs from the native records",
        )
    except (OSError, KeyError, TypeError, UnicodeError, json.JSONDecodeError) as error:
        raise Error("corrupt", f"Invalid Snakemake Slurm evidence: {error}") from None
