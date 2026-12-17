"""Read-only checks for historical Snakemake Slurm executor receipts.

Praxic no longer runs Snakemake. Saved receipts, controller records and the
coordinator log are still checked offline, without Snakemake or Slurm.
"""

from __future__ import annotations

import json
import re

from ..records import nonempty, require
from ..store import Error, canonical, parse

_RELEASE = "25.11.4"
_TIMES = ("submit_time", "start_time", "end_time")
_RUN_ID = re.compile(r"^SLURM run ID: (\S+)$", re.MULTILINE)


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
