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

Each rank also repeats the task's observations on its own node. The step
fails if a rank disagrees with the batch host on a field the reuse policy
matches, so a result never stands for nodes it did not describe.

Stopping a step withdraws ``command.json`` first. A rank that has not yet
passed its final check then exits without starting the command, and every
reported step is cancelled with ``scancel JOB.STEP`` before ``srun`` is
killed. If the payload itself dies, its worker or a recovering peer repeats
this from the journal with ``release``.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .. import capture, worker
from ..engines import payload
from ..policy import Policy, _get
from ..records import nonempty, require
from ..store import Error, canonical, parse
from . import observers
from .journal import Spool

# Variables that slurmstepd and Slurm's MPI plugins set for each task. They
# describe the step and let MPI runtimes wire up. Nothing else reaches a rank.
RANK_PREFIXES = ("SLURM_", "PMI_", "PMIX_")
RANK_NAMES = frozenset({"OMPI_MCA_orte_precondition_transports"})
# srun runs inside the worker's job. It only learns which job and which
# controller from these. Job-level defaults such as SLURM_MEM_PER_CPU or
# SLURM_EXPORT_ENV could contradict the explicit step options.
SRUN_NAMES = ("SLURM_CONF", "SLURM_JOB_ID", "SLURM_JOBID", "SLURM_WORKING_CLUSTER")
REPORT = frozenset({"rank", "node", "local_id", "job_id", "step_id", "affinity", "variables"})
# Worker facts that describe one node. Each rank repeats them with the task probes.
NODE_FACTS = frozenset({"architecture", "cpu_model"})
# hwloc fields that follow each rank's own CPU binding, not its node.
_BINDING = ("affinity", "locality")
# How long a worker lets an interrupted wrapper cancel its step and clean up.
STOP_SECONDS = 45
_CANCEL_SECONDS = 15
# An ordinary step of the worker's own job. Never batch, extern or interactive.
_STEP = re.compile(r"0|[1-9][0-9]{0,8}")
_TOKEN = re.compile(r"[0-9a-f]{32}")
_SOURCE = str(Path(__file__).resolve().parents[2])
_ENTRY = "from praxic_evidence.pool.ranks import entry; entry()"
_BOOT = "import sys; sys.path.insert(0,sys.argv.pop(1)); " + _ENTRY
_MPI = re.compile(r"[a-z][a-z0-9_]{0,31}")


def check_mpi(value):
    require(
        value is None or (isinstance(value, str) and _MPI.fullmatch(value)), "Invalid slurm_mpi"
    )


def launch(nodes, cores, mpi):
    """The part of a multi-node launch that can change what a command computes."""
    return {"nodes": nodes, "ranks_per_node": 1, "cpus_per_rank": cores, "mpi": mpi}


def observed_names(policy, task):
    """What each rank of ``task`` observes on its own node."""
    return sorted(observers.selected(policy, task) | (NODE_FACTS & set(policy.record)))


def matched(request):
    """Observed fields that decide reuse of this request, or none if it is never reused."""
    return {} if request["cache"] == "off" else request["conditions"]["match"]


def step_folder(directory, token):
    """The shared staging directory of one claim. A token never names another path."""
    require(isinstance(token, str) and _TOKEN.fullmatch(token), "Invalid step token", "corrupt")
    return Path(directory) / "steps" / token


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
    env = dict(payload.NATIVE_ENVIRONMENT)
    env.update({k: source[k] for k in SRUN_NAMES if k in source})
    return env


def step_arguments(launcher, folder, cond, memory, *, installed=False):
    """srun options for one exclusive step. The step inherits nothing it is not given."""
    nodes, cores = cond["nodes"], cond["cpus_per_rank"]
    args = [
        launcher["executable"],
        f"--nodes={nodes}",
        f"--ntasks={nodes}",
        "--ntasks-per-node=1",
        f"--cpus-per-task={cores}",
        f"--mem={memory}M",
        "--exclusive",
        "--kill-on-bad-exit=1",
        "--export=NONE",
        "--input=none",
        f"--chdir={folder}",
    ]
    if cond["mpi"]:
        args.append(f"--mpi={cond['mpi']}")
    entry = [_ENTRY] if installed else [_BOOT, _SOURCE]
    return [*args, sys.executable, "-I", "-B", "-c", *entry, str(folder)]


def _filtered(source):
    return {k: v for k, v in source.items() if k.startswith(RANK_PREFIXES) or k in RANK_NAMES}


def _observe(spec, folder):
    """Repeat the task observations on this node, bound to this rank's CPUs."""
    names = set(spec["names"])
    facts = {}
    if names - {"spack"}:
        facts = Policy(record=sorted(names - {"spack"})).observe(spec["probes"])
    if "spack" in names:
        from ..instruments import spack

        lock, binary = spec["probes"]["spack"]
        record = spack.collect(Path(lock), Path(binary), include_lock=True)
        # Every rank sees the shared queue at POOL/steps/TOKEN. A different
        # manifest on a remote node must remain independently verifiable.
        Spool(folder.parent.parent).put_blob(canonical(record.pop("spack_lock")))
        facts["spack"] = record
    return facts


def entry():
    """One rank: check, observe, report, then become the command. Never returns normally."""
    folder = Path(sys.argv[1])
    inherited = dict(os.environ)
    try:
        raw = (folder / "command.json").read_bytes()
        data = parse(raw)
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
        elif data["observe"]["names"]:
            try:
                report["observed"] = _observe(data["observe"], folder)
            except Exception as exc:  # noqa: BLE001 - a probe failure is this rank's error
                text = f"observation failed on {report['node']}: {worker._describe(exc)}"
                report["error"] = text[:2048]
    except Exception as exc:  # noqa: BLE001 - one diagnostic line for the step's stderr
        print(f"praxic rank failed: {exc}", file=sys.stderr, flush=True)
        os._exit(127)
    # Publish the complete report under its name at once, and only once.
    name = folder / "ranks" / str(report["rank"])
    draft = name.with_name(f".{report['rank']}.{os.getpid()}")
    try:
        fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical(report))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(draft, name)
        finally:
            os.unlink(draft)
    except OSError as exc:
        print(f"praxic rank report failed: {exc}", file=sys.stderr, flush=True)
        os._exit(127)
    if "error" in report:
        print(report["error"], file=sys.stderr, flush=True)
        os._exit(127)
    # The payload withdraws the command before it reads the reports to stop
    # a step. A rank reported after that read must not start the command.
    try:
        current = (folder / "command.json").read_bytes()
    except OSError:
        current = None
    if current != raw:
        print("praxic rank stopped: the step was withdrawn", file=sys.stderr, flush=True)
        os._exit(127)
    os.chdir(data["cwd"])
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execve(data["executable"], data["argv"], env)
    except OSError as exc:
        print(f"praxic rank exec failed: {capture._os_error(exc)}", file=sys.stderr, flush=True)
        os._exit(127)


def check_report(row):
    """Shape of one rank report, as checked again offline."""
    require(
        isinstance(row, dict)
        and REPORT <= row.keys() <= REPORT | {"error", "observed"}
        and type(row["rank"]) is int
        and row["rank"] >= 0
        and nonempty(row["node"])
        and type(row["local_id"]) is int
        and type(row["job_id"]) is int
        and row["job_id"] > 0
        and (
            row["step_id"] is None
            or (isinstance(row["step_id"], str) and _STEP.fullmatch(row["step_id"]))
        )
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
        and (row.get("error") is None or nonempty(row["error"]))
        and isinstance(row.get("observed", {}), dict),
        "Invalid rank report",
        "corrupt",
    )


def check_observed(row, names, task, programs, blobs):
    """Check each rank's task probes against the evidence it supplied."""
    facts = row["observed"]
    require(
        facts.keys() == set(names)
        and ("architecture" not in facts or nonempty(facts["architecture"]))
        and (facts.get("cpu_model") is None or nonempty(facts["cpu_model"])),
        f"Invalid observation of rank {row['rank']}",
        "corrupt",
    )
    selected = set(names) - NODE_FACTS
    observation = {"facts": {k: facts[k] for k in selected}}
    if "spack" in selected:
        require(blobs is not None, "Missing rank Spack evidence", "corrupt")
        observation["spack_lock"] = facts["spack"]["lock_digest"]
    observers.verify(observation, selected, task, row["affinity"], programs, blobs=blobs)


def complete(ranks, launch, job_id, observe=(), match=None):
    """Why a step's reports do not show one healthy rank on each distinct node, or None.

    Each rank must hold exactly ``cpus_per_rank`` CPUs, report exactly the
    observations in ``observe`` and agree on every field of ``match`` that
    it observed itself.
    """
    nodes, cores = launch["nodes"], launch["cpus_per_rank"]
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
    for r in ranks:
        if len(r["affinity"]) != cores:
            return f"rank {r['rank']} on {r['node']} ran on {len(r['affinity'])} CPUs, not {cores}"
    names = set(observe)
    if any(("observed" in r) != bool(names) or set(r.get("observed", ())) != names for r in ranks):
        return "rank observations differ from the task's observers"
    for path, value in sorted((match or {}).items()):
        root, _, rest = path.partition(".")
        if root not in names or (root == "hwloc" and rest.partition(".")[0] in _BINDING):
            continue
        for r in ranks:
            if canonical(_node(path, _get(r["observed"], path))) != canonical(_node(path, value)):
                return f"rank {r['rank']} on {r['node']} observed a different {path}"
    return None


def _node(path, value):
    """Ranks run on other CPUs than the batch host. Compare what describes the node."""
    if path == "hwloc" and isinstance(value, dict):
        return {k: v for k, v in value.items() if k not in _BINDING}
    return value


def overlap(ranks, window, other, other_window):
    """Why two steps of one job shared a node's CPUs while both ran, or None.

    Windows are ``[srun started, srun ended]`` on the batch host's monotonic
    clock, so they compare only between steps of the same worker.
    """
    if not (
        window and other_window and window[0] < other_window[1] and other_window[0] < window[1]
    ):
        return None
    steps = {(r["job_id"], r["step_id"]) for r in other if r["step_id"] is not None}
    for r in ranks:
        if (r["job_id"], r["step_id"]) in steps:
            return f"rank {r['rank']} reused job step {r['job_id']}.{r['step_id']}"
        for o in other:
            shared = set(r["affinity"]) & set(o["affinity"])
            if o["node"] == r["node"] and o["job_id"] == r["job_id"] and shared:
                return (
                    f"rank {r['rank']} on {r['node']} shared CPUs {sorted(shared)} "
                    "with a concurrent step"
                )
    return None


def refuse(result, problem):
    """Turn a successful step into an output error that names ``problem``."""
    run = dict(result["execution"], status="output_error", outputs={}, error=problem)
    return {**result, "execution": run}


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


def withdraw(folder):
    """No rank that has not passed its final check may start the command any more."""
    try:
        os.unlink(folder / "command.json")
    except FileNotFoundError:
        pass


def _steps(job_id, ranks):
    """Only ordinary steps identified by a report from this job."""
    if not (type(job_id) is int and job_id > 0):
        return set()
    return {
        r["step_id"]
        for r in ranks
        if r.get("job_id") == job_id
        and isinstance(r.get("step_id"), str)
        and _STEP.fullmatch(r["step_id"])
    }


def _cancel(launcher, job_id, steps, env, *, clusters=()):
    """Return only the steps whose cancellation Slurm acknowledged."""
    cancelled = set()
    tool = Path(launcher["executable"]).with_name("scancel")
    if not steps or not tool.is_absolute() or not os.access(tool, os.X_OK):
        return set()
    for step in sorted(steps):
        try:
            reply = subprocess.run(
                [str(tool), *clusters, "--quiet", f"{job_id}.{step}"],
                check=False,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_CANCEL_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if reply.returncode == 0:
            cancelled.add(step)
    return cancelled


def release(folder, launcher, job_id, nodes, env, *, cancel=True, clusters=()):
    """Stop what a dead or killed wrapper left behind, then remove its directory.

    The worker calls this after its payload ended without cleaning up, and a
    peer calls it for a lost worker. ``cancel=False`` when the job has ended.
    Failed cancellations leave the reports for later recovery. Return True
    only when we removed the directory.
    """
    folder = Path(folder)
    if not folder.exists():
        return False
    withdraw(folder)
    if cancel:
        steps = _steps(job_id, _reports(folder, nodes))
        if steps - _cancel(launcher, job_id, steps, env, clusters=clusters):
            return False
    worker._remove(str(folder))
    return True


def run(
    blobs,
    directory,
    request,
    attempt,
    cpus,
    devices,
    *,
    job_id,
    memory,
    srun_env,
    observe=None,
    limits=None,
    thread_variables=None,
    grace_ns=None,
    installed=False,
):
    """The multi-node counterpart of payload.run, from the worker's batch host.

    ``directory`` is the shared pool. Every rank must see the same path.
    ``observe`` names the observations each rank repeats and their probes.
    The result adds ``ranks`` and ``step_window``, the batch-host monotonic
    interval from just before ``srun`` started until it ended, or None if
    it never started.
    """
    cond = request["conditions"]["launch"]
    launcher = request["launcher"]
    observe = observe or {"names": [], "probes": {}}
    folder = step_folder(directory, attempt["id"])
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    folder.mkdir(mode=0o700)
    window, cancelled = [], set()
    clean = False

    def stop():
        # Runs with stop signals blocked, before srun is killed.
        withdraw(folder)
        steps = _steps(job_id, _reports(folder, cond["nodes"]))
        cancelled.update(_cancel(launcher, job_id, steps, srun_env))

    try:
        (folder / "ranks").mkdir(mode=0o700)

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
            data.update(environment=request["environment"], cwd=staging, observe=observe)
            (folder / "command.json").write_bytes(canonical(data))
            args = step_arguments(launcher, folder, cond, memory, installed=installed)
            window.append(time.monotonic_ns())
            return args, launcher["executable"], srun_env, stop

        result = payload.run(
            blobs,
            request,
            attempt,
            cpus,
            devices,
            staging_root=folder,
            command=command,
            limits=limits,
            thread_variables=thread_variables,
            grace_ns=grace_ns,
        )
        run_fields = result["execution"]
        if window:
            started = run_fields.get("started_monotonic_ns")
            if started is not None:
                window.append(started + run_fields["elapsed_ns"])
            else:
                window.append(time.monotonic_ns())
        # srun has ended or was killed. A late rank must not start the command.
        withdraw(folder)
        ranks = _reports(folder, cond["nodes"])
        clean = True
        if run_fields["status"] in ("timeout", "interrupted", "worker_error"):
            pending = _steps(job_id, ranks) - cancelled
            clean = not pending - _cancel(launcher, job_id, pending, srun_env)
        if run_fields["status"] == "succeeded" and (
            problem := complete(ranks, cond, job_id, observe["names"], matched(request))
        ):
            result = refuse(result, problem)
        result["ranks"] = ranks
        result["step_window"] = window or None
        return result
    finally:
        if clean:
            worker._remove(str(folder))
        else:
            withdraw(folder)
