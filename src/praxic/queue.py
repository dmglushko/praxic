"""Foreground scheduling of trusted local scripts and workflows."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from ._evidence import complete_report, load_json
from .config import load_config
from .driver import _sigterm_as_exit
from .engine import detect_gpus
from .memory import MemoryProbe
from .workflow import load_workflow

_JOB_DEFAULTS = dict(cores=1, memory_mb=0, gpus=0, retries=0, priority=0)
_GPU_ENV = ("CUDA_VISIBLE_DEVICES", "SLURM_STEP_GPUS", "SLURM_JOB_GPUS", "SLURM_GPUS_ON_NODE", "SLURM_JOB_ID")


def _fields(obj, allowed, where):
    if not isinstance(obj, dict):
        raise ValueError(f"{where} must be an object")
    if extra := obj.keys() - set(allowed):
        raise ValueError(f"{where}: unknown fields {sorted(extra)}")


def _integer(value, name, minimum=1):
    if type(value) is not int or (minimum is not None and value < minimum):
        raise ValueError(f"invalid {name}: {value!r}")
    return value


def _ids(values):
    if not isinstance(values, (tuple, list)) or any(
        type(item) not in (str, int) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./-]*", str(item))
        or str(item) == "NoDevFiles" for item in values
    ):
        raise ValueError("invalid gpu_ids")
    ids = list(map(str, values))
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate gpu_ids")
    return ids


def _limits(limits, cores, memory_mb, gpu_ids, machine):
    _fields(limits, ("cores", "memory_mb", "gpu_ids"), "limits")
    if any(v is None for v in limits.values()):
        raise ValueError("limits cannot be null")
    cpu_count = len(os.sched_getaffinity(0))
    if slurm := os.environ.get("SLURM_CPUS_PER_TASK"):
        cpu_count = min(cpu_count, _integer(int(slurm), "SLURM_CPUS_PER_TASK"))
    memory = MemoryProbe.detect().limit
    mb = memory // (1024 * 1024) if memory is not None else None
    for key, value in (("SLURM_MEM_PER_NODE", 1), ("SLURM_MEM_PER_CPU", cpu_count)):
        if os.environ.get(key):
            cap = _integer(int(os.environ[key]), key, 0) * value
            if cap:
                mb = min(mb, cap) if mb is not None else cap
    visible = _ids(detect_gpus()) if any(k in os.environ for k in _GPU_ENV) else None
    for source in (machine, dict(cores=cores, memory_mb=memory_mb, gpu_ids=gpu_ids), limits):
        if source.get("cores") is not None:
            cpu_count = min(cpu_count, _integer(source["cores"], "cores"))
        if source.get("memory_mb") is not None:
            cap = _integer(source["memory_mb"], "memory_mb", 0)
            mb = min(mb, cap) if mb is not None else cap
        if source.get("gpu_ids") is not None:
            requested = _ids(source["gpu_ids"])
            if visible is not None and not set(requested).issubset(visible):
                raise ValueError("gpu_ids outside visible allocation")
            visible = requested
    return dict(cores=cpu_count, memory_mb=mb or 0, gpu_ids=visible or [])


def _configuration_digest(settings) -> str:
    # Hash effective values without writing paths or account data to the queue.
    data = json.dumps(settings.values, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _report_digest(output: str, *, require_complete: bool = False) -> str | None:
    report = Path(output) / "report.json"
    if not report.is_file() or report.is_symlink():
        if require_complete:
            raise ValueError("missing workflow report")
        return None
    if require_complete:
        raw = report.read_bytes()
        complete_report(raw)
        return hashlib.sha256(raw).hexdigest()
    return _file_digest(report)


def _file_digest(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"missing file {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _declared_files(job, base):
    """Rediscover workflow members on every check, including redirected module roots."""
    if "workflow" in job:
        workflow = load_workflow(job["workflow"])
        files = {workflow.path}
        for module in workflow.modules.values():
            files.update(module.root / name for name in module.files)
        files.update(workflow.path.parent / spec["path"] for spec in workflow.inputs.values())
    else:
        files = {base / name for name in job.get("inputs", [])}
    return {str(path): _file_digest(path) for path in sorted(files)}


def _plan_target(job, base, digest):
    name = job["id"]
    if ("script" in job) == ("workflow" in job):
        raise ValueError(f"{name}: expected exactly one of script or workflow")
    if "script" in job:
        script = job["script"]
        if not isinstance(script, str) or Path(script).is_absolute() or not script.endswith(".py"):
            raise ValueError(f"{name}: expected relative .py script")
        inputs = job.get("inputs", [])
        if not isinstance(inputs, list) or any(
            not isinstance(item, str) or not item or Path(item).is_absolute() for item in inputs
        ):
            raise ValueError(f"{name}: inputs must be a list of relative file paths")
        target = (base / script).resolve()
        job["script"] = str(target)
        job["script_sha256"] = _file_digest(target)
        # Keep the fingerprint of legacy script-only plans unchanged.
        digest.update(str(target).encode())
        digest.update(bytes.fromhex(job["script_sha256"]))
    else:
        if "inputs" in job:
            raise ValueError(f"{name}: declare workflow inputs in the workflow itself")
        workflow = job["workflow"]
        if not isinstance(workflow, str) or not workflow or Path(workflow).is_absolute():
            raise ValueError(f"{name}: expected relative workflow JSON or directory")
        target = base / workflow
        if not target.is_dir() and (target.suffix.lower() != ".json" or not target.is_file()):
            raise ValueError(f"{name}: expected workflow JSON file or directory at {target}")
        job["workflow"] = str(target)
    if files := _declared_files(job, base):
        job["files_sha256"] = files
        digest.update(json.dumps(files, sort_keys=True).encode())


def plan_queue(plan: str | Path, *, cores: int | None = None, memory_mb: int | None = None,
               gpu_ids: Sequence[str | int] | None = None) -> dict[str, Any]:
    """Validate a version 1 plan without importing or executing job code."""
    path = Path(plan).absolute()
    raw = load_json(path.read_bytes())
    _fields(raw, ("version", "limits", "jobs"), "plan")
    if _integer(raw.get("version"), "version") != 1:
        raise ValueError("expected queue version 1")
    settings = load_config()
    configuration = _configuration_digest(settings)
    limits = _limits(raw.get("limits", {}), cores, memory_mb, gpu_ids, settings.queue_limits())
    jobs = raw.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("jobs must be a nonempty list")
    graph = {}
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode())
    digest.update(bytes.fromhex(configuration))
    for job in jobs:
        _fields(job, (*_JOB_DEFAULTS, "id", "script", "workflow", "inputs", "depends_on", "timeout_s"), "job")
        name = job.get("id")
        if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w.-]*", name) or name in graph:
            raise ValueError(f"invalid or duplicate job id {name!r}")
        _plan_target(job, path.parent, digest)
        deps = job.setdefault("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ValueError(f"{name}: expected a depends_on list of ids")
        graph[name] = deps
        for key, default in _JOB_DEFAULTS.items():
            value = _integer(job.setdefault(key, default), key, None if key == "priority" else default)
            cap = len(limits["gpu_ids"]) if key == "gpus" else limits.get(key)
            if cap is not None and value > cap:
                raise ValueError(f"{name}: {key} request {value} exceeds limit {cap}")
        if "timeout_s" in job:
            t = job["timeout_s"]
            if type(t) not in (int, float) or not 0 < t <= sys.float_info.max:
                raise ValueError(f"{name}: invalid timeout_s")
    for name, deps in graph.items():
        if missing := set(deps) - graph.keys():
            raise ValueError(f"{name}: missing prerequisites {sorted(missing)}")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise ValueError(f"dependency cycle: {exc.args[1]}") from exc
    return dict(version=1, plan=str(path), fingerprint=digest.hexdigest(), configuration_sha256=configuration,
                limits=limits, jobs=jobs)


@dataclass
class _Running:
    process: subprocess.Popen
    deadline: float
    terminating: bool = False


def _signal(proc, sig):
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, sig)


def _launch(job, directory):
    directory.mkdir(parents=True)
    job["output"] = str(directory / "run")
    job["stdout"] = str(directory / "stdout.log")
    job["stderr"] = str(directory / "stderr.log")
    command = (["-m", "praxic", "workflow", "run", job["workflow"]]
               if "workflow" in job else [job["script"]])
    argv = ["taskset", "--cpu-list", ",".join(map(str, job["cpu_ids"])),
            sys.executable, *command, "--cores", str(job["cores"]), "--out", job["output"], "--json"]
    env = dict(os.environ, CUDA_VISIBLE_DEVICES=",".join(job["gpu_ids"]))
    with open(job["stdout"], "wb") as stdout, open(job["stderr"], "wb") as stderr:
        proc = subprocess.Popen(argv, stdout=stdout, stderr=stderr, stdin=subprocess.DEVNULL,
                                env=env, start_new_session=True)
    return _Running(proc, time.monotonic() + job.get("timeout_s", math.inf))


def queue_status(directory: str | Path) -> dict[str, Any]:
    """Read an atomic status snapshot, including all attempt events."""
    status = json.loads((Path(directory) / "status.json").read_text(encoding="utf-8"))
    if not isinstance(status, dict) or status.get("version") != 1 or not isinstance(status.get("jobs"), list):
        raise ValueError("invalid queue status")
    return status


def run_queue(plan: str | Path, out: str | Path, *, cores: int | None = None,
              memory_mb: int | None = None, gpu_ids: Sequence[str | int] | None = None,
              resume_from: str | Path | None = None) -> dict[str, Any]:
    """Run a trusted plan in a new directory, optionally reusing previous successes."""
    status = plan_queue(plan, cores=cores, memory_mb=memory_mb, gpu_ids=gpu_ids)
    root = Path(out).absolute()
    limits = status["limits"]
    cpus = sorted(os.sched_getaffinity(0))[:limits["cores"]]
    jobs = {j["id"]: j for j in status["jobs"]}
    order = sorted(jobs.values(), key=lambda j: -j["priority"])
    active: dict[str, _Running] = {}
    status.update(state="running", events=[], out=str(root))
    for job in order:
        job.update(state="pending", attempts=0, reason="waiting for admission")
    if resume_from is not None:
        previous = queue_status(resume_from)
        if previous.get("fingerprint") != status["fingerprint"]:
            raise ValueError("resume requires the same queue plan, scripts, workflows, inputs and configuration")
        status["resume_from"] = str(Path(resume_from).absolute())
        prior = {j["id"]: j for j in previous["jobs"]}
        graph = {name: job["depends_on"] for name, job in jobs.items()}
        for name in TopologicalSorter(graph).static_order():
            old = prior[name]
            if (old["state"] == "succeeded" and Path(old["output"]).is_dir()
                    and old.get("script_sha256") == jobs[name].get("script_sha256")
                    and old.get("files_sha256") == jobs[name].get("files_sha256")
                    and ("workflow" not in jobs[name] or old.get("report_sha256"))
                    and old.get("report_sha256") == _report_digest(old["output"])
                    and all(jobs[d]["state"] == "succeeded" for d in graph[name])):
                jobs[name].update(state="succeeded", reason="reused previous success", output=old["output"],
                                  report_sha256=old.get("report_sha256"))
    root.mkdir(parents=True, exist_ok=False)

    def save():
        tmp = root / ".status.tmp"
        tmp.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
        tmp.replace(root / "status.json")

    def change(job, state, reason):
        job.update(state=state, reason=reason)
        status["events"].append(dict(time=time.time(), id=job["id"], attempt=job["attempts"],
                                     state=state, reason=reason))
        save()

    def failure(job, reason):
        if job["attempts"] <= job["retries"]:
            change(job, "pending", f"{reason}, retry scheduled")
        else:
            change(job, "failed", reason)

    def changed(job):
        try:
            if "script" in job and _file_digest(Path(job["script"])) != job["script_sha256"]:
                return "script changed after planning"
            if _declared_files(job, Path(status["plan"]).parent) != job.get("files_sha256", {}):
                return "workflow or declared inputs changed after planning"
            if _configuration_digest(load_config()) != status["configuration_sha256"]:
                return "configuration changed after planning"
        except (OSError, ValueError) as exc:
            return f"unable to recheck job files or configuration: {exc}"
        return None

    def collect():
        for name, run in list(active.items()):
            job = jobs[name]
            proc = run.process
            # Leave the leader unreaped until after signaling its group to prevent PID reuse.
            exited = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if not exited:
                if time.monotonic() < run.deadline:
                    continue
                if not run.terminating:
                    _signal(proc, signal.SIGTERM)
                    run.terminating = True
                    run.deadline = time.monotonic() + 1
                    change(job, "running", "timeout, terminating")
                    continue
            if run.terminating:
                _signal(proc, signal.SIGKILL)
            code = proc.wait()
            del active[name]
            job["returncode"] = code
            if run.terminating:
                failure(job, "timeout")
            elif code:
                failure(job, f"exit {code}")
            elif reason := changed(job):
                change(job, "failed", reason)
            else:
                try:
                    report = _report_digest(job["output"], require_complete="workflow" in job)
                except (ValueError, OSError) as exc:
                    failure(job, f"invalid saved run: {exc}")
                    continue
                job["report_sha256"] = report
                change(job, "succeeded", "exit 0")

    def admit():
        free_cpus, free_gpus = cpus.copy(), limits["gpu_ids"].copy()
        free_mb = limits["memory_mb"]
        for name in active:
            running = jobs[name]
            free_mb -= running["memory_mb"]
            for cpu in running["cpu_ids"]:
                free_cpus.remove(cpu)
            for gpu in running["gpu_ids"]:
                free_gpus.remove(gpu)
        for job in order:
            if job["state"] != "pending":
                continue
            deps = job["depends_on"]
            if failed := [d for d in deps if jobs[d]["state"] in ("failed", "blocked")]:
                change(job, "blocked", f"failed prerequisite {failed[0]}")
                continue
            if waiting := [d for d in deps if jobs[d]["state"] != "succeeded"]:
                reason = f"waiting for prerequisite {waiting[0]}"
                if job["reason"] != reason:
                    change(job, "pending", reason)
                continue
            n, g, mb = job["cores"], job["gpus"], job["memory_mb"]
            short = [key for key, available in (("cores", len(free_cpus)), ("gpus", len(free_gpus)),
                                                ("memory_mb", free_mb)) if job[key] > available]
            if short:
                reason = "waiting for " + ", ".join(short)
                if job["reason"] != reason:
                    change(job, "pending", reason)
                continue
            name = job["id"]
            job.update(cpu_ids=free_cpus[:n], gpu_ids=free_gpus[:g], attempts=job["attempts"] + 1)
            job.pop("returncode", None)
            try:
                if reason := changed(job):
                    change(job, "failed", reason)
                    continue
                active[name] = _launch(job, root / "jobs" / name / str(job["attempts"]))
            except OSError as exc:
                failure(job, f"launch error: {exc}")
                continue
            del free_cpus[:n], free_gpus[:g]
            free_mb -= mb
            change(job, "running", f"started pid {active[name].process.pid}")

    save()
    with _sigterm_as_exit():
        try:
            while active or any(j["state"] == "pending" for j in order):
                collect()
                admit()
                if active:
                    time.sleep(0.02)
        except BaseException:
            for run in active.values():
                _signal(run.process, signal.SIGTERM)
            if active:
                time.sleep(1)
            for name, run in active.items():
                _signal(run.process, signal.SIGKILL)
                run.process.wait()
                jobs[name].update(state="interrupted", reason="queue interrupted")
            status["state"] = "interrupted"
            save()
            raise
    status["state"] = "succeeded" if all(j["state"] == "succeeded" for j in order) else "failed"
    save()
    return status
