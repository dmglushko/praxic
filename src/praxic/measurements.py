"""Audit the timing evidence recorded in saved runs without rerunning anything."""

from __future__ import annotations

import json
import os
import math
import re
import statistics
from hashlib import sha256
from pathlib import Path
from typing import Any

from ._evidence import check_branch, coverage_flags, is_number as _number, load_json, workflow_issue
from ._format import REPORT_FORMAT_VERSION

__all__ = ["audit_measurements"]

AUDIT_FORMAT_VERSION = 1

# Summaries written by the repeat runner, by execution field name.
_STAT_KEYS = ("wall_time_s", "info_time_s", "cpu_user_s", "cpu_sys_s", "cpu_efficiency", "max_rss_kb")
_SUMMARY_KEYS = ("count", "min", "median", "mean", "max", "std")
# Host fields copied from execution["environment"]. Everything else there (and the
# command line) is left out on purpose.
_THREAD_KEYS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                "OMP_PROC_BIND", "OMP_PLACES")
_SLURM_KEYS = ("SLURM_JOB_ID", "SLURM_ARRAY_JOB_ID", "SLURM_ARRAY_TASK_ID", "SLURM_JOB_PARTITION",
               "SLURM_CPUS_PER_TASK", "SLURM_NNODES")
_KIND = {"MISS": "fresh", "HIT": "cached", "REUSED": "reused"}


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _num(value: Any) -> int | float | None:
    return value if _number(value) else None


def _summary(value: Any, repeats: int | None, every_repeat: bool) -> tuple[dict[str, Any] | None, str | None]:
    """A recorded summary as written, or the reason it cannot be trusted.

    Wall time is recorded for every repeat. The other metrics only for repeats
    that reported them, so they may hold fewer samples.
    """
    if not isinstance(value, dict):
        return None, "not a summary"
    out = {k: _num(value.get(k)) for k in _SUMMARY_KEYS}
    out["count"] = _count(value.get("count"))
    samples = value.get("samples")
    if isinstance(samples, list) and all(_number(s) for s in samples):
        out["samples"] = samples
    else:
        out["samples"] = None
    if None in out.values():
        return out, "missing or non-numeric fields"
    expected = repeats is not None and (out["count"] != repeats if every_repeat else out["count"] > repeats)
    if out["count"] != len(samples) or out["count"] < 1 or expected:
        return out, f"{out['count']} recorded, {len(samples)} samples, {repeats} repeats"
    if not out["min"] <= out["median"] <= out["max"] or min(samples) != out["min"] or max(samples) != out["max"]:
        return out, "min, median and max disagree with the samples"
    try:
        values = [float(s) for s in samples]
        recomputed = {
            "mean": statistics.fmean(values),
            "median": statistics.median(values),
            "std": statistics.stdev(values) if len(values) > 1 else 0.0,
        }
        if any(not math.isclose(out[key], value, rel_tol=1e-12) for key, value in recomputed.items()):
            return out, "mean, median or standard deviation disagrees with samples"
    except (ValueError, OverflowError):
        return out, "unrepresentable statistics"
    return out, None


def _host(execution: dict[str, Any]) -> dict[str, Any] | None:
    env = _dict(execution.get("environment"))
    host: dict[str, Any] = {}
    if isinstance(execution.get("hostname"), str):
        host["hostname"] = execution["hostname"]
    for key in ("cpu_model", "runner_python", "kernel", "architecture"):
        if isinstance(env.get(key), str):
            host[key] = env[key]
    if _count(env.get("cpu_count")):
        host["cpu_count"] = env["cpu_count"]
    for name, keys in (("threading", _THREAD_KEYS), ("slurm", _SLURM_KEYS)):
        recorded = _dict(env.get(name))
        picked = {k: recorded[k] for k in keys if isinstance(recorded.get(k), str)}
        if picked:
            host[name] = picked
    return host or None


def _fingerprint(request_key: Any, execution: dict[str, Any], measurement_id: str | None) -> str | None:
    """Match an execution by ID or, for older reports, the recorded samples."""
    if measurement_id is not None:
        return measurement_id
    bench = execution.get("benchmark")
    if not isinstance(request_key, str) or not isinstance(bench, dict):
        return None
    if not isinstance(_dict(bench.get("wall_time_s")).get("samples"), list):
        return None
    text = json.dumps([request_key, bench], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(text.encode()).hexdigest()


def _determinism(execution: dict[str, Any], repeats: int | None, warmup: int | None) -> tuple[str, list[str]]:
    differing = execution.get("nondeterministic_outputs")
    if isinstance(differing, list) and all(isinstance(n, str) for n in differing):
        return ("differed", sorted(differing)) if differing else ("same_bytes", [])
    if repeats is not None and warmup is not None and repeats + warmup == 1:
        return "single_run", []
    return "unknown", []


def _read(source: str | os.PathLike[str]) -> bytes:
    path = Path(source)
    return (path / "report.json" if path.is_dir() else path).read_bytes()


def _validate(report: Any) -> dict[str, Any]:
    if not isinstance(report, dict) or report.get("saved_run") is not True:
        raise ValueError("expected a saved run")
    version = report.get("format_version")
    if type(version) is not int or version != REPORT_FORMAT_VERSION:
        raise ValueError("unsupported report format_version")
    if issue := workflow_issue(report):
        raise ValueError(issue)
    if report.get("dry_run") is not False:
        raise ValueError("dry runs record no measurements")
    if not isinstance(report.get("branches"), list):
        raise ValueError("branches must be a list")
    return report


def audit_measurements(*runs: str | os.PathLike[str]) -> dict[str, Any]:
    """Audit stage timings recorded in one or more saved runs.

    Each argument is a run directory or its report.json. The result is a JSON-ready
    dictionary; see docs/measurements.md. Only cache misses count as independent
    observations. Cache hits and reuse are listed but never counted.
    """
    if not runs:
        raise ValueError("name at least one saved run")
    for source in runs:
        if not isinstance(source, (str, os.PathLike)):
            raise TypeError("runs must be paths to saved runs or report.json files")

    issues: list[str] = []
    flags: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    calls: list[tuple[dict[str, Any], str | None]] = []  # (observation, fingerprint)
    seen_sha: dict[str, int] = {}

    for position, source in enumerate(runs):
        entry: dict[str, Any] = {
            "report": position, "sha256": None, "valid": False, "duplicate_of": None,
            "branches": None, "partial": None, "failed_branches": None,
        }
        reports.append(entry)
        try:
            raw = _read(source)
        except OSError as exc:
            issues.append(f"report {position}: {exc.strerror or exc}")
            continue
        digest = entry["sha256"] = sha256(raw).hexdigest()
        if digest in seen_sha:
            entry["duplicate_of"] = seen_sha[digest]
            flags.append({"kind": "duplicate_report", "report": position, "duplicate_of": seen_sha[digest]})
            continue
        seen_sha[digest] = position
        try:
            report = _validate(load_json(raw))
            coverage = coverage_flags(report)
        except (ValueError, RecursionError) as exc:
            issues.append(f"report {position}: {exc}")
            continue
        entry["valid"] = True
        entry["branches"] = len(report["branches"])
        entry["partial"] = bool(coverage)
        failed: list[int] = []
        indexes: set[int] = set()
        for b_pos, branch in enumerate(report["branches"]):
            if not isinstance(branch, dict) or type(branch.get("index")) is not int \
                    or not isinstance(branch.get("stages"), list):
                issues.append(f"report {position}: invalid branch record at position {b_pos}")
                continue
            b = branch["index"]
            if b in indexes:
                issues.append(f"report {position}: duplicate branch index {b}")
                continue
            indexes.add(b)
            try:
                check_branch(branch, len(report["branches"]), report.get("selection"))
            except ValueError as exc:
                issues.append(f"report {position}: {exc}")
            if branch.get("dry_run_stopped") is not None:
                issues.append(f"report {position}: branch {b} stopped during dry run")
            if branch.get("error") is not None:
                failed.append(b)
            for step, stage in enumerate(branch["stages"]):
                where = f"report {position} branch {b} step {step}"
                if not isinstance(stage, dict) or not isinstance(stage.get("stage"), str):
                    issues.append(f"{where}: invalid stage record")
                    continue
                calls.append(_observation(position, digest, b, step, stage, where, issues))
        entry["failed_branches"] = failed
        count = report.get("branch_count")
        if type(count) is not int or count < 1 or count != entry["branches"]:
            issues.append(f"report {position}: missing or inconsistent branch count")
        if entry["partial"] or failed:
            issues.append(f"report {position}: partial run or failed branches")

    for entry in reports:
        if entry["duplicate_of"] is not None:
            entry["valid"] = reports[entry["duplicate_of"]]["valid"]

    # First fresh record of each execution, in input order, is the counted one.
    origin: dict[str, list[int]] = {}
    measurements: dict[str, tuple[Any, ...]] = {}
    for obs, fp in calls:
        if fp is None or obs["measurement_id"] is None:
            continue
        record = (obs["request_key"] or obs["identity_sha256"], obs["stage"], obs["content_ids"])
        if measurements.setdefault(fp, record) != record:
            issues.append(f"report {obs['report']} branch {obs['branch']} step {obs['step']}: "
                          "measurement ID reused for different requests or outputs")
            obs["kind"] = "unknown"
    for obs, fp in calls:
        if obs["kind"] != "fresh" or fp is None:
            continue
        ref = [obs["report"], obs["branch"], obs["step"]]
        if fp in origin:
            obs["kind"] = "duplicate"
            obs["same_execution_as"] = origin[fp]
            flags.append({"kind": "duplicate_execution", "observation": ref, "same_execution_as": origin[fp]})
        else:
            origin[fp] = ref
    for obs, fp in calls:
        if obs["kind"] in ("cached", "reused") and fp is not None:
            obs["same_execution_as"] = origin.get(fp)

    for obs, _ in calls:
        if obs["kind"] != "fresh":
            for key in ("repeats", "warmup", "determinism", "timing", "host", "varying_info_fields"):
                obs[key] = None
            obs.pop("differing_outputs", None)

    requests = _requests([obs for obs, _ in calls], flags)
    counts = {kind: sum(o["kind"] == kind for o, _ in calls)
              for kind in ("fresh", "cached", "reused", "duplicate", "not_run", "unknown")}
    counts["stage_calls"] = len(calls)
    lacking = sum(
        obs["kind"] == "fresh" and (
            obs["repeats"] is None or obs["warmup"] is None
            or not _dict(obs["timing"]["statistics"]).get("wall_time_s")
        )
        for obs, _ in calls
    )
    if lacking:
        issues.append(f"{lacking} fresh observation(s) lack a recorded repeat policy or statistics")
    if counts["unknown"]:
        issues.append(f"{counts['unknown']} stage call(s) have an unknown status")

    return {
        "format_version": AUDIT_FORMAT_VERSION,
        "status": "incomplete" if issues else "complete",
        "issues": issues,
        "flags": flags,
        "counts": counts,
        "reports": reports,
        "requests": requests,
    }


def _observation(report: int, digest: str, branch: int, step: int, stage: dict[str, Any],
                 where: str, issues: list[str]) -> tuple[dict[str, Any], str | None]:
    status = stage.get("status")
    kind = (_KIND.get(status, "not_run" if status == "WOULD_RUN" else "unknown")
            if isinstance(status, str) else "unknown")
    if kind == "fresh" and (stage.get("cached") is not False or stage.get("reused") is not False
                            or stage.get("dry_run") is not False):
        kind = "unknown"
    execution = _dict(stage.get("execution"))
    measurement_id = execution.get("measurement_id")
    if measurement_id is not None and not (
        isinstance(measurement_id, str) and re.fullmatch("[0-9a-f]{32}", measurement_id)
    ):
        issues.append(f"{where}: invalid measurement ID")
        measurement_id = None
        kind = "unknown"
    request_key = stage.get("request_key") if isinstance(stage.get("request_key"), str) else None
    identity = None
    if request_key is None and isinstance(stage.get("request_identity"), dict) and stage["request_identity"]:
        # Calls under cache="off" save no request key, only the identity it would hash.
        text = json.dumps([stage["stage"], stage["request_identity"]], sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
        identity = sha256(text.encode()).hexdigest()
    content_ids = stage.get("content_ids")
    if not isinstance(content_ids, dict) or not all(isinstance(v, str) for v in content_ids.values()):
        content_ids = None

    bench = _dict(execution.get("benchmark"))
    repeats = _count(bench.get("repeats")) or None
    warmup = _count(bench.get("warmup"))
    statistics: dict[str, Any] = {}
    if kind == "fresh":
        for key in _STAT_KEYS:
            if key in bench:
                summary, problem = _summary(bench[key], repeats, key == "wall_time_s")
                if problem:
                    issues.append(f"{where}: {key} summary is inconsistent ({problem})")
                    summary = None
                statistics[key] = summary
    determinism, differing = _determinism(execution, repeats, warmup)
    varying_info = execution.get("varying_info_fields")
    if kind == "fresh" and "varying_info_fields" in execution and (
        not isinstance(varying_info, list) or not all(isinstance(k, str) and k != "time" for k in varying_info)
        or len(set(varying_info)) != len(varying_info) or repeats is None or repeats < 2
    ):
        issues.append(f"{where}: invalid info variation record")
        varying_info = None
    obs: dict[str, Any] = {
        "report": report, "sha256": digest, "branch": branch, "step": step,
        "stage": stage["stage"], "group": stage.get("group") if isinstance(stage.get("group"), str) else None,
        "request_key": request_key, "identity_sha256": identity, "status": status if isinstance(status, str) else None,
        "cache_mode": stage.get("cache_mode") if isinstance(stage.get("cache_mode"), str) else None,
        "kind": kind, "measurement_id": measurement_id, "same_execution_as": None, "content_ids": content_ids,
        "repeats": repeats, "warmup": warmup if repeats is not None else None,
        "determinism": determinism, "differing_outputs": differing,
        "varying_info_fields": varying_info,
        "timing": {
            "time_s": _num(stage.get("time_s")),
            "wall_time_s": _num(stage.get("wall_time_s")),
            "max_rss_kb": _num(stage.get("max_rss_kb")),
            "statistics": statistics or None,
        },
        "host": _host(execution),
    }
    return obs, _fingerprint(request_key or identity, execution, measurement_id)


def _requests(observations: list[dict[str, Any]], flags: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[Any, list[dict[str, Any]]] = {}
    for obs in observations:
        # Calls without any request identity cannot be related to anything else.
        key = obs["request_key"] or obs["identity_sha256"] or id(obs)
        grouped.setdefault(key, []).append(obs)

    out = []
    for observations_ in grouped.values():
        first = observations_[0]
        variants: dict[str, list[dict[str, Any]]] = {}
        for obs in observations_:
            if obs["content_ids"] is not None:
                variants.setdefault(json.dumps(obs["content_ids"], sort_keys=True), []).append(obs)
        if len(variants) > 1:
            flags.append({
                "kind": "contradictory_outputs", "request_key": first["request_key"],
                "identity_sha256": first["identity_sha256"],
                "variants": [{"content_ids": items[0]["content_ids"], "observations": _refs(items)}
                             for items in variants.values()],
            })
        stages = sorted({o["stage"] for o in observations_})
        if len(stages) > 1:
            flags.append({"kind": "inconsistent_stage", "request_key": first["request_key"], "stages": stages})
        for obs in observations_:
            if obs["varying_info_fields"]:
                # The read-only server returns flags, so keep stage-provided
                # keys and values out of the summary.
                flags.append({"kind": "varying_info", "request_key": obs["request_key"],
                              "observation": _refs([obs])[0], "fields": len(obs["varying_info_fields"])})
            if obs["determinism"] == "differed":
                flags.append({"kind": "nondeterministic_repeats", "request_key": obs["request_key"],
                              "observation": _refs([obs])[0], "outputs": obs["differing_outputs"]})
        fresh = [o for o in observations_ if o["kind"] == "fresh"]
        out.append({
            "request_key": first["request_key"],
            "identity_sha256": first["identity_sha256"],
            "stage": first["stage"] if len(stages) == 1 else None,
            "groups": sorted({o["group"] for o in observations_}, key=lambda g: (g is not None, g or "")),
            "content_ids": next(iter(variants.values()))[0]["content_ids"] if len(variants) == 1 else None,
            "independent_observations": len(fresh),
            "observations": [_compact(o) for o in observations_],
        })
    return out


def _refs(items: list[dict[str, Any]]) -> list[list[int]]:
    return [[o["report"], o["branch"], o["step"]] for o in items]


def _compact(obs: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in obs.items() if k not in ("request_key", "identity_sha256", "content_ids", "differing_outputs")}
    if obs.get("differing_outputs"):
        out["differing_outputs"] = obs["differing_outputs"]
    return out
