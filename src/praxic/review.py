"""Compare observed costs at a quality target or observed quality at a fixed budget."""

from __future__ import annotations

import csv
import io
import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from ._evidence import is_number as _number
from .comparison import _Key, _difference, _identity, _match_values, _report_rows
from ._review_protocol import Observation, coerce, parse as _parse_protocol, check as _check_protocol

_Row = Mapping[str, Any]
_Number = int | float


@dataclass(frozen=True)
class _Point:
    index: int
    progress: _Number
    quality: _Number
    cost: _Number


def _csv_rows(raw: bytes) -> Iterator[tuple[int, _Row]]:
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    names = next(reader, [])
    if not names or not all(n.strip() for n in names) or len(set(names)) != len(names):
        raise ValueError("CSV needs distinct, nonempty column names")
    for index, values in enumerate(reader):
        if len(values) != len(names):
            raise ValueError(f"CSV record {index} has {len(values)} cells for {len(names)} columns")
        yield index, dict(zip(names, values))


def _point(index: int, row: _Row, columns: tuple[str, str, str], *, from_csv: bool) -> _Point:
    def read(name: str) -> _Number:
        value = coerce(row.get(name), from_csv)
        if not _number(value):
            raise ValueError(f"row {index} needs a finite number in {name!r}")
        return value

    point = _Point(index, *(read(name) for name in columns))
    if point.cost < 0:
        raise ValueError(f"row {index} has negative cost")
    return point


def _select(
    points: Iterable[_Point], better: str, target: _Number | None, budget: _Number | None,
) -> _Point | None:
    def rank(p: _Point) -> _Number:
        return p.quality if better == "lower" else -p.quality

    if target is not None:
        limit = target if better == "lower" else -target
        eligible = (p for p in points if rank(p) <= limit)
        return min(eligible, key=lambda p: (p.cost, rank(p), p.progress), default=None)
    assert budget is not None
    eligible = (p for p in points if p.cost <= budget)
    return min(eligible, key=lambda p: (rank(p), p.cost, p.progress), default=None)


def _validate(match: Any, method: Any, baseline: Any, candidate: Any, progress: Any, quality: Any,
              cost: Any, better: Any, target: Any, budget: Any) -> None:
    if not isinstance(match, list) or not match:
        raise ValueError("match must be a nonempty list of case columns")
    columns = [*match, method, progress, quality, cost]
    if any(not isinstance(s, str) or not s.strip() for s in columns) or len(columns) != len(set(columns)):
        raise ValueError("column names must be distinct and nonempty")
    if any(not isinstance(s, str) or not s.strip() for s in (baseline, candidate)) or baseline == candidate:
        raise ValueError("name two distinct methods")
    if better not in ("lower", "higher"):
        raise ValueError("better must be 'lower' or 'higher'")
    if (target is None) == (budget is None):
        raise ValueError("specify exactly one of target or budget")
    if target is not None and not _number(target):
        raise ValueError("target must be finite")
    if budget is not None and (not _number(budget) or budget < 0):
        raise ValueError("budget must be finite and nonnegative")


def _result(match: list[str], method: str, baseline: str, candidate: str, progress: str, quality: str,
            cost: str, better: str, target: _Number | None, budget: _Number | None) -> dict[str, Any]:
    return {
        "status": "incomplete", "issues": [], "pairs": [], "source_sha256": None, "source": "records",
        "match": match.copy(), "method": method, "baseline": baseline, "candidate": candidate,
        "progress": progress, "quality": quality, "better": better, "cost": cost,
        "target": target, "budget": budget, "metric": cost if target is not None else quality,
    }


def _rows(source: str | os.PathLike[str] | Iterable[_Row], result: dict[str, Any]) -> Iterable[tuple[int, _Row]]:
    if isinstance(source, (str, os.PathLike)):
        path = Path(source)
        if path.is_dir():
            path = path / "report.json"
        raw = path.read_bytes()
        result["source_sha256"] = sha256(raw).hexdigest()
        result["source"] = "csv" if path.suffix.lower() == ".csv" else "report"
        return _csv_rows(raw) if result["source"] == "csv" else _report_rows(raw)
    return enumerate(source)


_Groups = dict[_Key, dict[str, dict[_Number, _Point]]]


def _observe(rows: Iterable[tuple[int, _Row]], r: Mapping[str, Any],
             ) -> tuple[list[Observation], list[_Point], _Groups]:
    """Parse each requested observation once, rejecting ambiguous progress values."""
    match, method, names = r["match"], r["method"], (r["baseline"], r["candidate"])
    columns = (r["progress"], r["quality"], r["cost"])
    observations: list[Observation] = []
    points: list[_Point] = []
    groups: _Groups = {}
    for index, row in rows:
        if not isinstance(row, Mapping):
            raise ValueError(f"row {index} must be a mapping")
        name = row.get(method)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"row {index} lacks a method name in {method!r}")
        if name not in names:
            continue
        key = tuple(_identity(row.get(k), f"row {index} column {k!r}") for k in match)
        if any(isinstance(v, str) and not v.strip() for _, v in key):
            raise ValueError(f"row {index} has a blank case identifier")
        point = _point(index, row, columns, from_csv=r["source"] == "csv")
        series = groups.setdefault(key, {}).setdefault(name, {})
        if point.progress in series:
            previous = series[point.progress].index
            raise ValueError(f"duplicate progress in rows {previous} and {index}, include replicate IDs in match")
        series[point.progress] = point
        observations.append((index, row, key, name))
        points.append(point)
    return observations, points, groups


def _pair(groups: _Groups, keys: Iterable[_Key], r: Mapping[str, Any], issues: list[str],
          qualifier: str = "") -> list[dict[str, Any]]:
    match, baseline, candidate = r["match"], r["baseline"], r["candidate"]
    better, target, budget = r["better"], r["target"], r["budget"]
    pairs = []
    for key in keys:
        series = groups[key]
        case = _match_values(match, key)
        for name in (baseline, candidate):
            if name not in series:
                raise ValueError(f"missing method {name!r} for {case}")
        left = _select(series[baseline].values(), better, target, budget)
        right = _select(series[candidate].values(), better, target, budget)
        pair = {
            "match": case, "baseline": asdict(left) if left else None, "candidate": asdict(right) if right else None,
            "delta": None, "direction": None,
        }
        if left and right:
            if target is not None:
                pair.update(_difference(left.cost, right.cost, "lower"))
            else:
                pair.update(_difference(left.quality, right.quality, better))
        else:
            for name, point in ((baseline, left), (candidate, right)):
                if point is None:
                    issues.append(f"no {qualifier}observation of {name!r} meets the requested bound for {case}")
        pairs.append(pair)
    return pairs


def review_methods(
    source: str | os.PathLike[str] | Iterable[_Row],
    *,
    match: list[str],
    method: str,
    baseline: str,
    candidate: str,
    progress: str,
    quality: str,
    better: Literal["lower", "higher"],
    cost: str,
    target: _Number | None = None,
    budget: _Number | None = None,
) -> dict[str, Any]:
    """Pair methods within cases using actual observations, without interpolation.

    Supply a saved run, a CSV file or records such as df.to_dict("records").
    Each (match values, method, progress) must identify a single observation.
    Specify either a quality target or a cost budget. See docs/review.md.
    """
    _validate(match, method, baseline, candidate, progress, quality, cost, better, target, budget)
    result = _result(match, method, baseline, candidate, progress, quality, cost, better, target, budget)
    try:
        rows = _rows(source, result)
        _, _, groups = _observe(rows, result)
        if not groups:
            raise ValueError("no observations for either requested method")
        pairs = _pair(groups, groups.keys(), result, result["issues"])
    except (ValueError, csv.Error, RecursionError) as exc:
        result["issues"].append(str(exc))
        return result

    result.update(status="unmet" if result["issues"] else "comparable", pairs=pairs)
    return result


def review_protocol(
    source: str | os.PathLike[str] | Iterable[_Row],
    protocol: str | os.PathLike[str] | Mapping[str, Any],
) -> dict[str, Any]:
    """Review methods under a versioned JSON protocol of expected cases and checks.

    The protocol declares the review fields, every expected case (including
    replicate IDs), units, optional per-case reference digests and numeric
    constraints. An invalid protocol raises ValueError, an unreadable file
    OSError. Data problems and failed checks return status "incomplete"
    without pairs. See docs/review-protocol.md.
    """
    digest = None
    if isinstance(protocol, (str, os.PathLike)):
        raw = Path(protocol).read_bytes()
        digest = sha256(raw).hexdigest()
        declared = _parse_protocol(raw)
    elif isinstance(protocol, Mapping):
        declared = _parse_protocol(protocol)
    else:
        raise ValueError("protocol must be a path or a mapping")
    options = {f: declared.review.get(f) for f in ("match", "method", "baseline", "candidate", "progress",
                                                    "quality", "cost", "better", "target", "budget")}
    try:
        _validate(**options)
    except ValueError as exc:
        raise ValueError(f"protocol: review: {exc}") from None

    result = _result(**options)
    result["protocol"] = declared.summary(digest)
    result["checks"] = None
    try:
        rows = _rows(source, result)
        observations, points, groups = _observe(rows, result)
        issues, excluded, summary = _check_protocol(declared, observations, from_csv=result["source"] == "csv")
        summary["excluded_rows"] = sorted(excluded)
        result["checks"] = summary
        if issues:
            result["issues"].extend(issues)
            return result
        for point, (_, _, key, name) in zip(points, observations):
            if point.index in excluded:
                del groups[key][name][point.progress]
        # Checks passed, so groups hold exactly the declared cases. Keep their order.
        pairs = _pair(groups, [case.key for case in declared.cases], result, result["issues"], "admissible ")
    except (ValueError, csv.Error, RecursionError) as exc:
        result["issues"].append(str(exc))
        return result

    result.update(status="unmet" if result["issues"] else "comparable", pairs=pairs)
    return result
