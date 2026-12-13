"""Reviewed Slurm arrays for trusted typed workflows. No scheduler client."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from ._choices import labels_digest, value_digest
from ._evidence import complete_report, is_number, load_json
from ._format import REPORT_FORMAT_VERSION, _validate_hex64
from ._launch_control import workflow_budget
from .bundle import descriptor_object_name
from .config import load_config, new_config, validate_config
from .driver import Compare
from .engine import detect_gpus
from .hashing import blake3_file
from .impact import snapshot_workflow
from .memory import MiB
from .records import encode
from .report import BranchResult, ExperimentReport, StageTrace
from .resources import parse_memory_size, time_seconds
from .workflow import load_workflow, run_workflow


def _encode(data):
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()


def _write(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _read(path):
    _require(not path.is_symlink() and path.is_file(), f"Expected regular file {path}")
    return path.read_bytes()


def _directory(path):
    _require(not path.is_symlink() and path.is_dir(), f"Expected directory {path}")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _settings():
    # Resolve the same lock policy on the submission host and in the allocation.
    return load_config(env={**os.environ, "SLURM_JOB_ID": "array"})


def _plan(w, settings, resources):
    _require(w.sweeps, "Expected a workflow with sweep axes")
    _require(settings.get("execution.max_branches") is None, "Remove execution.max_branches before rendering")
    # Use the same typed bounds, time syntax and directive checks as the settings editor.
    validate_config({
        **new_config("machine"),
        "slurm": {k: resources[k] for k in ("cpus", "gpus", "mem", "time")} |
                 {"workers": resources["max_concurrent"]},
        "launch": {"max_new_stage_executions": resources["max_new_stage_executions"]},
        "machine": {k: resources[k] for k in ("account", "partition") if resources[k] is not None},
    })
    cpus = settings.cores(resources["cpus"])
    mem = parse_memory_size(resources["mem"])
    seconds = time_seconds(resources["time"])
    cap = settings.get("machine.memory_mb")
    devices = settings.get("machine.gpu_ids")
    _require(cap is None or mem <= cap * MiB, "Requested memory exceeds machine.memory_mb")
    _require(devices is None or resources["gpus"] <= len(devices), "Requested GPUs exceed machine.gpu_ids")
    for name, module in w.modules.items():
        r = module.resources
        count = r.get("cpus", 1)
        memory = (
            parse_memory_size(r["mem"]) if "mem" in r else count * parse_memory_size(r.get("mem_per_cpu", "0"))
        )
        _require(
            count <= cpus and r.get("gpus", 0) <= resources["gpus"] and memory <= mem
            and time_seconds(r.get("time", "0")) <= seconds,
            f"Allocation too small for node {name}",
        )
    axes = []
    for name, values in w.sweeps.items():
        labels = list(Compare(values, name=name).labels)
        axes.append({"name": name, "labels": labels, "values": values, "labels_digest": labels_digest(labels)})
    return {
        "format": "praxic-slurm-workflow",
        "version": 1,
        "workflow": str(w.path.resolve()),
        "cwd": str(Path.cwd()),
        "settings_sha256": settings.fingerprint(),
        "snapshot": snapshot_workflow(w),
        # Request identities use BLAKE3, whereas impact snapshots use SHA-256.
        "input_ids": {f"inputs.{k}": blake3_file(w.path.parent / v["path"]) for k, v in w.inputs.items()},
        "resources": resources,
        "axes": axes,
        "tasks": w.branches,
        "labels": w.labels,
        "metrics": w.metrics,
        "workflow_sha256": _digest(_read(w.path)),
        "configuration": settings.experiment_record(
            settings.experiment_options(),
            cores=cpus,
            bundle=settings.get("cache.bundle", "outputs"),
            verify_hashes=settings.get("cache.verify_hashes"),
        ),
    }


def render_workflow(
    workflow, *, out, cpus=None, mem=None, time=None, gpus=None, max_concurrent=None,
    max_new_stage_executions=None, partition=None, account=None
):
    """Write a manifest, its checksum and a single sbatch script. Never submit."""
    settings = _settings()
    resources = {}
    for key, value, setting in (
        ("cpus", cpus, "slurm.cpus"), ("mem", mem, "slurm.mem"), ("time", time, "slurm.time"),
        ("gpus", gpus, "slurm.gpus"), ("max_concurrent", max_concurrent, "slurm.workers"),
        ("max_new_stage_executions", max_new_stage_executions, "launch.max_new_stage_executions"),
        ("partition", partition, "machine.partition"), ("account", account, "machine.account"),
    ):
        resources[key] = settings.get(setting) if value is None else value
        if resources[key] is None and key not in ("account", "partition"):
            raise ValueError(f"Supply --{key.replace('_', '-')} or set {setting}")
    plan = _plan(load_workflow(workflow), settings, resources)
    root = Path(out).absolute()
    raw = _encode(plan)
    digest = _digest(raw)
    options = {
        "nodes": 1,
        "ntasks": 1,
        "cpus-per-task": resources["cpus"],
        "time": resources["time"],
        "mem": resources["mem"],
        "partition": resources["partition"],
        "account": resources["account"],
        "gpus": resources["gpus"] or None,
        "array": f"0-{plan['tasks'] - 1}%{resources['max_concurrent']}",
    }
    script = "#!/bin/bash\n" + "".join(f"#SBATCH --{k}={v}\n" for k, v in options.items() if v is not None)
    command = [sys.executable, "-P", "-m", "praxic", "cluster", "worker", str(root), "--expect-manifest", digest]
    _require(all(not re.search(r"[\r\n\x00]", s) for s in [plan["cwd"], *command]), "Invalid script path")
    script += f"set -euo pipefail\ncd -- {shlex.quote(plan['cwd'])}\n"
    script += "exec " + shlex.join(command) + ' --index "${SLURM_ARRAY_TASK_ID:?missing array index}"\n'
    root.mkdir(mode=0o700, parents=True)
    (root / "tasks").mkdir()
    _write(root / "manifest.json", raw)
    _write(root / "manifest.sha256", (digest + "\n").encode())
    _write(root / "array.sh", script.encode())
    (root / "array.sh").chmod(0o700)
    return {
        "status": "rendered",
        "tasks": plan["tasks"],
        "manifest_sha256": digest,
        "script": str(root / "array.sh"),
    }


def _open(root, expected=None):
    _directory(root)
    _directory(root / "tasks")
    raw = _read(root / "manifest.json")
    digest = _digest(raw)
    _require(
        _read(root / "manifest.sha256") == (digest + "\n").encode() and expected in (None, digest),
        "Manifest changed",
    )
    try:
        plan = load_json(raw)
        _require(
            plan["format"] == "praxic-slurm-workflow" and type(plan["version"]) is int and plan["version"] == 1
            and type(plan["tasks"]) is int and plan["tasks"] > 0
            and isinstance(plan["cwd"], str) and os.path.isabs(plan["cwd"])
            and isinstance(plan["workflow"], str) and os.path.isabs(plan["workflow"]),
            "Invalid manifest",
        )
        workflow, resources = plan["workflow"], plan["resources"]
    except (KeyError, TypeError, RecursionError) as exc:
        raise ValueError("Invalid manifest") from exc
    if str(Path.cwd()) != plan["cwd"]:
        reason = f"Run from the render working directory {plan['cwd']!r}. Current directory is {str(Path.cwd())!r}."
        return plan, digest, None, None, reason
    try:
        settings = _settings()
        if settings.fingerprint() != plan["settings_sha256"]:
            return plan, digest, None, None, "Effective Praxic settings changed since rendering."
        w = load_workflow(workflow)
        current = _plan(w, settings, resources)
        if _encode(current) != raw:
            fields = [key for key, value in current.items() if key not in plan or _encode(value) != _encode(plan[key])]
            detail = ", ".join(fields) or "manifest encoding or extra fields"
            return plan, digest, None, None, f"Rendered workflow plan differs in {detail}."
    except (OSError, ValueError, OverflowError) as exc:
        return plan, digest, None, None, f"Cannot recheck workflow or settings: {exc}"
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid manifest") from exc
    return plan, digest, settings, w, None


def _point(plan, index):
    _require(type(index) is int and 0 <= index < plan["tasks"], "Invalid task index")
    decisions = []
    values = {}
    for axis in reversed(plan["axes"]):
        labels = axis["labels"]
        index, offset = divmod(index, len(labels))
        name = axis["name"]
        values[name] = axis["values"][offset]
        decisions.append(
            {
                "name": name,
                "index": offset,
                "label": labels[offset],
                "options": len(labels),
                "labels_digest": axis["labels_digest"],
                "value_digest": value_digest(values[name]),
            }
        )
    decisions.reverse()
    return {d["name"]: d["label"] for d in decisions}, values, decisions


def _same(actual, expected):
    # JSON equality with types preserved (in particular True, 1 and 1.0).
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _duration(value):
    return is_number(value) and 0 <= value <= sys.float_info.max


def _stage(task, w, stage, values, objects, cache):
    name = stage["stage"]
    module = w.modules[name]
    given = w.nodes[name].get("settings", {})
    resolved = module.resolve_settings({
        k: values[v["sweep"]] if isinstance(v, dict) else v for k, v in given.items()
    })
    _require(
        stage["dry_run"] is False
        and type(stage["cached"]) is bool and type(stage["reused"]) is bool
        and not (stage["cached"] and stage["reused"])
        and _same(stage["settings"], resolved)
        and stage["outputs"].keys() == stage["content_ids"].keys() == module.outputs.keys()
        and stage["cache_mode"] == cache.get("mode", "use")
        and (_validate_hex64(stage["request_key"]) if stage["cache_mode"] in ("use", "refresh")
             else stage["request_key"] is None)
        and _duration(stage["wall_time_s"])
        and (stage["time_s"] is None or _duration(stage["time_s"]))
        and (stage["max_rss_kb"] is None or (type(stage["max_rss_kb"]) is int and stage["max_rss_kb"] >= 0))
        and isinstance(stage["warnings"], list) and all(isinstance(v, str) for v in stage["warnings"]),
        f"Invalid stage {name}",
    )
    for port, spec in module.outputs.items():
        artifact = stage["outputs"][port]
        desc = artifact["$artifact"]
        obj = descriptor_object_name(desc)
        _require(
            artifact.keys() == {"$artifact"}
            and desc["stage"] == name and desc["name"] == port
            and desc["content_id"] == stage["content_ids"][port]
            and desc["request_key"] == stage["request_key"]
            and desc["cached"] is stage["cached"]
            and desc["location"] in ("cache", "ephemeral")
            and isinstance(desc["path"], str)
            and type(desc["size_bytes"]) is int and desc["size_bytes"] >= 0
            and obj is not None and obj == desc["object"] == desc["content_id"] + spec.ext
            and desc["ext"] == spec.ext,
            f"Inconsistent artifact {name}.{port}",
        )
        if cache["bundle"] == "stages" or f"{name}.{port}" in w.artifacts.values():
            _directory(task / "objects")
            path = task / "objects" / obj
            _require(
                not path.is_symlink() and path.is_file()
                and path.stat().st_size == desc["size_bytes"]
                and (obj in objects or blake3_file(path) == desc["content_id"]),
                f"Missing or corrupt artifact {name}.{port}",
            )
            objects[obj] = path

    # Workflow module metadata is plain JSON on the artifact. Compare its
    # encoding instead of letting a saved tag invoke a registered constructor.
    fields = dict(stage)
    status = fields.pop("status")
    first = next(iter(stage["outputs"].values()))["$artifact"]
    for key in ("info", "execution"):
        data = first[key]
        _require(isinstance(data, dict) and _same(stage[key], encode(data, strict=True)), f"Invalid stage {key}")
        fields[key] = data
    trace = StageTrace(**fields)
    _require(status == trace.status and _same(trace.execution["exit_code"], 0)
             and _same(trace.execution["wall_time_s"], trace.wall_time_s)
             and _same(trace.execution["max_rss_kb"], trace.max_rss_kb),
             f"Inconsistent execution for {name}")
    return trace


def _verify(task, plan, w, index, raw):
    """Check a selected run in its original index space without decoding records."""
    try:
        return _verify_point(task, plan, w, index, load_json(raw))
    except (TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
        raise ValueError(f"Malformed report for task {index}") from exc


def _verify_point(task, plan, w, index, report):
    select, values, decisions = _point(plan, index)
    snapshot = plan["snapshot"]
    (branch,) = report["branches"]
    expected = {
        "saved_run": True,
        "format_version": REPORT_FORMAT_VERSION,
        "dry_run": False,
        "branch_count": 1,
        "selection": {k: [v] for k, v in select.items()},
        "configuration": plan["configuration"],
        "workflow_evidence": {"status": "stable", "snapshot_id": snapshot["id"]},
    }
    identity = {"index": index, "choices": select, "choice_values": values, "decisions": decisions, "error": None}
    for record, fields in ((report, expected), (branch, identity)):
        for key, value in fields.items():
            _require(_same(record[key], value), f"Invalid task {index} {key}")
    _require(
        not {"branch_limit", "max_branches"} & report.keys()
        and "dry_run_stopped" not in branch and branch.get("dry_run", False) is False
        and _duration(report["total_wall_time_s"]) and _duration(branch["wall_time_s"])
        and isinstance(branch["stages"], list)
        and [s["stage"] for s in branch["stages"]] == list(w.order),
        "Incomplete task",
    )
    _require(_read(task / "workflow-snapshot.json") == _encode(snapshot), "Wrong task snapshot")
    objects = {}
    stages = {}
    files = dict(plan["input_ids"])
    for stage in branch["stages"]:
        trace = _stage(task, w, stage, values, objects, plan["configuration"]["cache"])
        bindings = w.nodes[trace.stage].get("inputs", {})
        inputs = {k: [files[r] for r in ref] if isinstance(ref, list) else files[ref] for k, ref in bindings.items()}
        _require(trace.request_identity["inputs"] == inputs, f"Inconsistent inputs for {trace.stage}")
        files.update({f"{trace.stage}.{k}": cid for k, cid in trace.content_ids.items()})
        stages[trace.stage] = trace
    outputs = branch["outputs"]
    fixed = {**values, **w.labels}
    _require(
        outputs.keys() == fixed.keys() | w.metrics.keys() | w.artifacts.keys()
        and all(_same(outputs[k], v) for k, v in fixed.items()),
        "Invalid task outputs",
    )
    for key, ref in w.metrics.items():
        node, metric = ref.split(".")
        _require(is_number(outputs[key]) and _same(outputs[key], stages[node].info[metric]),
                 f"Inconsistent metric {key}")
    for key, ref in w.artifacts.items():
        node, port = ref.split(".")
        _require(_same(outputs[key], stages[node].outputs[port]), f"Inconsistent artifact {key}")
    view = BranchResult(index, values, select, list(stages.values()), result=outputs, wall_time_s=branch["wall_time_s"])
    totals = ExperimentReport([view], report["total_wall_time_s"])
    _require(totals.cache_misses <= plan["resources"]["max_new_stage_executions"], "Exceeded stage budget")
    for key in ("cache_hits", "cache_misses", "reused", "warnings"):
        _require(_same(report[key], getattr(totals, key)), f"Inconsistent {key}")
    return report, view, objects


@contextmanager
def _allocation(resources, settings, index):
    _require(os.getenv("SLURM_ARRAY_TASK_ID", str(index)) == str(index), "Wrong Slurm array index")
    cpus = resources["cpus"]
    _require(len(os.sched_getaffinity(0)) >= cpus, "Insufficient CPU affinity")
    _require(int(os.getenv("SLURM_CPUS_PER_TASK", cpus)) >= cpus, "Insufficient Slurm CPUs")
    for key, multiplier in (("SLURM_MEM_PER_NODE", 1), ("SLURM_MEM_PER_CPU", cpus)):
        limit = int(os.getenv(key, "0"))
        _require(limit == 0 or limit * multiplier * MiB >= parse_memory_size(resources["mem"]),
                 f"Insufficient {key}")
    count = resources["gpus"]
    previous = os.environ.get("CUDA_VISIBLE_DEVICES")
    devices = []
    if count:
        _require(int(os.getenv("SLURM_GPUS_ON_NODE", count)) >= count, "Insufficient Slurm GPUs")
        allowed = settings.get("machine.gpu_ids")
        visible = dict.fromkeys(detect_gpus())
        devices = [gpu for gpu in visible if allowed is None or gpu in allowed][:count]
        _require(len(devices) == count, "Insufficient visible GPUs within machine limits")
    try:
        os.environ["CUDA_VISIBLE_DEVICES"] = ",".join(devices)
        yield
    finally:
        if previous is None:
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
        else:
            os.environ["CUDA_VISIBLE_DEVICES"] = previous


@contextmanager
def _attempt(root, index):
    task = root / "tasks" / str(index)
    task.mkdir()
    try:
        yield task
    except BaseException:
        # Keep diagnostics outside the inventory. Only this worker owns the claim.
        failed = root / "failed"
        failed.mkdir(exist_ok=True)
        _directory(failed)
        archive = Path(tempfile.mkdtemp(dir=failed, prefix=f"{index}-"))
        task.rename(archive / "task")
        raise


def run_worker(directory, *, index, expect_manifest=None):
    """Run one trusted workflow point in a fresh task directory and seal its receipt."""
    root = Path(directory)
    plan, digest, settings, w, reason = _open(root, expect_manifest)
    _require(w is not None, reason)
    select, _, _ = _point(plan, index)
    r = plan["resources"]
    with _allocation(r, settings, index), _attempt(root, index) as task:
        with workflow_budget(r["max_new_stage_executions"]) as control:
            run_workflow(
                w,
                settings=settings,
                cores=r["cpus"],
                select=select,
                expected_snapshot=plan["snapshot"]["id"],
                cache_dir=task / "cache",
                out=task,
            )
        raw = _read(task / "report.json")
        _verify(task, plan, w, index, raw)
        _, _, _, current, reason = _open(root, digest)
        _require(current is not None, f"Recheck after execution failed. {reason}")
        receipt = {"manifest_sha256": digest, "index": index, "report_sha256": _digest(raw)}
        _write(task / "receipt.json", _encode(receipt))
    return {"status": "complete", "index": index, "selection": select, "new_stage_executions": control.used}


def _inventory(root, *, collect=False):
    plan, digest, _, w, reason = _open(root)
    changed = w is None
    total = plan["tasks"]
    counts = {"complete": 0, "missing": total, "changed": 0, "invalid": 0}
    tasks, reports, objects = [], {}, {}
    for task in sorted((root / "tasks").iterdir()):
        entry = {"task": task.name}
        state = "invalid"
        try:
            index = int(task.name)
            _require(str(index) == task.name and 0 <= index < total, "Unexpected task")
            counts["missing"] -= 1
            _directory(task)
            receipt = load_json(_read(task / "receipt.json"))
            raw = _read(task / "report.json")
            _require(
                receipt["manifest_sha256"] == digest
                and type(receipt["index"]) is int
                and receipt["index"] == index
                and _validate_hex64(receipt["report_sha256"]),
                "Wrong receipt",
            )
            if changed:
                state = "changed"
            elif receipt["report_sha256"] != _digest(raw):
                state = "changed"
                entry["error"] = "Task report differs from the recorded SHA-256."
            else:
                report, view, files = _verify(task, plan, w, index, raw)
                state = "complete"
                entry["report_sha256"] = receipt["report_sha256"]
                if collect:
                    reports[index] = (report, view)
                    objects.update(files)
        except (ValueError, OSError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            entry["error"] = str(exc)
        counts[state] += 1
        tasks.append(dict(entry, status=state))
    status = (
        "changed"
        if changed
        else "complete"
        if counts["complete"] == total and not counts["invalid"]
        else "incomplete"
    )
    inventory = {"status": status, "total": total, "counts": counts, "tasks": tasks, "manifest_sha256": digest}
    if reason is not None:
        inventory["reason"] = reason
    return inventory, plan, reports, objects


def workflow_status(directory):
    """Read files only. Missing indices are the complement of the listed tasks."""
    return _inventory(Path(directory))[0]


def collect_workflow(directory, *, out):
    """Publish a full run only after independent verification of every original index."""
    root = Path(directory)
    inventory, plan, reports, objects = _inventory(root, collect=True)
    if inventory["status"] != "complete":
        detail = inventory.get("reason", "Inspect task errors and missing indices with praxic cluster status.")
        raise ValueError(f"Need complete, unchanged coverage. {detail}")
    ordered, views = zip(*(reports[i] for i in range(plan["tasks"])))
    wall = sum(report["total_wall_time_s"] for report in ordered)
    _require(_duration(wall), "Invalid total duration")
    report = ExperimentReport(list(views), wall)
    result = {
        "saved_run": True,
        "format_version": REPORT_FORMAT_VERSION,
        "dry_run": False,
        "cache_root": None,
        "configuration": plan["configuration"],
        "workflow_evidence": ordered[0]["workflow_evidence"],
        "branch_count": len(ordered),
        "branches": [point["branches"][0] for point in ordered],
        "total_wall_time_s": wall,
        "warnings": report.warnings,
        "cache_hits": report.cache_hits,
        "cache_misses": report.cache_misses,
        "reused": report.reused,
    }
    raw = _encode(result)
    complete_report(raw)
    target = Path(out)
    _require(not target.resolve().is_relative_to((root / "tasks").resolve()), "Collect outside tasks")
    _require(not target.exists() and not target.is_symlink(), f"Refusing to overwrite {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".collect-") as tmp:
        pending = Path(tmp)
        (pending / "objects").mkdir()
        for name, source in objects.items():
            dest = pending / "objects" / name
            with source.open("rb") as src, dest.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            _require(blake3_file(dest) == name[:64], "Artifact changed during collection")
        _write(pending / "workflow-snapshot.json", _encode(plan["snapshot"]))
        _write(pending / "cluster-inventory.json", _encode(inventory))
        report.save_csv(pending / "report.csv")
        report.save_csv(pending / "report_long.csv", layout="long")
        _require(workflow_status(root) == inventory, "Inputs or tasks changed during collection")
        _write(pending / "report.json", raw)
        # Reserve the destination exclusively, then publish the whole run at once.
        target.mkdir(mode=0o700)
        try:
            pending.replace(target)
        except OSError:
            target.rmdir()
            raise
    return {
        "status": "collected",
        "branches": len(reports),
        "out": str(target),
        "manifest_sha256": inventory["manifest_sha256"],
    }
