"""Read-only checks for historical loopback Slurm bridge receipts.

Praxic no longer submits through this bridge. Saved local, Poisson and redun
receipts that used it are still checked offline, without Slurm.
"""

import json
import re
import sqlite3
from contextlib import closing

from ..records import require
from ..store import Error, canonical, digest, parse
from . import valid_id

MODE = "loopback-v1"
TAG = "praxic_slurm"
_ENGINES = {"local", "poisson", "redun"}
_TIMES = ("submit_time", "start_time", "end_time")
_ALLOCATION = {
    "cluster": "praxic",
    "partition": "local",
    "nodes": "praxic",
    "node_count": 1,
    "tasks": 1,
    "cpus_per_task": 1,
    "cpus": 1,
}


def _command(argv):
    return digest(json.dumps(argv, separators=(",", ":")).encode())


def _check(node, argv, row):
    worker = row["worker"]
    cpus = worker["affinity"]
    times = [row[key] for key in _TIMES]
    require(
        row["job_state"] == ["COMPLETED"]
        and all(type(row[k]) is int and row[k] == 0 for k in ("exit_code", "signal", "restart_cnt"))
        and row["version"] == "25.11.4"
        and row["cluster"] == row["batch_host"] == row["nodes"] == worker["hostname"] == "praxic"
        and row["partition"] == "local"
        and type(row["cpus"]) is int
        and row["cpus"] == 1
        and type(row["job_id"]) is int
        and row["job_id"] > 0
        and isinstance(row["sluid"], str)
        and re.fullmatch("s[A-Z0-9]{13}", row["sluid"])
        and re.fullmatch(f"px-{node}-[0-9a-f]{{16}}", row["name"])
        and all(type(t) is int and t > 0 for t in times)
        and times == sorted(times)
        and type(worker["job_id"]) is int
        and worker["job_id"] == row["job_id"]
        and worker["name"] == row["name"]
        and worker["node"] == node
        and worker["argv_sha256"] == _command(argv)
        and canonical(worker["allocation"]) == canonical(_ALLOCATION)
        and isinstance(cpus, list)
        and len(cpus) == 1
        and type(cpus[0]) is int
        and cpus[0] >= 0,
        f"Invalid Slurm task or allocation for {node}",
    )


def _check_files(directory, row):
    """Recheck the original sbatch, scontrol and pre-exec evidence without Slurm."""
    submitted = parse((directory / "submission.json").read_bytes())
    response = json.loads((directory / "scontrol.json").read_bytes())
    (job,) = response["jobs"]
    worker = parse((directory / "worker.json").read_bytes())
    expected = {key: row[key] for key in ("cluster", "name", "job_id")}
    expected.update(affinity=worker["affinity"], argv_sha256=worker["argv_sha256"])
    fields = ("job_state", "state_reason", "batch_host", "restart_cnt", "name", "job_id")
    numbers = {k: _ALLOCATION[k] for k in ("cpus", "tasks", "cpus_per_task", "node_count")}
    numbers.update({k: row[k] for k in _TIMES})
    counts = {k: job[k]["number"] for k in numbers if job[k]["set"] is True}
    step = job["step_id"]
    exit_code = job["exit_code"]
    require(
        canonical(worker) == canonical(row["worker"])
        and canonical(submitted) == canonical(expected)
        and response["errors"] == []
        and response["meta"]["slurm"]["release"] == row["version"]
        and job["comment"] == worker["argv_sha256"]
        and step["sluid"] == row["sluid"]
        and step["job_id"]["set"] is True
        and canonical(step["job_id"]["number"]) == canonical(row["job_id"])
        and job["batch_flag"] is True
        and job["requeue"] is False
        and exit_code["status"] == ["SUCCESS"]
        and exit_code["return_code"]["set"] is True
        and canonical(exit_code["return_code"]["number"]) == canonical(row["exit_code"])
        and canonical(exit_code["signal"]["id"]["number"]) == canonical(row["signal"])
        and all(canonical(job[k]) == canonical(row[k]) for k in fields)
        and all(job[k] == _ALLOCATION[k] for k in ("nodes", "cluster", "partition"))
        and canonical(counts) == canonical(numbers),
        f"Slurm source mismatch for {directory.name}",
    )


def sources(native):
    """Extra attempt-relative sources for receipts.collect and portable replay."""
    if "slurm_bridge" not in native:
        if native["engine"] in _ENGINES:
            require(all("slurm" not in item for item in native["nodes"].values()), "Missing bridge")
        return []
    require(
        native["slurm_bridge"] == MODE
        and native["engine"] in _ENGINES
        and native["nodes"]
        and all(
            valid_id(k) and isinstance(v.get("slurm"), dict) for k, v in native["nodes"].items()
        ),
        "Unexpected Slurm bridge",
    )
    return [
        f"slurm/{node}/{file}.json"
        for node in native["nodes"]
        for file in ("submission", "worker", "scontrol")
    ]


def _manager(folder, native, rows):
    if native["engine"] == "redun":
        uri = (folder / "redun.db").as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            tags = db.execute(
                "SELECT entity_id, value FROM tag WHERE entity_type='Job' AND key=? AND is_current=1",
                (TAG,),
            ).fetchall()
        actual = {key: parse(value) for key, value in tags}
        expected = {native["nodes"][key]["job_id"]: row for key, row in rows.items()}
        require(
            len(tags) == len(rows) and canonical(actual) == canonical(expected),
            "Wrong redun Slurm tags",
        )
    if native["engine"] == "poisson":
        report = json.loads((folder / "poisson/run/report.json").read_bytes())
        (branch,) = report["branches"]
        require(len(branch["stages"]) == len(rows), "Wrong number of Poisson Slurm executions")
        for stage in branch["stages"]:
            key = stage["stage"]
            execution = stage["execution"]
            env = execution["environment"]
            require(
                stage["request_key"] == native["nodes"][key]["request_key"]
                and stage["status"] == "MISS"
                and canonical(execution["exit_code"]) == b"0"
                and execution["hostname"] == rows[key]["worker"]["hostname"]
                and env["slurm"]["SLURM_JOB_ID"] == str(rows[key]["job_id"])
                and canonical(env["slurm_bridge"]) == canonical(rows[key]),
                f"Wrong Poisson Slurm execution for {key}",
            )


def validate(plan, native, *, folder=None):
    """Validate successful bridge records, optionally against the raw attempt files."""
    if not sources(native):
        return
    try:
        _validate(plan, native, folder)
    except (KeyError, TypeError, IndexError) as exc:
        raise Error("corrupt", f"Malformed Slurm evidence: {exc}") from None


def _validate(plan, native, folder):
    rows = {name: item["slurm"] for name, item in native["nodes"].items()}
    require(set(rows) == {n.id for n in plan.nodes}, "Incomplete Slurm inventory")
    for node in plan.nodes:
        row = rows[node.id]
        _check(node.id, node.argv, row)
        require(
            all(rows[dep]["end_time"] <= row["submit_time"] for dep in node.deps),
            f"Premature Slurm submission for {node.id}",
        )
        if folder is not None:
            _check_files(folder / "slurm" / node.id, row)
    for key in ("job_id", "sluid"):
        require(len({row[key] for row in rows.values()}) == len(rows), f"Repeated Slurm {key}")
    require(
        len({row["worker"]["affinity"][0] for row in rows.values()}) == 1, "Changed fixture CPU"
    )
    if folder is not None:
        _manager(folder, native, rows)
