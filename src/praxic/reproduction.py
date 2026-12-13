"""Compare the recorded results of two complete saved runs."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
from itertools import zip_longest
from pathlib import Path, PureWindowsPath
from typing import Any

from ._format import REPORT_FORMAT_VERSION, _validate_hex64
from .comparison import _invalid_constant, _number, _unique_object

__all__ = ["compare_reproduction"]

_Labels = tuple[tuple[str, str], ...]
_Index = dict[_Labels, dict[str, Any]]


@dataclass(frozen=True)
class _Artifact:
    content_id: str
    size_bytes: int


@dataclass(frozen=True)
class _Record:
    name: str
    data: dict[str, Any]


@dataclass(frozen=True)
class _Path:
    text: str


def _public_name(name: str) -> bool:
    # Only choice names, labels and output keys can appear in diagnostics.
    return not (name.startswith("/") or PureWindowsPath(name).is_absolute())


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(map(_public_name, value)):
        raise ValueError("expected an output mapping with non-path keys")
    return {key: _decode(item) for key, item in value.items()}


def _decode(value: Any) -> Any:
    """Decode only known wire shapes, without a record registry or filesystem access."""
    if isinstance(value, list):
        return [_decode(item) for item in value]
    if not isinstance(value, dict):
        return value
    if not any(k.startswith("$") for k in value):
        return _mapping(value)
    keys = value.keys()
    if keys == {"$map"}:
        data = value["$map"]
        if isinstance(data, dict) and any(k.startswith("$") for k in data):
            return _mapping(data)
    if keys == {"$tuple"} and isinstance(value["$tuple"], list):
        return tuple(_decode(item) for item in value["$tuple"])
    if keys == {"$path"} and isinstance(value["$path"], str) and value["$path"]:
        return _Path(value["$path"])
    if keys == {"$record", "data"}:
        name = value["$record"]
        data = _decode(value["data"])
        if isinstance(name, str) and name and isinstance(data, dict):
            return _Record(name, data)
    if keys == {"$artifact"}:
        desc = value["$artifact"]
        if isinstance(desc, dict) and isinstance(desc.get("path"), str) and desc["path"]:
            size = desc.get("size_bytes")
            if _validate_hex64(desc.get("content_id")) and type(size) is int and size >= 0:
                return _Artifact(desc["content_id"], size)
        raise ValueError("artifact needs path, valid content_id and nonnegative integer size_bytes")
    raise ValueError("unsupported or malformed output tag")


def _finite_float(token: str) -> float:
    number = float(token)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def _index(raw: bytes) -> _Index:
    report = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant,
                        parse_float=_finite_float)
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

    rows: _Index = {}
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
            or s.get("status") not in ("HIT", "REUSED", "MISS") for s in stages
        ):
            raise ValueError(f"branch {index} has invalid or dry-run stages")
        choices = branch.get("choices")
        if not isinstance(choices, dict) or not all(
            isinstance(v, str) and _public_name(k) and _public_name(v) for k, v in choices.items()
        ):
            raise ValueError(f"branch {index} needs string choice labels without absolute paths")
        labels = tuple(sorted(choices.items()))
        if labels in rows:
            raise ValueError(f"branch {index} has duplicate choice labels")
        try:
            outputs = _decode(branch.get("outputs"))
        except ValueError as exc:
            raise ValueError(f"branch {index}: {exc}") from None
        if not isinstance(outputs, dict) or not outputs:
            raise ValueError(f"branch {index} needs nonempty named outputs")
        rows[labels] = outputs
    return rows


def compare_reproduction(
    baseline: str | os.PathLike[str],
    reproduced: str | os.PathLike[str],
    *,
    atol: float = 0.0,
    rtol: float = 0.0,
) -> dict[str, Any]:
    """Compare recorded outputs by exact choice labels. This does not establish fresh execution."""
    for name, value in (("atol", atol), ("rtol", rtol)):
        if not _number(value) or value < 0:
            raise ValueError(f"{name} must be a nonnegative finite number")

    issues: list[str] = []
    changes: list[dict[str, Any]] = []
    result = {"status": "incomplete", "atol": atol, "rtol": rtol, "changes": changes, "issues": issues}
    runs = []
    for side, source in (("baseline", baseline), ("reproduced", reproduced)):
        result[f"{side}_sha256"] = result[f"{side}_branches"] = None
        try:
            path = Path(source)
            raw = (path / "report.json" if path.is_dir() else path).read_bytes()
            result[f"{side}_sha256"] = sha256(raw).hexdigest()
            rows = _index(raw)
            result[f"{side}_branches"] = len(rows)
            runs.append(rows)
        except OSError as exc:
            issues.append(f"{side}: cannot read report.json ({type(exc).__name__})")
        except RecursionError:
            issues.append(f"{side}: report nesting too deep")
        except ValueError as exc:
            issues.append(f"{side}: {exc}")
    if issues:
        return result

    def change(kind: str, path: list[str | int]) -> None:
        changes.append({"choices": dict(labels), "kind": kind, "path": path})

    absent = object()

    def compare(a: Any, b: Any, path: list[str | int]) -> None:
        if a is absent:
            change("extra", path)
        elif b is absent:
            change("missing", path)
        elif _number(a) and _number(b):
            if a != b:
                # Avoid rounding large integers to floats or overflowing either side.
                x, y = Fraction(a), Fraction(b)
                if abs(x - y) > max(Fraction(atol), Fraction(rtol) * max(abs(x), abs(y))):
                    change("value", path)
        elif type(a) is not type(b):
            change("type", path)
        elif isinstance(a, _Record):
            if a.name != b.name:
                change("type", path)
            else:
                compare(a.data, b.data, path)
        elif isinstance(a, dict):
            for key in sorted(a.keys() | b.keys()):
                compare(a.get(key, absent), b.get(key, absent), [*path, key])
        elif isinstance(a, (list, tuple)):
            for i, (x, y) in enumerate(zip_longest(a, b, fillvalue=absent)):
                compare(x, y, [*path, i])
        elif a != b:
            change("value", path)

    left, right = runs
    for labels in sorted(left.keys() | right.keys()):
        if labels not in left:
            change("extra_branch", [])
        elif labels not in right:
            change("missing_branch", [])
        else:
            compare(left[labels], right[labels], [])
    result["status"] = "different" if changes else "match"
    return result
