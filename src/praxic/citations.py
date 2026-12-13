"""Portable references to individual returned results in saved reports."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from ._evidence import check_branch, coverage_flags, is_number, load_json, workflow_issue
from ._format import REPORT_FORMAT_VERSION, _validate_hex64

__all__ = ["check_citation", "cite_result"]

_Object = dict[str, Any]


def _read(path: Path | bytes) -> tuple[bytes, _Object]:
    try:
        raw = path if isinstance(path, bytes) else path.read_bytes()
        data = load_json(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ValueError("Cannot read strict UTF-8 JSON evidence") from None
    if not isinstance(data, dict) or not data:
        raise ValueError("Expected a JSON object")
    return raw, data


def _coverage(report: _Object) -> str:
    version = report.get("format_version")
    if report.get("saved_run") is not True or type(version) is not int or version != REPORT_FORMAT_VERSION:
        raise ValueError("Expected a supported saved report")
    if issue := workflow_issue(report):
        raise ValueError(issue)
    if report.get("dry_run") is not False:
        raise ValueError("Expected dry_run to be false")
    count, rows = report.get("branch_count"), report.get("branches")
    if type(count) is not int or not isinstance(rows, list) or not rows or len(rows) != count:
        raise ValueError("Missing or inconsistent branch_count")
    flags = coverage_flags(report)
    if flags - {"selected", "limited", "omitted"} or ("omitted" in flags and not flags & {"selected", "limited"}):
        raise ValueError("Incomplete evaluation source")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid branch record")
        check_branch(row, count, report.get("selection"))
        if row["index"] in seen:
            raise ValueError("Duplicate branch index")
        seen.add(row["index"])
        if row["error"] is not None or row.get("dry_run_stopped") is not None:
            raise ValueError("Failed, dry-run or incomplete branch")
        _field_map(row["outputs"])
    if "selected" in flags:
        return "selected_limited" if "limited" in flags else "selected"
    return "limited" if "limited" in flags else "full"


def _token(value: Any) -> bool:
    # Only short, single labels can cross the sharing boundary.
    return isinstance(value, str) and re.fullmatch(r"[\w.$+@%-]{1,256}", value) is not None


def _field_map(value: Any) -> _Object:
    if isinstance(value, dict):
        if not any(k.startswith("$") for k in value):
            return value
        if value.keys() == {"$map"}:
            fields = value["$map"]
            if isinstance(fields, dict) and any(k.startswith("$") for k in fields):
                return fields
    raise ValueError("Expected a named output mapping")


def _resolve(outputs: _Object, parts: list[str | int]) -> tuple[list[str | int], Any]:
    path = []
    value = outputs
    for part in parts:
        if isinstance(value, dict) and value.keys() == {"$tuple"}:
            value = value["$tuple"]
            if not isinstance(value, list):
                raise ValueError("Invalid tuple")
        if isinstance(value, list):
            if isinstance(part, str) and re.fullmatch(r"0|[1-9][0-9]{0,18}", part):
                part = int(part)
            if type(part) is not int or not 0 <= part < len(value):
                raise ValueError("Expected an in-range sequence index")
        else:
            if isinstance(value, dict) and value.keys() == {"$record", "data"}:
                if not isinstance(value["$record"], str) or not value["$record"]:
                    raise ValueError("Invalid record")
                value = value["data"]
            value = _field_map(value)
            if not _token(part) or part not in value:
                raise ValueError("Missing or unsupported output field")
        value = value[part]
        path.append(part)
    return path, value


def _result(value: Any) -> _Object:
    if is_number(value) or type(value) is bool or _token(value):
        return {"kind": "scalar", "type": type(value).__name__, "value": value}
    if isinstance(value, dict) and value.keys() == {"$artifact"}:
        desc = value["$artifact"]
        if isinstance(desc, dict) and isinstance(desc.get("path"), str) and desc["path"]:
            size, cid = desc.get("size_bytes"), desc.get("content_id")
            if type(size) is int and size >= 0 and _validate_hex64(cid):
                return {"kind": "artifact", "content_id": cid, "size_bytes": size}
        raise ValueError("Invalid artifact descriptor")
    raise ValueError("Expected a finite scalar, public label or artifact")


def cite_result(run: str | Path, *, branch: int, output: str | list[str | int] | tuple[str | int, ...]) -> _Object:
    """Cite a saved branch index and literal field or sequence of path components."""
    return _cite(run, branch=branch, output=output)


def _cite(run: str | Path | bytes, *, branch: int, output: str | list | tuple) -> _Object:
    if type(branch) is not int or branch < 0:
        raise ValueError("Expected a nonnegative branch index")
    parts = [output] if isinstance(output, str) else output
    if not isinstance(parts, (list, tuple)) or not parts:
        raise ValueError("Expected a nonempty output path")
    if isinstance(run, bytes):
        raw, report = _read(run)
    else:
        path = Path(run)
        raw, report = _read(path / "report.json" if path.is_dir() else path)
    coverage = _coverage(report)
    row = next((b for b in report["branches"] if b["index"] == branch), None)
    if row is None:
        raise ValueError("Branch index absent from saved run")
    choices = row["choices"]
    if not all(_token(k) and _token(v) for k, v in choices.items()):
        raise ValueError("Choice names and labels must be public tokens")
    route, value = _resolve(row["outputs"], list(parts))
    return {"praxic_citation": 1, "report_sha256": hashlib.sha256(raw).hexdigest(),
            "coverage": coverage, "branch": branch, "choices": choices,
            "output": route, "result": _result(value)}


def check_citation(run: str | Path, citation: str | Path | _Object) -> _Object:
    """Reconstruct a citation from one read of the report. Never resolve artifacts."""
    return _check_citation(run, citation)


def _check_citation(run: str | Path | bytes, citation: str | Path | _Object) -> _Object:
    try:
        if isinstance(citation, (str, Path)):
            _, citation = _read(Path(citation))
        if (not isinstance(citation, dict) or type(citation.get("praxic_citation")) is not int
                or citation["praxic_citation"] != 1 or not _validate_hex64(citation.get("report_sha256"))
                or not isinstance(citation.get("output"), list)
                or not isinstance(citation.get("choices"), dict)
                or not all(isinstance(k, str) for k in citation["choices"])
                or not isinstance(citation.get("result"), dict)
                or not isinstance(citation.get("coverage"), str)):
            raise ValueError("Invalid citation")
        expected = _cite(run, branch=citation["branch"], output=citation["output"])
        # JSON spelling distinguishes true, 1, 1.0 and signed zero unlike Python equality.
        matches = json.dumps(expected, sort_keys=True) == json.dumps(citation, sort_keys=True, allow_nan=False)
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        return {"status": "incomplete", "issues": ["Cannot resolve citation from the supplied evidence"]}
    if not matches:
        return {"status": "mismatch", "issues": ["Report digest or cited fields differ"]}
    return {"status": "verified", "coverage": expected["coverage"], "issues": []}
