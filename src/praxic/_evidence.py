"""Shared JSON and saved-report checks for file-only analysis."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._format import REPORT_FORMAT_VERSION, _validate_hex64


# Keys of one saved `compare()` decision, in wire order (see `BranchResult.decisions`).
DECISION_KEYS = ("name", "index", "label", "options", "labels_digest", "value_digest")
SOURCE_BRANCH = "source_branch"
"""Choice key used to select the saved branch for an evaluation."""


def decisions_from_json(data: Any, choice_labels: Mapping[str, str], *, where: str) -> list[dict[str, Any]]:
    """Validate a saved branch's decisions when the field is present.

    Every decision must be well formed and agree with the branch's `choices` (same names, in
    any order, with the same labels), so the evidence cannot silently disagree with the rows."""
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


def check_saved_report(report: Any, path: Path) -> None:
    """Check the envelope and row identities for both legacy and current runs."""
    if not isinstance(report, dict) or report.get("saved_run") is not True:
        raise ValueError(f"{path} is not a saved run report (no \"saved_run\": true)")
    version = report.get("format_version")
    if type(version) is not int or version < 1:
        raise ValueError(f"{path} has no integer format_version")
    if version > REPORT_FORMAT_VERSION:
        raise ValueError(f"{path} has format_version {version}. Praxic reads up to {REPORT_FORMAT_VERSION}")
    branches = report.get("branches")
    if not isinstance(report.get("dry_run"), bool):
        raise ValueError(f"{path} requires a boolean dry_run flag")
    if not isinstance(branches, list) or not all(isinstance(b, dict) for b in branches):
        raise ValueError(f"{path} has no list of branch objects under \"branches\"")

    count = report.get("branch_count")
    if type(count) is not int or count != len(branches):
        raise ValueError(f"{path} has an inconsistent branch_count")
    seen = set()
    for b in branches:
        index = b.get("index")
        if type(index) is not int or index < 0 or index in seen:
            raise ValueError(f"{path} has a missing, invalid or duplicate branch index")
        seen.add(index)
        choices = b.get("choices")
        if not isinstance(choices, dict) or not all(isinstance(v, str) for v in choices.values()):
            raise ValueError(f"{path} has invalid choice labels for branch {index}")
        if "error" not in b or not isinstance(b.get("stages"), list):
            raise ValueError(f"{path} has an incomplete branch record at index {index}")


def _limits(report: dict[str, Any], count: int) -> set[str]:
    flags = set()
    selection = report.get("selection")
    if selection is not None:
        if not isinstance(selection, dict) or not selection or any(
            not name or not isinstance(labels, list) or not labels
            or not all(isinstance(s, str) for s in labels) or len(set(labels)) != len(labels)
            for name, labels in selection.items()
        ):
            raise ValueError("Invalid selection")
        flags.add("selected")
    limits = [report[k] for k in ("branch_limit", "max_branches") if report.get(k) is not None]
    if any(type(n) is not int or n < count for n in limits) or len(set(limits)) > 1:
        raise ValueError("Invalid branch limit")
    if limits:
        flags.add("limited")
    return flags


def _legacy_evaluation(row: Any) -> bool:
    # Before evaluation_sources, evaluate() compared opaque BranchResult
    # objects under their decimal indices. An ordinary numeric choice with
    # this name has a typed value digest and remains unambiguous.
    choices = row.get("choices") if isinstance(row, dict) else None
    label = choices.get(SOURCE_BRANCH) if isinstance(choices, dict) else None
    if not isinstance(label, str) or not label.isascii() or not label.isdecimal():
        return False
    decisions = row.get("decisions")
    return not isinstance(decisions, list) or not any(
        isinstance(d, dict) and d.get("name") == SOURCE_BRANCH and _validate_hex64(d.get("value_digest"))
        for d in decisions
    )


def coverage_flags(report: dict[str, Any], *, inherited_only: bool = False) -> set[str]:
    """Validate selection and limits, including the ancestry of an evaluation.

    Source branch numbers belong to their own report. One source can yield
    many evaluation rows, so its branch limit need not bound the new run.
    """
    rows = report["branches"]
    flags = _limits(report, len(rows))
    if inherited_only:
        flags.clear()
    if "evaluation_sources" not in report:
        if any(_legacy_evaluation(row) for row in rows):
            flags.add("legacy evaluation")
        return flags
    sources = report["evaluation_sources"]
    if not isinstance(sources, list) or not sources:
        raise ValueError("Invalid evaluation sources")
    names = set()
    # Earlier source rows can disappear only when a later step omitted
    # successful inputs or skipped failed ones.
    may_drop = False
    for source in reversed(sources):
        if not isinstance(source, dict) or set(source) != {
            "report_sha256", "branch_count", "choice", "selection", "branch_limit", "included", "failed", "omitted",
        }:
            raise ValueError("Invalid evaluation source")
        name, count = source["choice"], source["branch_count"]
        if (not isinstance(name, str) or not name or name in names
                or type(count) is not int or count < 1):
            raise ValueError("Invalid evaluation source choice or count")
        names.add(name)
        if source["report_sha256"] is None:
            flags.add("unknown")
        elif not _validate_hex64(source["report_sha256"]):
            raise ValueError("Invalid evaluation source digest")
        flags.update(_limits(source, count))
        indices = []
        for key in ("included", "failed", "omitted"):
            group = source[key]
            if not isinstance(group, list) or any(type(i) is not int or i < 0 for i in group):
                raise ValueError("Invalid evaluation source indices")
            indices.extend(group)
            if group and key != "included":
                flags.add(key)
        if (len(indices) != count or len(set(indices)) != count
                or (source["selection"] is None and max(indices) >= count)):
            raise ValueError("Inconsistent evaluation source indices")
        included = {str(i) for i in source["included"]}
        actual = set()
        for row in rows:
            labels = row.get("choices") if isinstance(row, dict) else None
            if not isinstance(labels, dict) or not isinstance(labels.get(name), str):
                raise ValueError("Missing evaluation source choice")
            actual.add(labels[name])
        if not actual <= included or (not may_drop and actual != included):
            raise ValueError("Inconsistent evaluation source choices")
        may_drop = may_drop or bool(source["omitted"] or source["failed"])
    return flags


def check_branch(
    branch: dict[str, Any], count: int, selection: dict[str, list[str]] | None,
    *, stage_issues: list[str] | None = None,
) -> list[dict[str, Any]] | None:
    """Check a saved row before decoding defaults or accepting its measurements."""
    index = branch.get("index")
    if type(index) is not int or index < 0 or (not selection and index >= count):
        raise ValueError("missing, invalid or duplicate branch index")
    if "error" not in branch or (branch["error"] is not None and not isinstance(branch["error"], str)):
        raise ValueError(f"branch {index} lacks error status")
    if branch.get("dry_run", False) is not False:
        raise ValueError(f"branch {index} stopped during dry run")
    stages = branch.get("stages")
    if not isinstance(stages, list):
        raise ValueError(f"branch {index} has invalid or dry-run stages")
    for step, stage in enumerate(stages):
        status = stage.get("status") if isinstance(stage, dict) else None
        if (status not in ("HIT", "REUSED", "MISS") or stage.get("dry_run") is not False
                or ("stage" in stage and (not isinstance(stage["stage"], str) or not stage["stage"]))):
            raise ValueError(f"branch {index} has invalid or dry-run stages")
        if (stage.get("cached", status == "HIT") is not (status == "HIT")
                or stage.get("reused", status == "REUSED") is not (status == "REUSED")):
            issue = f"branch {index} step {step} has contradictory execution flags"
            if stage_issues is None:
                raise ValueError(issue)
            stage_issues.append(issue)
    choices = branch.get("choices")
    if not isinstance(choices, dict) or not all(isinstance(v, str) for v in choices.values()):
        raise ValueError(f"branch {index} has invalid choice labels")
    if selection and branch["error"] is None and any(choices.get(k) not in v for k, v in selection.items()):
        raise ValueError(f"branch {index} contradicts selection")
    named_outputs(branch)
    if "decisions" in branch:
        return decisions_from_json(branch["decisions"], choices, where=f"branch {index}")
    return None


def complete_report(raw: bytes, *, stage_issues: list[str] | None = None) -> dict[str, Any]:
    """Read a complete run for pairing, table derivation or reproduction.

    Inspection and timing audits may still show useful evidence for a partial
    run. Those operations use load_json and report their own issues.
    A table can collect contradictory execution flags to diagnose shared
    measurements before refusing the export.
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
    if coverage_flags(report):
        raise ValueError("partial run (evaluation source)")

    seen: set[int] = set()
    for branch in branches:
        if not isinstance(branch, dict):
            raise ValueError("invalid branch record")
        check_branch(branch, count, None, stage_issues=stage_issues)
        index = branch["index"]
        if index in seen:
            raise ValueError("missing, invalid or duplicate branch index")
        seen.add(index)
        if branch["error"] is not None:
            raise ValueError(f"branch {index} failed or lacks error status")
        if branch.get("dry_run_stopped") is not None:
            raise ValueError(f"branch {index} stopped during dry run")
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
