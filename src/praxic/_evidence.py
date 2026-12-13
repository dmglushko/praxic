"""Shared JSON and saved-report checks for file-only analysis."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

from ._format import REPORT_FORMAT_VERSION, _validate_hex64


# Keys of one saved `compare()` decision, in wire order (see `BranchResult.decisions`).
DECISION_KEYS = ("name", "index", "label", "options", "labels_digest", "value_digest")


def decisions_from_json(data: Any, choice_labels: Mapping[str, str], *, where: str) -> list[dict[str, Any]] | None:
    """Validate a saved branch's optional `decisions` list; None when it was not recorded.

    Every decision must be well formed and agree with the branch's `choices` (same names, in
    any order, with the same labels), so the evidence cannot silently disagree with the rows."""
    if data is None:
        return None

    def bad(why: str) -> ValueError:
        return ValueError(f"{where}: malformed decisions ({why})")

    if not isinstance(data, list):
        raise bad("not a list")
    out: list[dict[str, Any]] = []
    for i, d in enumerate(data):
        if not isinstance(d, dict) or set(d) != set(DECISION_KEYS):
            raise bad(f"entry {i} must have exactly the keys {', '.join(DECISION_KEYS)}")
        name, index, label, options = d["name"], d["index"], d["label"], d["options"]
        if not isinstance(name, str) or not isinstance(label, str):
            raise bad(f"entry {i} name and label must be strings")
        if type(index) is not int or type(options) is not int or not 0 <= index < options:
            raise bad(f"entry {i} needs integers 0 <= index < options")
        if not _validate_hex64(d["labels_digest"]):
            raise bad(f"entry {i} labels_digest must be 64 lowercase hex digits")
        if d["value_digest"] is not None and not _validate_hex64(d["value_digest"]):
            raise bad(f"entry {i} value_digest must be 64 lowercase hex digits or null")
        out.append({k: d[k] for k in DECISION_KEYS})
    names = [d["name"] for d in out]
    if len(set(names)) != len(names):
        raise bad("a choice name occurs twice")
    if {d["name"]: d["label"] for d in out} != dict(choice_labels):
        raise bad("they do not match the branch's choices")
    return out


def unique_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate JSON key")
    return obj


def _invalid_constant(token: str) -> None:
    raise ValueError(f"invalid JSON number {token}")


def is_number(value: Any) -> bool:
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"invalid JSON number {token}")
    return value


def load_json(raw: bytes | str) -> Any:
    """Reject duplicate keys, nonstandard constants and overflowing exponents."""
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=_invalid_constant, parse_float=_finite_float)


WORKFLOW_DRIFT = "Declared files changed during execution. Repeat the workflow with stable inputs."


def workflow_issue(report: dict[str, Any]) -> str | None:
    if "workflow_evidence" not in report:
        return None
    data = report["workflow_evidence"]
    if isinstance(data, dict):
        if data.get("status") == "changed":
            return WORKFLOW_DRIFT
        if (data.get("status") == "stable" and set(data) == {"status", "snapshot_id"}
                and _validate_hex64(data.get("snapshot_id"))):
            return None
    return "Invalid workflow evidence"


def complete_report(raw: bytes) -> dict[str, Any]:
    """Read a complete run for pairing, table derivation or reproduction.

    Inspection and timing audits may still show useful evidence for a partial
    run. Those operations use load_json and report their own issues.
    """
    report = load_json(raw)
    # Inspect the saved fields directly. load_run supplies defaults for absent
    # flags and may instantiate registered records that comparison doesn't need.
    if not isinstance(report, dict) or report.get("saved_run") is not True:
        raise ValueError("expected a saved run")
    version = report.get("format_version")
    if type(version) is not int or version != REPORT_FORMAT_VERSION:
        raise ValueError("unsupported report format_version")
    if issue := workflow_issue(report):
        raise ValueError(issue)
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

        choices = branch.get("choices")
        if not isinstance(choices, dict) or not all(isinstance(v, str) for v in choices.values()):
            raise ValueError(f"branch {index} has invalid choice labels")
        decisions_from_json(branch.get("decisions"), choices, where=f"branch {index}")
        named_outputs(branch)
    return report


def named_outputs(branch: dict[str, Any]) -> dict[str, Any]:
    index = branch["index"]
    outputs = branch.get("outputs")
    # records.encode escapes output dictionaries containing a '$' key.
    if isinstance(outputs, dict) and outputs.keys() == {"$map"}:
        outputs = outputs["$map"]
    elif isinstance(outputs, dict) and any(k.startswith("$") for k in outputs):
        raise ValueError(f"branch {index} has invalid tagged outputs")
    if not isinstance(outputs, dict):
        raise ValueError(f"branch {index} lacks named outputs")
    return outputs
