"""Read saved run metadata and possible file dependencies without loading a run."""

from __future__ import annotations

import os
import re
from hashlib import sha256
from pathlib import Path
from typing import Any

from ._evidence import coverage_flags, decisions_from_json, load_json, workflow_issue
from ._format import REPORT_FORMAT_VERSION

__all__ = ["inspect_run"]

_COUNTS = {"HIT": "hit", "REUSED": "reused", "MISS": "fresh"}
_LIMITATIONS = [
    "Equal bytes can match unrelated files. Matches are possible dependencies only.",
    "Control flow and scalar returns cannot be traced through file content IDs.",
    "Older reports may lack request identities. Missing links can hide downstream calls.",
]


def _cid(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid content ID")
    return value


def _inputs(call):
    identity = call.get("request_identity")
    inputs = identity.get("inputs") if isinstance(identity, dict) else None
    if not isinstance(inputs, dict):
        raise ValueError("missing inputs")
    return {_cid(cid) for value in inputs.values()
            for cid in (value if isinstance(value, list) else [value])}


def _artifacts(value):
    """Walk encoded values, respecting escaped user keys and opaque descriptors."""
    if isinstance(value, list):
        for item in value:
            yield from _artifacts(item)
    elif isinstance(value, dict):
        if value.keys() == {"$artifact"}:
            descriptor = value["$artifact"]
            yield _cid(descriptor.get("content_id") if isinstance(descriptor, dict) else None)
        elif value.keys() == {"$map"}:
            if not isinstance(value["$map"], dict):
                raise ValueError("invalid map")
            for item in value["$map"].values():
                yield from _artifacts(item)
        elif value.keys() == {"$record", "data"}:
            yield from _artifacts(value["data"])
        elif value.keys() == {"$tuple"} and isinstance(value["$tuple"], list):
            yield from _artifacts(value["$tuple"])
        elif not any(key.startswith("$") for key in value):
            for item in value.values():
                yield from _artifacts(item)
        elif value.keys() not in ({"$path"}, {"$float"}):
            raise ValueError("unknown output encoding")


def _trace(index, calls, outputs, trace, issues):
    reachable = set()
    sources, downstream, returned = [], [], []
    for position, call in enumerate(calls):
        try:
            inputs = _inputs(call)
        except ValueError:
            issues.append(f"branch {index} call {position} lacks valid request inputs")
            inputs = set()
        ids = call.get("content_ids")
        try:
            if not isinstance(ids, dict) or not ids:
                raise ValueError
            produced = {_cid(cid) for cid in ids.values()}
        except ValueError:
            issues.append(f"branch {index} call {position} lacks valid output IDs")
            produced = set()
        if call.get("stage") == trace["stage"]:
            sources.append(position)
        elif reachable.intersection(inputs):
            downstream.append({"position": position, "stage": call.get("stage")})
        else:
            continue
        reachable.update(produced)

    for name, value in outputs.items():
        try:
            if reachable.intersection(set(_artifacts(value))):
                returned.append(name)
        except (ValueError, RecursionError):
            issues.append(f"branch {index} has an unreadable returned artifact or value")
    if sources:
        trace["branches"].append({"index": index, "sources": sources,
                                  "downstream": downstream, "outputs": sorted(returned)})


def _labels(labels):
    # Automatic labels can be stringified Paths or Artifact representations.
    if isinstance(labels, dict) and all(isinstance(v, str) for v in labels.values()):
        return {key: None if "/" in value or "\\" in value else value
                for key, value in labels.items()}
    return None


def _warning_count(record):
    warnings = record.get("warnings")
    if isinstance(warnings, list) and all(isinstance(w, str) for w in warnings):
        return len(warnings)
    return None


def _summarize(report, result):
    issues = result["issues"]
    if not isinstance(report, dict) or report.get("saved_run") is not True:
        issues.append("expected a saved run")
        return
    version = report.get("format_version")
    if type(version) is not int or version != REPORT_FORMAT_VERSION:
        issues.append("unsupported report format_version")
        return
    if issue := workflow_issue(report):
        issues.append(issue)
    if report.get("dry_run") is not False:
        issues.append("dry run or unknown dry-run status")
    for flag in ("selection", "branch_limit", "max_branches"):
        if report.get(flag) is not None:
            issues.append(f"partial run ({flag})")
    result["warning_count"] = _warning_count(report)
    if result["warning_count"] is None:
        issues.append("missing or invalid report warnings")
    branches = report.get("branches")
    if not isinstance(branches, list) or not branches:
        issues.append("missing or empty branches")
        return
    try:
        if coverage_flags(report, inherited_only=True):
            issues.append("partial run (evaluation source)")
    except ValueError as exc:
        issues.append(str(exc))
    count = report.get("branch_count")
    if type(count) is not int or count != len(branches):
        issues.append("inconsistent branch_count")
    seen, names = set(), set()
    recorded_warnings = set(report["warnings"]) if result["warning_count"] is not None else set()
    for branch in branches:
        index = branch.get("index") if isinstance(branch, dict) else None
        if type(index) is not int or index < 0 or index in seen:
            issues.append("invalid or duplicate branch index")
            continue
        seen.add(index)
        # A selection keeps the original branch indices, including legitimate gaps.
        if index >= len(branches) and not report.get("selection"):
            issues.append("noncontiguous branch indices")
        if "error" not in branch or (branch["error"] is not None and not isinstance(branch["error"], str)):
            issues.append(f"branch {index} lacks error status")
        elif branch["error"] is not None:
            result["failures"].append(index)
            issues.append(f"branch {index} failed")
        if branch.get("dry_run_stopped") is not None or branch.get("dry_run", False) is not False:
            issues.append(f"branch {index} dry run")
        labels = _labels(branch.get("choices"))
        if labels is None:
            issues.append(f"branch {index} lacks choice labels")
        elif "decisions" in branch:
            try:
                decisions_from_json(branch["decisions"], branch["choices"], where=f"branch {index}")
            except ValueError as exc:
                issues.append(str(exc))
        outputs = branch.get("outputs")
        if isinstance(outputs, dict) and outputs.keys() == {"$map"}:
            outputs = outputs["$map"]
        elif isinstance(outputs, dict) and any(k.startswith("$") for k in outputs):
            outputs = None
        if not isinstance(outputs, dict):
            issues.append(f"branch {index} lacks named outputs")
            outputs = None
        result["branches"].append({"index": index, "choices": labels,
                                   "outputs": sorted(outputs) if outputs is not None else None})
        calls = branch.get("stages")
        if not isinstance(calls, list) or any(
            not isinstance(c, dict) or not isinstance(c.get("stage"), str) or not c["stage"]
            for c in calls
        ):
            issues.append(f"branch {index} lacks a valid stage list")
            continue
        for position, call in enumerate(calls):
            names.add(call["stage"])
            status = call.get("status")
            if (not isinstance(status, str) or status not in _COUNTS or call.get("dry_run") is not False
                    or call.get("cached", status == "HIT") is not (status == "HIT")
                    or call.get("reused", status == "REUSED") is not (status == "REUSED")):
                issues.append(f"branch {index} call {position} has uncertain execution status")
            else:
                result["counts"][_COUNTS[status]] += 1
            warnings = _warning_count(call)
            if warnings is None or not recorded_warnings.issuperset(call["warnings"]):
                issues.append(f"branch {index} call {position} has missing or inconsistent warnings")
        if result["trace"] is not None:
            _trace(index, calls, outputs or {}, result["trace"], issues)
    for field, key in (("cache_hits", "hit"), ("reused", "reused"), ("cache_misses", "fresh")):
        if field in report and (type(report[field]) is not int or report[field] != result["counts"][key]):
            issues.append(f"inconsistent {field}")
    result["stages"] = sorted(names)
    if result["trace"] is not None and not result["trace"]["branches"]:
        issues.append("requested stage not found")


def inspect_run(run: str | os.PathLike[str], *, stage: str | None = None) -> dict[str, Any]:
    """Summarize a saved report, optionally tracing an exact stage name within each branch."""
    if stage is not None and (not isinstance(stage, str) or not stage.strip()):
        raise ValueError("stage must be a nonempty name")
    result = {
        "status": "incomplete", "report_sha256": None, "issues": [], "branches": [],
        "stages": [], "counts": dict.fromkeys(_COUNTS.values(), 0),
        "failures": [], "warning_count": None,
        "trace": None if stage is None else {
            "stage": stage, "branches": [], "limitations": _LIMITATIONS.copy(),
        },
    }
    try:
        path = Path(run)
        raw = (path / "report.json" if path.is_dir() else path).read_bytes()
    except (OSError, ValueError):
        result["issues"].append("cannot read report")
        return result
    result["report_sha256"] = sha256(raw).hexdigest()
    try:
        report = load_json(raw)
    except (ValueError, RecursionError):
        result["issues"].append("invalid report JSON")
        return result
    _summarize(report, result)
    if not result["issues"]:
        result["status"] = "complete"
    return result
