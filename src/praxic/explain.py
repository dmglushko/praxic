"""Explain recorded cache decisions, even after the cache itself has been evicted."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .report import BranchResult, StageTrace


def _reason(trace: StageTrace) -> str:
    if trace.cached:
        return "The cache supplied the outputs for this request."
    if trace.reused:
        return "Another call in this experiment already produced these outputs."
    if trace.cache_mode == "refresh":
        return "Refresh requested a new execution and publication."
    if trace.cache_mode == "off":
        return "Cache reads and writes were disabled."
    if trace.cache_mode == "read_only":
        return "No usable entry was found. The result was kept outside the cache."
    if trace.cache_mode == "use":
        return "No usable entry was found for this request."
    return "The saved report records execution without a cache policy."


def _changes(old: StageTrace, new: StageTrace) -> list[str] | None:
    a, b = old.request_identity, new.request_identity
    if not a or not b:
        return None
    changed = [
        label for field, label in (
            ("files", "executable or code files"),
            ("shared_libs", "shared libraries"),
            ("version", "stage version or interface"),
        ) if a["code"].get(field) != b["code"].get(field)
    ]
    for key in sorted(a["inputs"].keys() | b["inputs"].keys()):
        if a["inputs"].get(key) != b["inputs"].get(key):
            changed.append(f"input {key}")
    for field, label in (("settings_hash", "settings"), ("env_hash", "explicit environment"),
                         ("output_specs", "output format")):
        if a.get(field) != b.get(field):
            changed.append(label)
    return changed


def _calls(branch: BranchResult):
    counts: dict[tuple[str, str | None], int] = defaultdict(int)
    for trace in branch.stages:
        group = (trace.stage, trace.group)
        yield (*group, counts[group]), trace
        counts[group] += 1


def explain(run: str | Path, *, against: str | Path | None = None) -> dict[str, Any]:
    """Describe each stage and, optionally, differences from the corresponding earlier call.

    Choice labels, stage name, group and occurrence locate a call for diagnostics.
    They never decide whether the two computations can share a cache entry.
    """
    from .results import load_run

    saved = load_run(run)
    reference = load_run(against) if against is not None else None
    previous = defaultdict(list)
    if reference is not None:
        for branch in reference:
            previous[tuple(sorted(branch.choice_labels.items()))].append(branch)
    branches = []
    for branch in saved:
        matches = previous[tuple(sorted(branch.choice_labels.items()))]
        earlier = dict(_calls(matches[0])) if len(matches) == 1 else {}
        stages = []
        for key, trace in _calls(branch):
            call = {
                "stage": trace.stage,
                "group": trace.group,
                "occurrence": key[2],
                "status": trace.status,
                "mode": trace.cache_mode,
                "reason": _reason(trace),
                "request_key": trace.request_key,
                "identity": trace.request_identity or None,
                "content_ids": trace.content_ids,
            }
            if reference is not None:
                old = earlier.get(key)
                call["previous"] = None if old is None else {
                    "branch": matches[0].index,
                    "request_key": old.request_key,
                    "changed": _changes(old, trace),
                    "same_outputs": old.content_ids == trace.content_ids,
                }
            stages.append(call)
        branches.append({"index": branch.index, "choices": branch.choice_labels, "error": branch.error, "stages": stages})
    return {"report_sha256": saved.source_revision,
            "against_sha256": reference.source_revision if reference is not None else None,
            "branches": branches}
