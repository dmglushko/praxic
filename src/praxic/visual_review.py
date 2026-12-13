"""Write a self-contained, file-based protocol review."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from ._review_html import HEAD, TAIL
from ._review_protocol import _case_key
from .comparison import _report_rows
from .review import _csv_rows, _observe, review_protocol


def _cases(path: Path, result: dict[str, Any]) -> list[dict[str, Any]]:
    if not result["pairs"]:
        return []

    # Reuse the review parser for the full series. Never attach observations
    # from a later version of the file to already selected points.
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != result["source_sha256"]:
        raise ValueError("review source changed during HTML export")
    rows = _csv_rows(raw) if result["source"] == "csv" else _report_rows(raw)
    observations, _, groups = _observe(rows, result)
    checks = result["checks"]
    excluded = set(checks["excluded_rows"])
    failures: dict[int, list[str]] = {}
    for constraint in checks["constraints"]:
        for index in constraint["failed_rows"]:
            failures.setdefault(index, []).append(constraint["name"])

    fields = [*result["match"], result["method"], result["progress"], result["quality"], result["cost"]]
    source_rows = {i: json.dumps({k: row[k] for k in fields}, ensure_ascii=False, indent=2)
                   for i, row, _, _ in observations}
    cases = []
    for pair in result["pairs"]:
        series = groups[_case_key(pair["match"], result["match"], "pair")]
        case = {
            "label": ", ".join(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in pair["match"].items()),
            "direction": pair["direction"] or "unmet",
            "delta": str(pair["delta"]) if pair["delta"] is not None else None,
        }
        for role in ("baseline", "candidate"):
            chosen = pair[role]
            case[role] = [
                dict(index=str(p.index), progress=str(p.progress), cost=str(p.cost), quality=str(p.quality),
                     selected=chosen is not None and chosen["index"] == p.index,
                     excluded=p.index in excluded, failures=failures.get(p.index, []), row=source_rows[p.index])
                for p in sorted(series[result[role]].values(), key=lambda p: p.progress)
            ]
        cases.append(case)
    return cases


def write_review_html(
    source: str | os.PathLike[str],
    protocol: str | os.PathLike[str] | Mapping[str, Any],
    destination: str | os.PathLike[str],
) -> dict[str, Any]:
    """Write a new offline HTML file and return the unmodified protocol review.

    Source must be a saved run, report.json or CSV. Incomplete reviews
    contain diagnostics only. Existing destinations raise FileExistsError.
    """
    path = Path(source)
    if path.is_dir():
        path = path / "report.json"
    result = review_protocol(path, protocol)
    payload = {
        "review": result,
        "cases": _cases(path, result),
        "bound": str(result["target"] if result["target"] is not None else result["budget"]),
    }
    # Script data is raw text in HTML. Escape every possible tag opener,
    # including closing tags, comments and script double-escape sequences.
    data = json.dumps(payload, allow_nan=False, separators=(",", ":")).replace("<", r"\u003c")
    with Path(destination).open("x", encoding="utf-8", newline="\n") as out:
        out.write(HEAD + data + TAIL)
    return result
