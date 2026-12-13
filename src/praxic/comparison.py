"""One-to-one comparisons of named outputs in two saved reports."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from .cache import _validate_hex64
from .report import REPORT_FORMAT_VERSION

__all__ = ["compare_runs"]

_Key = tuple[tuple[str, Any], ...]
_Index = dict[_Key, tuple[int, int | float]]


def _unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate JSON key")
    return obj


def _invalid_constant(token: str) -> None:
    raise ValueError(f"invalid JSON number {token}")


def _number(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _identity(value: Any, field: str) -> tuple[str, Any]:
    # Python otherwise treats True, 1 and 1.0 as the same dictionary key.
    if isinstance(value, (str, bool)) or _number(value):
        return type(value).__name__, value
    if isinstance(value, dict) and value.keys() == {"$artifact"}:
        descriptor = value["$artifact"]
        if isinstance(descriptor, dict) and isinstance(descriptor.get("path"), str):
            cid = descriptor.get("content_id")
            if _validate_hex64(cid) and len(cid) == 64:
                return "artifact", cid
    raise ValueError(f"{field} must be a scalar or artifact with a valid content ID")


def _report_rows(raw: bytes) -> Iterator[tuple[int, dict[str, Any]]]:
    report = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    # Inspect the saved fields directly. load_run supplies defaults for absent
    # flags and may instantiate registered records that comparison doesn't need.
    if not isinstance(report, dict) or report.get("saved_run") is not True:
        raise ValueError("expected a saved run")
    version = report.get("format_version")
    if type(version) is not int or version != REPORT_FORMAT_VERSION:
        raise ValueError("unsupported report format_version")
    if report.get("dry_run") is not False:
        raise ValueError("dry_run must be false")
    for flag in ("selection", "branch_limit", "max_branches"):
        if report.get(flag) is not None:
            raise ValueError(f"partial run ({flag})")
    branches = report.get("branches")
    count = report.get("branch_count")
    if not isinstance(branches, list) or not branches or type(count) is not int or count != len(branches):
        raise ValueError("empty or inconsistent branch_count")

    seen: set[int] = set()
    for branch in branches:
        if not isinstance(branch, dict):
            raise ValueError("invalid branch record")
        index = branch.get("index")
        if type(index) is not int or not 0 <= index < count or index in seen:
            raise ValueError("missing, invalid or duplicate branch index")
        seen.add(index)
        if "error" not in branch or branch["error"] is not None:
            raise ValueError(f"branch {index} failed or lacks error status")
        if branch.get("dry_run_stopped") is not None or branch.get("dry_run", False) is not False:
            raise ValueError(f"branch {index} stopped during dry run")
        stages = branch.get("stages")
        if not isinstance(stages, list) or any(
            not isinstance(s, dict) or s.get("dry_run") is not False
            or s.get("status") not in ("HIT", "REUSED", "MISS")
            for s in stages
        ):
            raise ValueError(f"branch {index} has invalid or dry-run stages")

        outputs = branch.get("outputs")
        # records.encode escapes output dictionaries containing a '$' key.
        if isinstance(outputs, dict) and outputs.keys() == {"$map"}:
            outputs = outputs["$map"]
        elif isinstance(outputs, dict) and any(k.startswith("$") for k in outputs):
            raise ValueError(f"branch {index} has invalid tagged outputs")
        if not isinstance(outputs, dict):
            raise ValueError(f"branch {index} lacks named outputs")
        yield index, outputs


def _index(raw: bytes, match: list[str], metric: str) -> _Index:
    rows: _Index = {}
    for index, outputs in _report_rows(raw):
        key = tuple(_identity(outputs.get(k), f"branch {index} output {k!r}") for k in match)
        if key in rows:
            raise ValueError(f"ambiguous match for branches {rows[key][0]} and {index}")
        value = outputs.get(metric)
        if not _number(value):
            raise ValueError(f"branch {index} needs finite numeric output {metric!r}")
        rows[key] = index, value
    return rows


def _match_values(match: list[str], key: _Key) -> dict[str, Any]:
    return {k: {"content_id": v} if kind == "artifact" else v
            for k, (kind, v) in zip(match, key)}


def _difference(before: int | float, after: int | float, better: str) -> dict[str, Any]:
    try:
        delta = after - before
    except OverflowError:
        delta = math.inf
    if not _number(delta) or (delta == 0 and before != after):
        raise ValueError("unrepresentable delta")
    direction = "unchanged"
    if before != after:
        direction = "improved" if (after < before) == (better == "lower") else "regressed"
    return {"delta": delta, "direction": direction}


def compare_runs(
    baseline: str | os.PathLike[str],
    candidate: str | os.PathLike[str],
    *,
    metric: str,
    match: list[str],
    better: Literal["lower", "higher"],
) -> dict[str, Any]:
    """Compare complete saved runs under caller-declared matching conditions.

    Invalid arguments raise ValueError. Any report or pairing issue suppresses
    all pairs. Delta is candidate minus baseline, in baseline branch order.
    """
    if not isinstance(metric, str) or not metric:
        raise ValueError("metric must be a nonempty output name")
    if not isinstance(match, list) or not match or any(not isinstance(k, str) or not k for k in match):
        raise ValueError("match must be a nonempty list of output names")
    if len(set(match)) != len(match) or metric in match:
        raise ValueError("match names must be distinct and exclude the metric")
    if better not in ("lower", "higher"):
        raise ValueError("better must be 'lower' or 'higher'")

    issues: list[str] = []
    result: dict[str, Any] = {
        "status": "incomplete", "metric": metric, "match": match.copy(), "better": better,
        "baseline_sha256": None, "candidate_sha256": None, "issues": issues, "pairs": [],
    }

    def read(side: str, source: str | os.PathLike[str]) -> _Index:
        try:
            path = Path(source)
            raw = (path / "report.json" if path.is_dir() else path).read_bytes()
            result[f"{side}_sha256"] = sha256(raw).hexdigest()
            return _index(raw, match, metric)
        except (OSError, ValueError, RecursionError) as exc:
            issues.append(f"{side}: {exc}")
            return {}

    left = read("baseline", baseline)
    right = read("candidate", candidate)
    if issues:
        return result
    if left.keys() != right.keys():
        issues.append(f"unmatched branches: {len(left.keys() - right.keys())} baseline, "
                      f"{len(right.keys() - left.keys())} candidate")
        return result

    pairs = []
    for key, (i, before) in left.items():
        j, after = right[key]
        try:
            difference = _difference(before, after, better)
        except ValueError as exc:
            issues.append(f"{exc} for baseline branch {i}")
            return result
        pairs.append({
            "baseline_index": i, "candidate_index": j,
            "match": _match_values(match, key),
            "baseline": before, "candidate": after, **difference,
        })
    result.update(status="comparable", pairs=pairs)
    return result
