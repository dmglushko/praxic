"""Warmup/repeat execution of one stage command, per-run statistics, and determinism checks."""

from __future__ import annotations

import json
import statistics
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ._evidence import load_json
from .executor import ExecutionRequest, ExecutionResult, Executor


def summarize_numbers(samples: Sequence[float | int]) -> dict[str, Any]:
    """Return `count`/`min`/`median`/`mean`/`max`/`std` plus the raw `samples`."""
    vals = [float(x) for x in samples]
    return {
        "count": len(vals),
        "min": min(vals),
        "median": statistics.median(vals),
        "mean": statistics.fmean(vals),
        "max": max(vals),
        "std": statistics.stdev(vals) if len(vals) >= 2 else 0.0,
        "samples": list(samples),
    }


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


@dataclass(frozen=True)
class Measurement:
    """Outcome of `measure(...)`: last run's info plus the aggregated execution metadata."""

    info: dict[str, Any]
    execution: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def measure(
    executor: Executor,
    request: ExecutionRequest,
    *,
    repeats: int,
    warmup: int,
    outputs: Mapping[str, Path],
    info_path: Path,
    hash_file: Callable[[Path], str],
) -> Measurement:
    """Run `warmup` discarded + `repeats` measured executions and aggregate their metrics.

    Every run (warmup included) rewrites the same output paths. When more than one run happens,
    each run's outputs are hashed and compared against the first run; differing outputs are
    reported as warnings and listed in `execution["nondeterministic_outputs"]`.
    """
    if repeats < 1:
        raise ValueError(f"repeats must be >= 1, got {repeats}")
    if warmup < 0:
        raise ValueError(f"warmup must be >= 0, got {warmup}")
    if request.log_tail_bytes is None:
        request = replace(request, log_tail_bytes=64 * 1024)

    check_determinism = repeats + warmup > 1
    reference_ids: dict[str, str] | None = None
    nondeterministic: set[str] = set()

    def run_once(phase: str) -> ExecutionResult:
        nonlocal reference_ids
        # A previous repeat must never supply a missing result to a later one.
        if reference_ids is not None:
            for path in outputs.values():
                path.unlink(missing_ok=True)
            info_path.unlink(missing_ok=True)
        result = executor.run(request)
        if result.exit_code != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            during = " during warmup" if phase == "warmup" else ""
            raise RuntimeError(
                f"Stage '{request.stage_name}' failed{during} with exit code {result.exit_code}: {detail}"
            )
        if check_determinism:
            for name, path in outputs.items():
                if not path.is_file():
                    raise RuntimeError(f"Stage '{request.stage_name}' did not produce expected output '{name}' during {phase}")
            ids = {name: hash_file(path) for name, path in outputs.items()}
            if reference_ids is None:
                reference_ids = ids
            else:
                for name, cid in ids.items():
                    if reference_ids.get(name) != cid:
                        nondeterministic.add(name)
        return result

    for _ in range(warmup):
        run_once("warmup")

    # Keep the samples we report, not a copy of every process log and info file.
    metrics = {key: [] for key in ("wall_time_s", "max_rss_kb", "cpu_user_s", "cpu_sys_s", "cpu_efficiency")}
    info_times = []
    reference_info = None
    varying_info: set[str] = set()
    for _ in range(repeats):
        last = run_once("measured")
        for key, samples in metrics.items():
            value = getattr(last, key)
            if value is not None:
                samples.append(value)
        info = load_json(info_path.read_text(encoding="utf-8")) if info_path.is_file() else {}
        if not isinstance(info, dict):
            raise ValueError(f"Stage '{request.stage_name}' must write a JSON object to its info file")
        if (reported := _number(info.get("time"))) is not None:
            info_times.append(reported)
        if repeats > 1:
            # Compare JSON types too (including booleans and signed zero).
            # Only the reserved time field is a timing sample by definition.
            current = {k: json.dumps(v, sort_keys=True) for k, v in info.items() if k != "time"}
            if reference_info is None:
                reference_info = current
            else:
                varying_info.update(k for k in current.keys() | reference_info.keys()
                                    if current.get(k) != reference_info.get(k))

    benchmark: dict[str, Any] = {"repeats": repeats, "warmup": warmup}
    if info_times:
        benchmark["info_time_s"] = summarize_numbers(info_times)
    for key, samples in metrics.items():
        if samples:
            benchmark[key] = summarize_numbers(samples)

    warnings: list[str] = []
    if varying_info:
        warnings.append(
            f"Stage '{request.stage_name}' reported {len(varying_info)} varying info field(s) "
            f"across {repeats} measured repeats. Results use the final repeat."
        )
    if nondeterministic:
        names = sorted(nondeterministic)
        warnings.append(
            f"Stage '{request.stage_name}' produced different output bytes across its {repeats + warmup} runs "
            f"(outputs: {', '.join(names)}); cached results and content deduplication are unreliable for it"
        )

    execution: dict[str, Any] = {
        # The request describes reusable work. This ID identifies a particular
        # measurement of it, even when two hosts report identical samples.
        "measurement_id": uuid.uuid4().hex,
        "info_time_s": benchmark["info_time_s"]["median"] if info_times else None,
        "wall_time_s": benchmark["wall_time_s"]["median"],
        "max_rss_kb": max(metrics["max_rss_kb"], default=None),
        "cpu_user_s": benchmark.get("cpu_user_s", {}).get("median"),
        "cpu_sys_s": benchmark.get("cpu_sys_s", {}).get("median"),
        "cpu_efficiency": benchmark.get("cpu_efficiency", {}).get("median"),
        "minor_page_faults": last.minor_page_faults,
        "major_page_faults": last.major_page_faults,
        "voluntary_ctx_switches": last.voluntary_ctx_switches,
        "involuntary_ctx_switches": last.involuntary_ctx_switches,
        "exit_code": last.exit_code,
        "hostname": last.hostname,
        "environment": last.environment,
        "command": list(request.command),
        "benchmark": benchmark,
    }
    if check_determinism:
        execution["nondeterministic_outputs"] = sorted(nondeterministic)
    if repeats > 1:
        execution["varying_info_fields"] = sorted(varying_info)
    if warnings:
        execution["warnings"] = list(warnings)

    return Measurement(info=info, execution=execution, warnings=warnings)
