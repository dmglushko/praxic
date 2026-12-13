"""One-to-one comparisons of named outputs in two saved reports."""

from __future__ import annotations

import math
import os
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from ._evidence import complete_report, is_number as _number, named_outputs
from ._format import _validate_hex64

__all__ = ["compare_runs"]

_Key = tuple[tuple[str, Any], ...]
_Index = dict[_Key, tuple[int, int | float]]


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
    for branch in complete_report(raw)["branches"]:
        yield branch["index"], named_outputs(branch)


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
