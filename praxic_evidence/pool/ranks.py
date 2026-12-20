"""Run one multi-node command as an exclusive Slurm job step from the batch host.

A worker of a class with ``nodes > 1`` lives on the first node of its job.
Decisions run there like on any other worker. An ``execute`` claim stages
its inputs in a private directory of the shared pool and starts exactly one
``srun`` step: one rank per node, the task's cores and memory per rank, and
dedicated step CPUs. A small trusted shim starts each rank. It checks the
frozen executable digest on its node, writes a placement report and then
replaces itself with the command. The command sees the request environment
plus the scheduler's own step and MPI wire-up variables, never variables
inherited from the submitting shell. The batch-host payload captures outputs
from the shared directory after the step ends.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

from .. import capture
from ..engines import payload
from ..records import nonempty, require
from ..store import Error, canonical, parse

# Variables that slurmstepd and Slurm's MPI plugins set for each task. They
# describe the step and let MPI runtimes wire up. Nothing else reaches a rank.
RANK_PREFIXES = ("SLURM_", "PMI_", "PMIX_")
RANK_NAMES = frozenset({"OMPI_MCA_orte_precondition_transports"})
# srun runs inside the worker's job. It only learns which job and which
# controller from these. Job-level defaults such as SLURM_MEM_PER_CPU or
# SLURM_EXPORT_ENV could contradict the explicit step options.
SRUN_NAMES = ("SLURM_CONF", "SLURM_JOB_ID", "SLURM_JOBID", "SLURM_WORKING_CLUSTER")
REPORT = frozenset({"rank", "node", "local_id", "job_id", "step_id", "affinity", "variables"})
_SOURCE = str(Path(__file__).resolve().parents[2])
_BOOT = (
    "import sys; sys.path.insert(0,sys.argv.pop(1)); "
    "from praxic_evidence.pool.ranks import entry; entry()"
)
_MPI = re.compile(r"[a-z][a-z0-9_]{0,31}")


def check_mpi(value):
    require(
        value is None or (isinstance(value, str) and _MPI.fullmatch(value)), "Invalid slurm_mpi"
    )


def launch(nodes, cores, mpi):
    """The part of a multi-node launch that can change what a command computes."""
    return {"nodes": nodes, "ranks_per_node": 1, "cpus_per_rank": cores, "mpi": mpi}


def _digest(path):
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            hasher.update(chunk)
    return hasher.hexdigest()


def find_launcher():
    """Pin the worker's srun. Shared libraries and slurm.conf are site state."""
    path = shutil.which("srun")
    require(path is not None, "A multi-node worker needs srun on PATH", "launch_unavailable")
    path = os.path.abspath(path)
    target = os.path.realpath(path)
    require(os.access(target, os.X_OK), f"srun is not executable: {path}", "launch_unavailable")
    return {"executable": path, "executable_target": target, "executable_digest": _digest(target)}


def check_launcher(launcher):
    require(
        isinstance(launcher, dict)
        and launcher.keys() == {"executable", "executable_target", "executable_digest"}
        and all(nonempty(launcher[k]) for k in launcher)
        and os.path.isabs(launcher["executable"])
        and os.path.isabs(launcher["executable_target"])
        and re.fullmatch("[0-9a-f]{64}", launcher["executable_digest"]),
        "Invalid srun launcher",
        "corrupt",
    )


def srun_environment(source=None):
    source = os.environ if source is None else source
    env = dict(capture.ENVIRONMENT)
    env.update({k: source[k] for k in SRUN_NAMES if k in source})
    return env


def step_arguments(launcher, folder, cond, memory, memory_mode):
    """srun options for one exclusive step. The step inherits nothing it is not given."""
    nodes, cores = cond["nodes"], cond["cpus_per_rank"]
    if memory_mode == "per_cpu":
        memory_arg = f"--mem-per-cpu={(memory + cores - 1) // cores}M"
    else:
        memory_arg = f"--mem={memory}M"
    args = [
        launcher["executable"],
        f"--nodes={nodes}",
        f"--ntasks={nodes}",
        "--ntasks-per-node=1",
        f"--cpus-per-task={cores}",
        memory_arg,
        "--exclusive",
        "--kill-on-bad-exit=1",
        "--export=NONE",
        "--input=none",
        f"--chdir={folder}",
    ]
    if cond["mpi"]:
        args.append(f"--mpi={cond['mpi']}")
    return [*args, sys.executable, "-I", "-B", "-c", _BOOT, _SOURCE, str(folder)]


def _filtered(source):
    return {k: v for k, v in source.items() if k.startswith(RANK_PREFIXES) or k in RANK_NAMES}


def entry():
    """One rank: check, report, then become the command. Never returns normally."""
    folder = Path(sys.argv[1])
    inherited = dict(os.environ)
    try:
        data = parse((folder / "command.json").read_bytes())
        report = {
            "rank": int(inherited["SLURM_PROCID"]),
            "node": inherited.get("SLURMD_NODENAME") or platform.node(),
            "local_id": int(inherited.get("SLURM_LOCALID", "0")),
            "job_id": int(inherited["SLURM_JOB_ID"]),
            "step_id": inherited.get("SLURM_STEP_ID"),
            "affinity": sorted(os.sched_getaffinity(0)),
        }
        passed = _filtered(inherited)
        report["variables"] = sorted(passed)
        env = {**passed, **data["environment"]}
        target, sha = capture._executable(data["executable"])
        if (target, sha) != (data["executable_target"], data["executable_digest"]):
            report["error"] = f"executable changed on {report['node']}: {data['executable']}"
    except Exception as exc:  # noqa: BLE001 - one diagnostic line for the step's stderr
        print(f"praxic rank failed: {exc}", file=sys.stderr, flush=True)
        os._exit(127)
    name = folder / "ranks" / str(report["rank"])
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical(report))
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        print(f"praxic rank report failed: {exc}", file=sys.stderr, flush=True)
        os._exit(127)
    if "error" in report:
        print(report["error"], file=sys.stderr, flush=True)
        os._exit(127)
    os.chdir(data["cwd"])
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execve(data["executable"], data["argv"], env)
    except OSError as exc:
        print(f"praxic rank exec failed: {exc}", file=sys.stderr, flush=True)
        os._exit(127)


def check_report(row):
    """Shape of one rank report, as checked again offline."""
    require(
        isinstance(row, dict)
        and REPORT <= row.keys() <= REPORT | {"error"}
        and type(row["rank"]) is int
        and row["rank"] >= 0
        and nonempty(row["node"])
        and type(row["local_id"]) is int
        and type(row["job_id"]) is int
        and (row["step_id"] is None or nonempty(row["step_id"]))
        and isinstance(row["affinity"], list)
        and row["affinity"]
        and sorted(set(row["affinity"])) == row["affinity"]
        and all(type(c) is int and c >= 0 for c in row["affinity"])
        and isinstance(row["variables"], list)
        and sorted(set(row["variables"])) == row["variables"]
        and all(
            isinstance(v, str) and (v.startswith(RANK_PREFIXES) or v in RANK_NAMES)
            for v in row["variables"]
        )
        and (row.get("error") is None or nonempty(row["error"])),
        "Invalid rank report",
        "corrupt",
    )


def complete(ranks, nodes, job_id):
    """Why a step's reports do not show one healthy rank on each distinct node, or None."""
    if [r["rank"] for r in ranks] != list(range(nodes)):
        return f"expected rank reports 0 to {nodes - 1}"
    if any("error" in r for r in ranks):
        return "a rank reported an error"
    if len({r["node"] for r in ranks}) != nodes or any(r["local_id"] != 0 for r in ranks):
        return "ranks did not use one distinct node each"
    if any(r["job_id"] != job_id for r in ranks):
        return "a rank ran outside the worker's job"
    steps = {r["step_id"] for r in ranks}
    if len(steps) != 1 or None in steps:
        return "ranks belong to different or unknown job steps"
    return None


def _reports(folder, nodes):
    """Open each expected name. A cached remote directory listing can be stale."""
    ranks = []
    for rank in range(nodes):
        try:
            row = parse((folder / "ranks" / str(rank)).read_bytes())
            check_report(row)
        except (Error, OSError, ValueError):
            continue
        if row["rank"] == rank:
            ranks.append(row)
    return ranks


def _cancel(launcher, job_id, ranks, env):
    """srun was killed or interrupted. Its step must not outlive the reservation."""
    steps = {r["step_id"] for r in ranks if r["job_id"] == job_id and r["step_id"]}
    tool = Path(launcher["executable"]).with_name("scancel")
    for step in sorted(steps):
        try:
            subprocess.run(
                [str(tool), "--quiet", f"{job_id}.{step}"],
                check=False,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass


def run(
    blobs, directory, request, attempt, cpus, devices, *, job_id, memory, memory_mode, srun_env
):
    """The multi-node counterpart of payload.run, from the worker's batch host.

    ``directory`` is the shared pool. Every rank must see the same path.
    """
    cond = request["conditions"]["launch"]
    launcher = request["launcher"]
    folder = Path(directory) / "steps" / attempt["id"]
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    folder.mkdir(mode=0o700)
    (folder / "ranks").mkdir(mode=0o700)
    try:

        def command(staging):
            target = os.path.realpath(launcher["executable"])
            require(
                (target, _digest(target))
                == (launcher["executable_target"], launcher["executable_digest"]),
                f"srun changed: {launcher['executable']}",
                "executable_changed",
            )
            data = {
                key: request[key]
                for key in ("argv", "executable", "executable_digest", "executable_target")
            }
            data.update(environment=request["environment"], cwd=staging)
            (folder / "command.json").write_bytes(canonical(data))
            args = step_arguments(launcher, folder, cond, memory, memory_mode)
            return args, launcher["executable"], srun_env

        result = payload.run(
            blobs, request, attempt, cpus, devices, staging_root=folder, command=command
        )
        ranks = _reports(folder, cond["nodes"])
        run_fields = result["execution"]
        if run_fields["status"] in ("timeout", "interrupted", "worker_error"):
            _cancel(launcher, job_id, ranks, srun_env)
        if run_fields["status"] == "succeeded" and (
            problem := complete(ranks, cond["nodes"], job_id)
        ):
            run_fields.update(status="output_error", outputs={}, error=problem)
        result["ranks"] = ranks
        return result
    finally:
        shutil.rmtree(folder, ignore_errors=True)
