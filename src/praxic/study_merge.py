"""Combine independently extended study notebooks without refreshing snapshots."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

from ._files import directory as _directory
from .study import _json, _validate, _write
from .study_exchange import _METADATA, _bounded, _digest, _encode, _paths, _prepare

__all__ = ["preview_study_merge", "merge_studies"]


def _source(path: Path, side: str) -> tuple[dict, str]:
    with _directory(path.parent) as root:
        raw = _bounded(root, path.name, _METADATA)
    try:
        book = _json(raw)
        _validate(book, path.name)
        _paths(book, for_sharing=False)
    except ValueError as exc:
        raise ValueError(f"Invalid {side} study: {exc}") from exc
    return book, _digest(raw)


def _plan(left: Path, right: Path) -> tuple[dict, dict]:
    first, a = _source(left, "left")
    second, b = _source(right, "right")
    lhs = {e["id"]: e for e in first["entries"]}
    rhs = {e["id"]: e for e in second["entries"]}
    conflicts = []
    identical = []
    if first["title"] != second["title"]:
        conflicts.append("Incompatible study titles")
    for key in sorted(lhs.keys() & rhs.keys()):
        fields = sorted(k for k in lhs[key] if lhs[key][k] != rhs[key][k])
        if fields:
            conflicts.append(f"Conflicting entry ID {key}: {', '.join(fields)}")
        else:
            identical.append(key)

    entries = lhs | rhs
    for key, entry in sorted(entries.items()):
        for target in sorted(set(entry["supports"]) & set(entry["contradicts"])):
            conflicts.append(f"Entry {key} both supports and contradicts {target}")

    # A union cannot establish that previously omitted context was recovered.
    template = second if "scope" in second else first
    book = {**template, "entries": [entries[k] for k in sorted(entries)]}
    if not conflicts:
        # Normalize object key order even when the two writers used different encoders.
        book = _json(_encode(book))
        _validate(book, "study.json")
        try:
            _paths(book, for_sharing=False)
        except ValueError as exc:
            conflicts.append(str(exc))
        if len(json.dumps(book, indent=2, ensure_ascii=False).encode()) + 1 > _METADATA:
            conflicts.append("Merged study exceeds size limit")

    return {
        "scope": book.get("scope", "unrecorded"),
        "status": "conflict" if conflicts else "ready",
        "title": first["title"], "left_sha256": a, "right_sha256": b,
        "token": _digest(_encode(["study-merge-v1", a, b])),
        "entry_count": len(entries), "left_only": sorted(lhs.keys() - rhs.keys()),
        "right_only": sorted(rhs.keys() - lhs.keys()), "identical": identical,
        "conflicts": conflicts,
    }, book


def preview_study_merge(left: str | Path, right: str | Path) -> dict:
    """Compare two notebooks without reading evidence or writing files."""
    return _plan(Path(left), Path(right))[0]


def _evidence(path: Path) -> dict:
    try:
        inventory, _ = _prepare(path, None, (), for_sharing=False)
    except (ValueError, OSError):
        # Publication has succeeded even if the receiving evidence cannot be checked.
        return {"evidence_status": "unavailable", "changes": []}
    changes = [
        {"entry_id": key, **change}
        for key, record in inventory["source_status"].items()
        for change in record["changes"]
    ]
    return {"evidence_status": "stale" if changes else "current", "changes": changes}


def merge_studies(left: str | Path, right: str | Path, destination: str | Path, *,
                  expected: str | None = None) -> dict:
    """Publish a new notebook, optionally requiring the preview's ordered source token."""
    path = Path(destination)
    with _directory(path.parent, writing=True) as root:
        summary, book = _plan(Path(left), Path(right))
        if expected is not None and expected != summary["token"]:
            raise ValueError("Stale study merge preview: check both notebooks again")
        if summary["conflicts"]:
            raise ValueError("; ".join(summary["conflicts"]))
        name = unicodedata.normalize("NFC", path.name.casefold())
        for relative in _paths(book, for_sharing=False):
            if unicodedata.normalize("NFC", relative.split("/")[0].casefold()) == name:
                raise ValueError(f"Destination conflicts with evidence path {relative!r}")
        _write(root, path.name, book, overwrite=False)
        return {**summary, "status": "merged", **_evidence(path)}
