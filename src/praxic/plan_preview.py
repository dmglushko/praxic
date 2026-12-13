"""A structured preview of what an experiment would run, built from its `--count` dry run.

`experiment_main` writes it when the `PRAXIC_PLAN_JSON` environment variable names a file and the
script runs with `--count`; the CLI's printed lines stay as they are. Everything comes from the
dry run itself (a cache probe that changes nothing) and from the cache's recorded stage history.
Nothing runs, and no cache entry, lease or job is created.

The JSON file (written atomically; removed at the start of the count, so it exists only when the
count finished)::

    {
      "branches": int,          # branches the dry run reached
      "partial": bool,          # true when some branch stopped early or failed: counts are lower bounds
      "warnings": [str],        # plain-language reasons the numbers are incomplete or uncertain
      "requests": int,          # stage calls made by all branches
      "distinct": int,          # different requests among them (by request key)
      "shared": int,            # requests - distinct: calls served by an identical earlier call
      "cached": int,            # distinct requests already in the cache
      "new": int,               # distinct requests that would run (= the CLI's "stage runs needed")
      "stages": [{"stage", "requests", "distinct", "shared", "cached", "new"}],  # in first-call order
      "resources": {...}        # see `_resources`
    }

`requests == distinct + shared` and `distinct == cached + new`, in total and per stage.

A request that reads an output the dry run has not computed has a provisional key (it is built
from a placeholder). Its cache status can't be known before the earlier stage runs, so it is
counted as new; two such requests may also turn out to be the same one. `resources.provisional`
counts them and a warning says so.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import statistics
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cache import Cache
from .report import ExperimentReport

__all__ = ["PLAN_ENV", "CallInfo", "build_plan", "observe_stage_calls", "write_plan"]

PLAN_ENV = "PRAXIC_PLAN_JSON"
"""Environment variable: with `--count`, write the structured plan JSON to this path."""


@dataclass(frozen=True)
class CallInfo:
    """What a dry-run stage call asked for, beyond its trace (the first call of a request key)."""

    stage: str
    resources: Mapping[str, Any] | None
    threads: int | None
    exclusive: bool
    runs: int  # repeats + warmup: executions of the binary per request
    provisional: bool  # an input is a dry-run placeholder: the key isn't the real one yet


# ------------------------------------------------------------------ call observation

_ACTIVE: contextvars.ContextVar[dict[str, CallInfo] | None] = contextvars.ContextVar("praxic_plan_calls", default=None)


def note_request(key, stage, resources, threads, exclusive, runs, provisional):
    """Called for a new dry-run request after the driver resolves options and inputs."""
    log = _ACTIVE.get()
    if log is not None:
        log[key] = CallInfo(stage, dict(resources) if resources is not None else None,
                            threads, bool(exclusive), runs, provisional)


@contextlib.contextmanager
def observe_stage_calls() -> Iterator[dict[str, CallInfo]]:
    """Collect per-request costs for this dry run without modifying persisted traces."""
    log: dict[str, CallInfo] = {}
    token = _ACTIVE.set(log)
    try:
        yield log
    finally:
        _ACTIVE.reset(token)


def build_plan(
    report: ExperimentReport,
    *,
    cache: Cache | None = None,
    calls: Mapping[str, CallInfo] | None = None,
    resources: Mapping[str, Any] | None = None,
    stage_resources: Mapping[str, Mapping[str, Any]] | None = None,
    exclusive_stages: frozenset[str] | set[str] = frozenset(),
) -> dict[str, Any]:
    """The plan dict (see the module docstring) of a dry-run `report`.

    `resources` / `stage_resources` / `exclusive_stages` are the script's defaults (as
    `experiment_main` validated them); `calls` comes from `observe_stage_calls`; `cache` supplies
    the stage history the time and memory estimates use (no estimate without it)."""
    calls = calls or {}
    warnings: list[str] = []

    stopped = [b for b in report.branches if b.dry_run_stopped is not None]
    failed = [b for b in report.branches if b.error is not None]
    partial = bool(stopped or failed or report.branch_limit is not None or report.selection)
    if report.branch_limit is not None:
        warnings.append(f"Plan limited to at most {report.branch_limit} branches.")
    if report.selection:
        warnings.append("Plan covers selected branches only.")
    if stopped:
        warnings.append(
            f"{len(stopped)} branch(es) stopped at a read of a stage output that isn't computed yet "
            f"({stopped[0].dry_run_stopped}); their later stage calls and choices are not counted, "
            "so there may be more branches and runs"
        )
    if failed:
        warnings.append(
            f"{len(failed)} branch(es) failed during the dry run (branch {failed[0].index}: {failed[0].error}); "
            "their later stage calls are not counted"
        )

    # Per stage, in first-call order: request keys and whether any call of a key would execute.
    order: list[str] = []
    per_stage: dict[str, dict[str, Any]] = {}
    unkeyed = 0
    for branch in report.branches:
        for trace in branch.stages:
            entry = per_stage.get(trace.stage)
            if entry is None:
                order.append(trace.stage)
                entry = per_stage[trace.stage] = {"requests": 0, "keys": {}, "unkeyed_new": 0, "unkeyed_cached": 0}
            entry["requests"] += 1
            if not trace.request_key:
                unkeyed += 1
                entry["unkeyed_new" if trace.executed else "unkeyed_cached"] += 1
                continue
            keys: dict[str, bool] = entry["keys"]
            keys[trace.request_key] = keys.get(trace.request_key, False) or trace.executed
    if unkeyed:
        warnings.append(f"{unkeyed} stage call(s) had no request key; each is counted as a separate request")

    stages: list[dict[str, Any]] = []
    new_keys: dict[str, list[str]] = {}
    for name in order:
        entry = per_stage[name]
        keys = entry["keys"]
        new = sum(1 for executes in keys.values() if executes) + entry["unkeyed_new"]
        distinct = len(keys) + entry["unkeyed_new"] + entry["unkeyed_cached"]
        stages.append({
            "stage": name,
            "requests": entry["requests"],
            "distinct": distinct,
            "shared": entry["requests"] - distinct,
            "cached": distinct - new,
            "new": new,
        })
        new_keys[name] = [k for k, executes in keys.items() if executes]

    res_block, res_warnings = _resources(
        new_keys,
        {s["stage"]: s["new"] for s in stages},
        cache=cache,
        calls=calls,
        resources=resources or {},
        stage_resources=stage_resources or {},
        exclusive_stages=frozenset(exclusive_stages),
        partial=partial,
    )
    warnings.extend(res_warnings)

    totals = {k: sum(s[k] for s in stages) for k in ("requests", "distinct", "shared", "cached", "new")}
    return {
        "branches": len(report.branches),
        "partial": partial,
        "warnings": warnings,
        **totals,
        "stages": stages,
        "resources": res_block,
    }


def _history(cache: Cache | None, stage: str) -> dict[str, Any] | None:
    if cache is None:
        return None
    try:
        rows = cache.stage_history(stage)
    except Exception:  # noqa: BLE001 - history is advisory
        return None
    walls = [float(r["wall_s"]) for r in rows
             if isinstance(r.get("wall_s"), (int, float)) and not isinstance(r.get("wall_s"), bool) and r["wall_s"] >= 0]
    rss = [int(r["rss_kb"]) for r in rows
           if isinstance(r.get("rss_kb"), (int, float)) and not isinstance(r.get("rss_kb"), bool) and r["rss_kb"] > 0]
    if not walls and not rss:
        return None
    return {
        "samples": max(len(walls), len(rss)),
        "median_wall_s": statistics.median(walls) if walls else None,
        "max_wall_s": max(walls) if walls else None,
        "median_rss_kb": int(statistics.median(rss)) if rss else None,
        "max_rss_kb": max(rss) if rss else None,
    }


def _resources(
    new_keys: Mapping[str, list[str]],
    new_counts: Mapping[str, int],
    *,
    cache: Cache | None,
    calls: Mapping[str, CallInfo],
    resources: Mapping[str, Any],
    stage_resources: Mapping[str, Mapping[str, Any]],
    exclusive_stages: frozenset[str],
    partial: bool,
) -> tuple[dict[str, Any], list[str]]:
    """What the new runs ask for and, where the cache has history, roughly how long they take.

    Returns::

        {
          "basis": str,                       # how the estimates were made
          "provisional": int,                 # new requests with a provisional key
          "max_cpus": int, "max_gpus": int,   # most any one new run asks for (1 / 0 with none)
          "exclusive": bool,                  # a new run holds every core of its machine
          "peak_rss_kb": int | null,          # largest recorded peak memory of a stage with new runs
          "estimated_wall_s": float | null,   # sum over estimated new runs, one after another
          "estimated_core_s": float | null,   # the same, times each run's cpus
          "estimated_runs": int,              # new runs with a history-based estimate
          "unestimated_runs": int,            # new runs without one (no history for their stage)
          "estimate_complete": bool,          # every new run estimated and the dry run not partial
          "stages": [{
            "stage": str, "new": int, "provisional": int,
            "cpus": int, "gpus": int, "mem": str | null, "mem_per_cpu": str | null,
            "time_limit": str,                # the declared per-run limit (resources "time")
            "exclusive": bool,
            "history": {"samples", "median_wall_s", "max_wall_s", "median_rss_kb", "max_rss_kb"} | null,
            "estimated_wall_s": float | null, "estimated_core_s": float | null,
          }],
        }
    """
    from .resources import DEFAULT_RESOURCES, merge_resources, normalize_resources

    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    total_wall = total_core = 0.0
    estimated = unestimated = provisional_total = unobserved = 0
    max_cpus, max_gpus, peak_rss = 1, 0, None
    any_exclusive = False
    no_history: list[str] = []
    bad_resources: list[str] = []

    for stage, count in new_counts.items():
        if count <= 0:
            continue
        keys = new_keys.get(stage, [])
        base = merge_resources(DEFAULT_RESOURCES, resources, stage_resources.get(stage, {}))
        history = _history(cache, stage)
        median_wall = history["median_wall_s"] if history else None
        stage_cpus, stage_gpus, mem, mem_per_cpu, time_limit = 1, 0, None, None, str(base.get("time", ""))
        stage_exclusive = stage in exclusive_stages
        stage_wall = stage_core = 0.0
        stage_estimated = 0
        stage_provisional = 0
        for i in range(count):
            info = calls.get(keys[i]) if i < len(keys) else None
            if info is None:
                unobserved += 1
                eff = base
                threads, runs = None, 1
            else:
                stage_provisional += int(info.provisional)
                stage_exclusive = stage_exclusive or info.exclusive
                threads, runs = info.threads, info.runs
                eff = base
                if info.resources:
                    try:
                        eff = merge_resources(base, normalize_resources(info.resources, where=f"Stage '{stage}' resources"))
                    except ValueError as exc:
                        bad_resources.append(str(exc))
            cpus = max(int(eff.get("cpus") or 1), int(threads or 0))
            gpus = int(eff.get("gpus") or 0)
            stage_cpus, stage_gpus = max(stage_cpus, cpus), max(stage_gpus, gpus)
            mem = eff.get("mem") or mem
            mem_per_cpu = eff.get("mem_per_cpu") or mem_per_cpu
            time_limit = str(eff.get("time") or time_limit)
            if median_wall is not None:
                wall = median_wall * runs
                stage_wall += wall
                stage_core += wall * cpus
                stage_estimated += 1
        provisional_total += stage_provisional
        estimated += stage_estimated
        unestimated += count - stage_estimated
        total_wall += stage_wall
        total_core += stage_core
        if median_wall is None:
            no_history.append(stage)
        max_cpus, max_gpus = max(max_cpus, stage_cpus), max(max_gpus, stage_gpus)
        any_exclusive = any_exclusive or stage_exclusive
        if history and history["max_rss_kb"] is not None:
            peak_rss = max(peak_rss or 0, history["max_rss_kb"])
        rows.append({
            "stage": stage,
            "new": count,
            "provisional": stage_provisional,
            "cpus": stage_cpus,
            "gpus": stage_gpus,
            "mem": mem,
            "mem_per_cpu": mem_per_cpu if not mem else None,
            "time_limit": time_limit,
            "exclusive": stage_exclusive,
            "history": history,
            "estimated_wall_s": stage_wall if stage_estimated else None,
            "estimated_core_s": stage_core if stage_estimated else None,
        })

    if provisional_total:
        warnings.append(
            f"{provisional_total} new run(s) read outputs that are not computed yet; whether they are cached "
            "can't be checked before then, so they are counted as new (some may turn out cached or shared)"
        )
    if no_history:
        warnings.append(
            f"No recorded run times for {', '.join(no_history)}; their time is not estimated"
        )
    if unobserved:
        warnings.append(
            f"The call options of {unobserved} new run(s) were not seen; their resources are the script's defaults"
        )
    for msg in dict.fromkeys(bad_resources):
        warnings.append(msg)

    return {
        "basis": (
            "Resources are what each new run asks for (defaults < the script's resources < stage_resources < "
            "the call's resources, raised to its threads). Times are the median wall time of the last recorded "
            "runs of the same stage in this cache, whatever their settings, times repeats + warmup."
        ),
        "provisional": provisional_total,
        "max_cpus": max_cpus,
        "max_gpus": max_gpus,
        "exclusive": any_exclusive,
        "peak_rss_kb": peak_rss,
        "estimated_wall_s": total_wall if estimated else None,
        "estimated_core_s": total_core if estimated else None,
        "estimated_runs": estimated,
        "unestimated_runs": unestimated,
        "estimate_complete": unestimated == 0 and not partial,
        "stages": rows,
    }, warnings


def write_plan(path: str | os.PathLike[str], plan: Mapping[str, Any]) -> Path:
    """Write `plan` as JSON to `path` atomically (a temp file in the same folder, then rename)."""
    target = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(plan, fh, indent=2, allow_nan=False)
            fh.write("\n")
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return target
