"""Check a saved run against a separate, versioned JSON protocol of named numeric thresholds.

    evidence = verify("results/sweep", "checks.json")   # report.json or its directory
    evidence["status"]                                 # "pass", "fail" or "incomplete"

The protocol is plain data: each check names one numeric measurement per branch (a saved
output, or a stage's recorded time), an operator and a threshold. Nothing in the report or
the protocol is evaluated or executed; both files are only parsed as JSON. Verification
trusts the report as written: it checks recorded numbers, it does not re-run, isolate or
attest the computation that produced them.

A branch check passes only on a finite number that satisfies the threshold. Missing,
non-numeric and non-finite measurements, failed branches, dry runs, partial (`select=`)
reports and reports without branches are "incomplete", never "pass". See docs/verification.md.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

from ._format import REPORT_FORMAT_VERSION

__all__ = [
    "EVIDENCE_FORMAT",
    "EVIDENCE_VERSION",
    "PROTOCOL_FORMAT",
    "PROTOCOL_VERSION",
    "verify",
]

PROTOCOL_FORMAT = "praxic-verification-protocol"
PROTOCOL_VERSION = 1
EVIDENCE_FORMAT = "praxic-verification-evidence"
EVIDENCE_VERSION = 1

PASS, FAIL, INCOMPLETE = "pass", "fail", "incomplete"

_OPS = ("<", "<=", ">", ">=", "within")
_TIMING_METRICS = ("time_s", "wall_time_s")
_PROTOCOL_KEYS = {"format", "version", "name", "description", "checks"}
_CHECK_KEYS = {"name", "description", "output", "stage", "group", "metric", "where", "op", "value", "tolerance"}


# ---------------------------------------------------------------------------- public API


def verify(report_path: str | os.PathLike[str], protocol_path: str | os.PathLike[str]) -> dict[str, Any]:
    """Apply the protocol at `protocol_path` to the saved run at `report_path`.

    `report_path` is a `report.json` file or the directory holding one. Returns JSON-ready
    evidence (see docs/verification.md) whose `"status"` is `"pass"`, `"fail"` or `"incomplete"`.
    Raises `ValueError` for a malformed protocol or a file that is not a readable saved report,
    and `OSError` when a file cannot be read.
    """
    try:
        from .hashing import blake3_bytes
    except ModuleNotFoundError as exc:
        if exc.name != "blake3":
            raise
        raise RuntimeError("Verification needs BLAKE3. Install praxic-review[verify] or run python -m pip install blake3") from exc
    report_file = Path(report_path)
    if report_file.is_dir():
        report_file = report_file / "report.json"
    report_raw = report_file.read_bytes()
    protocol_raw = Path(protocol_path).read_bytes()

    protocol = _parse_protocol(_load_json(protocol_raw, protocol_path, "protocol"))
    report = _load_json(report_raw, report_file, "report")
    _check_report(report, report_file)

    branches = report["branches"]
    report_reasons: list[str] = []
    if report.get("dry_run") is True:
        report_reasons.append("dry-run report: outputs are placeholders")
    if not branches:
        report_reasons.append("report has no branches")
    if any(b.get("error") is not None or b.get("dry_run_stopped") is not None for b in branches):
        report_reasons.append("one or more branches failed or stopped early")
    if report.get("branch_limit") is not None or report.get("max_branches") is not None:
        report_reasons.append("run was limited by max_branches")
    if report.get("selection") is not None:
        report_reasons.append("report holds only the branches selected by select=; verify the full run")

    checks = [_run_check(check, branches, dry_run=report.get("dry_run") is True) for check in protocol["checks"]]
    statuses = [c["status"] for c in checks] + [INCOMPLETE] * bool(report_reasons)
    by_kind = {
        kind: _combine([c["status"] for c in checks if c["kind"] == kind])
        for kind in ("result", "timing")
        if any(c["kind"] == kind for c in checks)
    }
    return {
        "format": EVIDENCE_FORMAT,
        "version": EVIDENCE_VERSION,
        "status": _combine(statuses),
        "by_kind": by_kind,
        "report": {
            "path": str(report_file),
            "content_id": blake3_bytes(report_raw),
            "format_version": report["format_version"],
            "branch_count": len(branches),
            "dry_run": report.get("dry_run") is True,
        },
        "protocol": {
            "path": str(protocol_path),
            "content_id": blake3_bytes(protocol_raw),
            "version": protocol["version"],
            "name": protocol.get("name"),
        },
        "reasons": report_reasons,
        "summary": {s: sum(1 for c in checks if c["status"] == s) for s in (PASS, FAIL, INCOMPLETE)},
        "checks": checks,
    }


# ---------------------------------------------------------------------------- loading


def _unique_keys(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate JSON key")
    return obj


def _load_json(raw: bytes, path: Any, what: str) -> Any:
    try:
        return json.loads(raw, object_pairs_hook=_unique_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"{what} {path} is not valid JSON: {e}") from None


def _check_report(report: Any, path: Path) -> None:
    if not isinstance(report, dict) or report.get("saved_run") is not True:
        raise ValueError(f"{path} is not a saved run report (no \"saved_run\": true)")
    version = report.get("format_version")
    if not _is_int(version) or version < 1:
        raise ValueError(f"{path} has no integer format_version")
    if version > REPORT_FORMAT_VERSION:
        raise ValueError(f"{path} has format_version {version}; this verifier reads up to {REPORT_FORMAT_VERSION}")
    branches = report.get("branches")
    if not isinstance(report.get("dry_run"), bool):
        raise ValueError(f"{path} requires a boolean dry_run flag")
    if not isinstance(branches, list) or not all(isinstance(b, dict) for b in branches):
        raise ValueError(f"{path} has no list of branch objects under \"branches\"")


    count = report.get("branch_count")
    if not _is_int(count) or count != len(branches):
        raise ValueError(f"{path} has an inconsistent branch_count")
    seen = set()
    for b in branches:
        index = b.get("index")
        if not _is_int(index) or index < 0 or index in seen:
            raise ValueError(f"{path} has a missing, invalid or duplicate branch index")
        seen.add(index)
        choices = b.get("choices")
        if not isinstance(choices, dict) or not all(isinstance(v, str) for v in choices.values()):
            raise ValueError(f"{path} has invalid choice labels for branch {index}")
        if "error" not in b or not isinstance(b.get("stages"), list):
            raise ValueError(f"{path} has an incomplete branch record at index {index}")


def _parse_protocol(p: Any) -> dict[str, Any]:
    """Validate a protocol document and return it unchanged. Raises `ValueError`."""
    if not isinstance(p, dict):
        raise ValueError("protocol must be a JSON object")
    if p.get("format") != PROTOCOL_FORMAT:
        raise ValueError(f"protocol \"format\" must be {PROTOCOL_FORMAT!r}")
    if p.get("version") != PROTOCOL_VERSION or not _is_int(p.get("version")):
        raise ValueError(f"protocol \"version\" {p.get('version')!r} is not supported (expected {PROTOCOL_VERSION})")
    _no_unknown_keys(p, _PROTOCOL_KEYS, "protocol")
    for key in ("name", "description"):
        if key in p and not isinstance(p[key], str):
            raise ValueError(f"protocol {key!r} must be a string")
    checks = p.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError("protocol needs a non-empty \"checks\" list")
    seen: set[str] = set()
    for i, c in enumerate(checks):
        where = f"checks[{i}]"
        if not isinstance(c, dict):
            raise ValueError(f"{where} must be an object")
        _no_unknown_keys(c, _CHECK_KEYS, where)
        name = c.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{where} needs a non-empty string \"name\"")
        if name in seen:
            raise ValueError(f"duplicate check name {name!r}")
        seen.add(name)
        where = f"check {name!r}"
        if ("output" in c) == ("stage" in c):
            raise ValueError(f"{where} needs exactly one of \"output\" (result) or \"stage\" (timing)")
        if "output" in c:
            out = c["output"]
            path = out if isinstance(out, list) else [out]
            if not path or not all(isinstance(k, str) and k for k in path):
                raise ValueError(f"{where}: \"output\" must be a key or a non-empty list of keys")
            for key in ("group", "metric"):
                if key in c:
                    raise ValueError(f"{where}: {key!r} only applies to stage timing checks")
        else:
            if not isinstance(c["stage"], str) or not c["stage"]:
                raise ValueError(f"{where}: \"stage\" must be a non-empty string")
            if "group" in c and not (c["group"] is None or isinstance(c["group"], str)):
                raise ValueError(f"{where}: \"group\" must be a string or null")
            if c.get("metric", "time_s") not in _TIMING_METRICS:
                raise ValueError(f"{where}: \"metric\" must be one of {list(_TIMING_METRICS)}")
        if c.get("op") not in _OPS:
            raise ValueError(f"{where}: \"op\" must be one of {list(_OPS)}")
        if not _is_finite_number(c.get("value")):
            raise ValueError(f"{where}: \"value\" must be a finite number")
        if c["op"] == "within":
            tol = c.get("tolerance")
            if not _is_finite_number(tol) or tol < 0:
                raise ValueError(f"{where}: op \"within\" needs a finite \"tolerance\" >= 0")
        elif "tolerance" in c:
            raise ValueError(f"{where}: \"tolerance\" only applies to op \"within\"")
        sel = c.get("where", {})
        if not isinstance(sel, dict) or not all(
            all(_is_label(v) for v in (vals if isinstance(vals, list) else [vals])) and vals != []
            for vals in sel.values()
        ):
            raise ValueError(f"{where}: \"where\" maps choice names to a label or a non-empty list of labels")
    return p


def _no_unknown_keys(obj: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise ValueError(f"{where} has unknown key(s) {unknown}; allowed: {sorted(allowed)}")


# ---------------------------------------------------------------------------- checking


def _run_check(c: dict[str, Any], branches: list[dict[str, Any]], *, dry_run: bool) -> dict[str, Any]:
    kind = "result" if "output" in c else "timing"
    if kind == "result":
        measure: dict[str, Any] = {"output": c["output"]}
    else:
        measure = {"stage": c["stage"], "metric": c.get("metric", "time_s")}
        if "group" in c:
            measure["group"] = c["group"]
    where = {k: [_label(v) for v in (vals if isinstance(vals, list) else [vals])] for k, vals in c.get("where", {}).items()}

    rows = []
    for b in branches:
        labels = b.get("choices") if isinstance(b.get("choices"), dict) else {}
        if not all(labels.get(k) in vals for k, vals in where.items()):
            continue
        rows.append(_check_branch(c, kind, b, labels, dry_run))

    reasons = [] if rows else ["no branch matches \"where\"" if where else "no branches to check"]
    status = _combine([r["status"] for r in rows]) if rows else INCOMPLETE
    out: dict[str, Any] = {"name": c["name"], "kind": kind, "status": status, "measure": measure, "op": c["op"], "value": c["value"]}
    if c["op"] == "within":
        out["tolerance"] = c["tolerance"]
    if where:
        out["where"] = where
    if "description" in c:
        out["description"] = c["description"]
    out["reasons"] = reasons
    out["branches"] = rows
    return out


def _check_branch(c: dict[str, Any], kind: str, b: dict[str, Any], labels: dict[str, Any], dry_run: bool) -> dict[str, Any]:
    row: dict[str, Any] = {"index": b.get("index"), "choices": labels, "status": INCOMPLETE, "measured": None, "reason": None}
    if dry_run:
        row["reason"] = "dry-run report"
    elif b.get("error") is not None:
        row["reason"] = f"branch failed: {b['error']}"
    elif b.get("dry_run_stopped") is not None:
        row["reason"] = "branch stopped in a dry run"
    else:
        value, reason = (_output_value if kind == "result" else _timing_value)(c, b)
        if reason is None:
            value, reason = _as_number(value)
        if reason is not None:
            row["reason"] = reason
        else:
            row["measured"] = value
            row["status"] = PASS if _compare(value, c) else FAIL
    return row


def _output_value(c: dict[str, Any], b: dict[str, Any]) -> tuple[Any, str | None]:
    node: Any = b.get("outputs") or {}
    path = c["output"] if isinstance(c["output"], list) else [c["output"]]
    for i, key in enumerate(path):
        node = _unwrap_map(node)
        if not isinstance(node, dict) or key not in node:
            return None, f"missing output {'.'.join(path[: i + 1])!r}"
        node = node[key]
    return node, None


def _timing_value(c: dict[str, Any], b: dict[str, Any]) -> tuple[Any, str | None]:
    stages = [
        s
        for s in b.get("stages") or []
        if isinstance(s, dict) and s.get("stage") == c["stage"] and ("group" not in c or s.get("group") == c["group"])
    ]
    if not stages:
        return None, f"stage {c['stage']!r} not in branch"
    if len(stages) > 1:
        return None, f"stage {c['stage']!r} ran {len(stages)} times in branch; set \"group\" to pick one"
    s = stages[0]
    if s.get("dry_run") is not False:
        return None, "stage was not executed (dry run)"
    if s.get("cached") is not False or s.get("reused") is not False or s.get("status") != "MISS":
        return None, "stage was served from cache or reused, so this run did not time it"
    metric = c.get("metric", "time_s")
    if metric not in s:
        return None, f"stage has no {metric!r}"
    if _is_finite_number(s[metric]) and s[metric] < 0:
        return None, "negative stage time"
    return s[metric], None


def _as_number(v: Any) -> tuple[float | int | None, str | None]:
    v = _unwrap_map(v)
    if isinstance(v, dict) and set(v) == {"$float"}:  # saved-report tag for nan/inf
        return None, f"non-finite value ({v['$float']})"
    if v is None:
        return None, "value is null"
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None, f"value is not a number ({_json_type(v)})"
    if isinstance(v, float) and not math.isfinite(v):
        return None, f"non-finite value ({v})"
    return v, None


def _compare(x: float, c: dict[str, Any]) -> bool:
    op, t = c["op"], c["value"]
    if op == "<":
        return x < t
    if op == "<=":
        return x <= t
    if op == ">":
        return x > t
    if op == ">=":
        return x >= t
    try:
        return abs(x - t) <= c["tolerance"]  # "within"
    except OverflowError:
        return False


def _combine(statuses: list[str]) -> str:
    """Any fail -> fail; else any incomplete (or nothing at all) -> incomplete; else pass."""
    if FAIL in statuses:
        return FAIL
    if not statuses or INCOMPLETE in statuses:
        return INCOMPLETE
    return PASS


# ---------------------------------------------------------------------------- small helpers


def _unwrap_map(v: Any) -> Any:
    # Saved reports wrap dicts that have "$"-prefixed keys as {"$map": {...}}.
    if isinstance(v, dict) and set(v) == {"$map"} and isinstance(v["$map"], dict):
        return v["$map"]
    return v


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_finite_number(v: Any) -> bool:
    return _is_int(v) or (isinstance(v, float) and math.isfinite(v))


def _is_label(v: Any) -> bool:
    return isinstance(v, (str, bool)) or _is_finite_number(v)


def _label(v: Any) -> str:
    # Matches how saved reports label choice values: strings as-is, everything else via str().
    return v if isinstance(v, str) else str(v)


def _json_type(v: Any) -> str:
    if isinstance(v, dict):
        tags = [k for k in v if isinstance(k, str) and k.startswith("$")]
        return f"tagged {tags[0]}" if len(v) <= 2 and tags else "object"
    return {str: "string", list: "array", bool: "boolean"}.get(type(v), type(v).__name__)
