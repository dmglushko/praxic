"""Export declared values of a saved run as a CSV table with checkable provenance.

    result = export_table("runs/sweep", "tables/sweep", columns={"case": "case", "error": "error"})
    check = check_table("runs/sweep", "tables/sweep")   # "verified", "mismatch" or "incomplete"

`export_table` reads one saved report, takes only the values that the caller declared
(named outputs, artifact content IDs and fresh stage timings), and publishes a new
directory holding `table.csv` and `provenance.json`. Nothing is evaluated, no artifact
file is opened and the run is never modified. `check_table` rederives the table from the
run and the recorded declaration and compares every claim without writing anything.
See docs/tables.md.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from ._evidence import complete_report, is_number as _number, load_json, named_outputs
from .comparison import _identity
from .measurements import _observation

__all__ = [
    "CHECK_FORMAT",
    "EXPORT_FORMAT",
    "PROVENANCE_FORMAT",
    "PROVENANCE_VERSION",
    "TRANSFORMATION",
    "check_table",
    "export_table",
]

PROVENANCE_FORMAT = "praxic-table-provenance"
PROVENANCE_VERSION = 1
EXPORT_FORMAT = "praxic-table-export"
CHECK_FORMAT = "praxic-table-check"
RESULT_VERSION = 1
# Bump the version whenever the same declaration and report could produce different bytes.
TRANSFORMATION = {"name": "praxic.tables.export_table", "version": 1}

TABLE_FILE = "table.csv"
PROVENANCE_FILE = "provenance.json"

_TIMING_METRICS = {"time_s": "info_time_s", "wall_time_s": "wall_time_s"}
_SPEC_KEYS = {"output": set(), "artifact": set(), "stage": {"group", "metric"}}
_CONTROL = re.compile(r"[\x00-\x1f\x7f﻿]")
_PROVENANCE_KEYS = {"format", "version", "transformation", "source", "table", "rows"}


class _Incomplete(Exception):
    """The data cannot support the declared table."""


# ---------------------------------------------------------------------------- declarations


def _path(value: Any, where: str) -> list[str]:
    path = [value] if isinstance(value, str) else value
    if not isinstance(path, list) or not path or not all(isinstance(k, str) and k for k in path):
        raise ValueError(f"{where} must be a nonempty key or a nonempty list of nonempty keys")
    return list(path)


def _normalize(columns: Any) -> list[dict[str, Any]]:
    """Validate a declaration and return it as `[{"name": ..., "source": {...}}, ...]`."""
    if not isinstance(columns, Mapping) or not columns:
        raise ValueError("columns must be a nonempty mapping from CSV column name to a source")
    out = []
    for name, spec in columns.items():
        if not isinstance(name, str) or not name.strip() or _CONTROL.search(name):
            raise ValueError(f"column name {name!r} must be a nonempty string without control characters")
        where = f"column {name!r}"
        if isinstance(spec, str):
            source: dict[str, Any] = {"output": _path(spec, where)}
        elif isinstance(spec, Mapping):
            kinds = [k for k in _SPEC_KEYS if k in spec]
            if len(kinds) != 1:
                raise ValueError(f"{where} needs exactly one of \"output\", \"artifact\" or \"stage\"")
            kind = kinds[0]
            unknown = sorted(str(k) for k in spec if k != kind and k not in _SPEC_KEYS[kind])
            if unknown:
                raise ValueError(f"{where} has unknown field(s) {', '.join(unknown)}")
            if kind == "stage":
                if not isinstance(spec["stage"], str) or not spec["stage"]:
                    raise ValueError(f"{where}: \"stage\" must be a nonempty string")
                source = {"stage": spec["stage"]}
                if "group" in spec:
                    if spec["group"] is not None and (not isinstance(spec["group"], str) or not spec["group"]):
                        raise ValueError(f"{where}: \"group\" must be a nonempty string or null")
                    source["group"] = spec["group"]
                metric = spec.get("metric", "time_s")
                if metric not in _TIMING_METRICS:
                    raise ValueError(f"{where}: \"metric\" must be one of {', '.join(_TIMING_METRICS)}")
                source["metric"] = metric
            else:
                source = {kind: _path(spec[kind], f"{where} {kind!r}")}
        else:
            raise ValueError(f"{where} must be an output key or a declaration object")
        out.append({"name": name, "source": source})
    return out


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


# ---------------------------------------------------------------------------- derivation


def _lookup(outputs: dict[str, Any], path: list[str], index: int) -> Any:
    node: Any = outputs
    for depth, key in enumerate(path):
        if depth:
            # A nested mapping is plain, or escaped as {"$map": ...}; other "$" keys are tags.
            if isinstance(node, dict) and node.keys() == {"$map"} and isinstance(node["$map"], dict):
                node = node["$map"]
            elif not isinstance(node, dict) or any(k.startswith("$") for k in node):
                raise _Incomplete(f"branch {index}: output {'.'.join(path[:depth])!r} is not a mapping")
        if key not in node:
            raise _Incomplete(f"branch {index}: missing output {'.'.join(path[:depth + 1])!r}")
        node = node[key]
    return node


def _scalar_cell(value: Any, where: str) -> tuple[str, str]:
    """(CSV text, JSON type) for a plain scalar output."""
    if isinstance(value, bool):
        return ("true" if value else "false"), "bool"
    if type(value) is int:
        return str(value), "int"
    if type(value) is float:
        if not _number(value):
            raise _Incomplete(f"{where} is not finite")
        return repr(value), "float"
    if isinstance(value, str):
        return value, "str"
    if value is None:
        raise _Incomplete(f"{where} is null")
    if isinstance(value, dict) and value.keys() == {"$artifact"}:
        raise _Incomplete(f"{where} is an artifact; declare it with \"artifact\" to export its content ID")
    if isinstance(value, dict) and value.keys() == {"$float"}:
        raise _Incomplete(f"{where} is not finite")
    raise _Incomplete(f"{where} is not a scalar")


def _artifact_cell(value: Any, where: str) -> tuple[str, dict[str, Any]]:
    try:
        kind, cid = _identity(value, where)
    except ValueError:
        kind = None
    if kind != "artifact":
        raise _Incomplete(f"{where} is not an artifact with a valid content ID")
    descriptor = value["$artifact"]
    evidence = {"content_id": cid}
    for key in ("stage", "name", "request_key"):
        item = descriptor.get(key)
        evidence[key] = item if isinstance(item, str) else None
    return cid, evidence


_Calls = dict[tuple[int, int], tuple]
_Claims = dict[str, list[tuple[int, int]]]


def _timing_index(branches: list[tuple[int, dict[str, Any]]], digest: str) -> tuple[_Calls, _Claims]:
    """Every stage call keyed by (branch, step): (observation, fingerprint, issues)."""
    calls = {}
    claims: _Claims = {}
    for index, branch in branches:
        for step, stage in enumerate(branch["stages"]):
            where = f"branch {index} step {step}"
            issues: list[str] = []
            if not isinstance(stage.get("stage"), str):
                calls[(index, step)] = (None, None, [f"{where}: invalid stage record"])
                continue
            obs, fp = _observation(0, digest, index, step, stage, where, issues)
            calls[(index, step)] = (obs, fp, issues)
            # Cached and reused copies are expected. Contradictory flags still count as claims.
            if fp is not None and obs["kind"] not in ("cached", "reused"):
                claims.setdefault(fp, []).append((index, step))
    return calls, claims


def _timing_cell(source: dict[str, Any], index: int, branch: dict[str, Any],
                 calls: _Calls, claims: _Claims) -> tuple[str, dict[str, Any]]:
    name, metric = source["stage"], source["metric"]
    label = f"stage {name!r}" + (f" group {source['group']!r}" if "group" in source else "")
    steps = [
        step for step, s in enumerate(branch["stages"])
        if s.get("stage") == name and ("group" not in source or s.get("group") == source["group"])
    ]
    if not steps:
        raise _Incomplete(f"branch {index}: {label} not found")
    if len(steps) > 1:
        raise _Incomplete(f"branch {index}: {label} matches {len(steps)} stage calls; declare \"group\"")
    step = steps[0]
    obs, fp, issues = calls[(index, step)]
    where = f"branch {index} step {step} ({label})"
    if issues:
        raise _Incomplete(*issues)
    if obs["kind"] != "fresh":
        raise _Incomplete(f"{where} was not measured in this run (status {obs['status']!r})")
    stats = obs["timing"]["statistics"] or {}
    if obs["repeats"] is None or obs["warmup"] is None or not stats.get("wall_time_s"):
        raise _Incomplete(f"{where} lacks a recorded repeat policy or timing statistics")
    if fp is None:
        raise _Incomplete(f"{where} has no measurement identity to rule out duplicate evidence")
    # Report the first other claimant in branch and step order, even for three or more copies.
    owners = claims[fp]
    if len(owners) > 1:
        b, s = owners[1] if owners[0] == (index, step) else owners[0]
        raise _Incomplete(f"{where} shares its measurement with branch {b} step {s}")
    stage = branch["stages"][step]
    value = stage.get(metric)
    if not _number(value) or value < 0:
        raise _Incomplete(f"{where} has no finite nonnegative {metric!r}")
    execution = stage.get("execution") if isinstance(stage.get("execution"), dict) else {}
    summary = stats.get(_TIMING_METRICS[metric])
    if execution.get(_TIMING_METRICS[metric]) != value or not summary or summary.get("median") != value:
        raise _Incomplete(f"{where}: {metric!r} is not corroborated by its execution record and statistics")
    evidence = {
        "step": step, "stage": name, "group": obs["group"], "metric": metric, "value": value,
        "status": obs["status"], "cache_mode": obs["cache_mode"], "request_key": obs["request_key"],
        "measurement_id": obs["measurement_id"], "repeats": obs["repeats"], "warmup": obs["warmup"],
        "samples": summary["count"],
    }
    return repr(float(value)) if type(value) is float else str(value), evidence


def _derive(raw: bytes, columns: list[dict[str, Any]]) -> tuple[bytes, dict[str, Any]]:
    """Rederive (CSV bytes, provenance) from report bytes. Raises _Incomplete."""
    digest = sha256(raw).hexdigest()
    stage_issues: list[str] = []
    try:
        report = complete_report(raw, stage_issues=stage_issues)
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError is a ValueError
        raise _Incomplete(f"report: {exc}") from None
    branches = sorted(((b["index"], b) for b in report["branches"]), key=lambda item: item[0])
    calls, claims = _timing_index(branches, digest) if any("stage" in c["source"] for c in columns) else ({}, {})

    issues: list[str] = []
    rows: list[dict[str, Any]] = []
    cells_text: list[list[str]] = []
    for row_number, (index, branch) in enumerate(branches):
        outputs = named_outputs(branch)
        texts, cells = [], []
        for column in columns:
            source = column["source"]
            where = f"branch {index}: column {column['name']!r}"
            try:
                if "stage" in source:
                    text, evidence = _timing_cell(source, index, branch, calls, claims)
                    evidence = {"kind": "timing", **evidence}
                elif "artifact" in source:
                    value = _lookup(outputs, source["artifact"], index)
                    text, evidence = _artifact_cell(value, f"{where} artifact")
                    evidence = {"kind": "artifact", **evidence}
                else:
                    value = _lookup(outputs, source["output"], index)
                    text, kind = _scalar_cell(value, f"{where} output")
                    evidence = {"kind": "output", "type": kind, "value": value}
            except _Incomplete as exc:
                issues.extend(exc.args)
                continue
            except ValueError as exc:  # e.g. an integer too long to convert to text
                issues.append(f"{where}: {exc}")
                continue
            texts.append(text)
            cells.append({"column": column["name"], **evidence})
        cells_text.append(texts)
        rows.append({"row": row_number, "branch": index, "choices": branch["choices"], "cells": cells})
    if issues or stage_issues:
        raise _Incomplete(*(issues or stage_issues))

    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow([c["name"] for c in columns])
    writer.writerows(cells_text)
    table = buffer.getvalue().encode("utf-8")
    provenance = {
        "format": PROVENANCE_FORMAT,
        "version": PROVENANCE_VERSION,
        "transformation": {
            **TRANSFORMATION,
            "columns": columns,
            "declaration_sha256": sha256(_canonical(columns)).hexdigest(),
        },
        "source": {
            "file": "report.json", "sha256": digest,
            "format_version": report["format_version"], "branch_count": len(branches),
        },
        "table": {
            "file": TABLE_FILE, "sha256": sha256(table).hexdigest(), "encoding": "utf-8",
            "line_terminator": "\r\n", "header_rows": 1, "rows": len(rows),
            "columns": [c["name"] for c in columns],
        },
        "rows": rows,
    }
    return table, provenance


def _serialize(provenance: dict[str, Any]) -> bytes:
    return (json.dumps(provenance, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _report_file(run: str | os.PathLike[str]) -> Path:
    if not isinstance(run, (str, os.PathLike)):
        raise TypeError("run must be a saved run directory or its report.json")
    path = Path(run)
    return path / "report.json" if path.is_dir() else path


def _read_regular(path: Path) -> bytes:
    """Read a regular file through a descriptor, refusing devices, FIFOs and directories."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as fp:
            return fp.read()
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------- export


def export_table(
    run: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    columns: Mapping[str, Any],
) -> dict[str, Any]:
    """Write declared values of a complete saved run to a new directory.

    `run` is a saved run directory or its report.json. `destination` must not exist; its
    parent must be an existing directory outside the run directory. On success the
    directory holds `table.csv` (one row per branch, in branch order) and `provenance.json`.
    Returns a JSON-ready dict with status "exported" or "incomplete" (nothing written).
    Invalid declarations or destinations raise ValueError, an existing destination
    FileExistsError, an unreadable report OSError. See docs/tables.md.
    """
    declared = _normalize(columns)
    report_file = _report_file(run)
    raw = _read_regular(report_file)
    if not isinstance(destination, (str, os.PathLike)):
        raise TypeError("destination must be a path")
    target = Path(destination)
    if target.name in ("", ".", ".."):
        raise ValueError("destination must name a new directory")
    if os.path.lexists(target):
        raise FileExistsError(f"{target} already exists; choose a new destination")
    parent = target.parent
    if not parent.is_dir():
        raise ValueError(f"the parent of {target} must be an existing directory")
    run_dir = report_file.parent.resolve()
    final = parent.resolve() / target.name
    if final == run_dir or run_dir in final.parents:
        raise ValueError("destination must be outside the saved run directory")

    result: dict[str, Any] = {
        "format": EXPORT_FORMAT, "version": RESULT_VERSION, "status": "incomplete", "issues": [],
        "destination": None, "source_sha256": sha256(raw).hexdigest(), "table_sha256": None,
        "provenance_sha256": None, "declaration_sha256": sha256(_canonical(declared)).hexdigest(),
        "rows": None, "columns": [c["name"] for c in declared],
    }
    try:
        table, provenance = _derive(raw, declared)
    except _Incomplete as exc:
        result["issues"] = list(exc.args)
        return result
    provenance_bytes = _serialize(provenance)
    _publish(target, {TABLE_FILE: table, PROVENANCE_FILE: provenance_bytes})
    result.update(
        status="exported", destination=str(target), table_sha256=provenance["table"]["sha256"],
        provenance_sha256=sha256(provenance_bytes).hexdigest(), rows=len(provenance["rows"]),
    )
    return result


def _publish(target: Path, files: dict[str, bytes]) -> None:
    """Publish `files` as the new directory `target` in one rename.

    Windows rename refuses any existing destination. On POSIX, claim the name first
    with mkdir so rename can replace only an empty directory. Readers never see a
    directory with only some of the files.
    """
    claim = target if os.name != "nt" else None
    if claim is not None:
        os.mkdir(claim)
    staging: Path | None = None
    written: list[Path] = []
    folders: list[Path] = []
    try:
        staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
        for name, data in files.items():
            relative = Path(name)
            if relative.anchor or ".." in relative.parts or len(relative.parts) not in (1, 2):
                raise ValueError("Invalid publication path")
            path = staging / name
            if path.parent != staging and path.parent not in folders:
                path.parent.mkdir()
                folders.append(path.parent)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
            written.append(path)
            with os.fdopen(fd, "wb") as fp:
                fp.write(data)
                fp.flush()
                os.fsync(fp.fileno())
        for folder in folders:
            _fsync_dir(folder)
        if claim is not None:
            os.chmod(staging, stat.S_IMODE(os.stat(claim).st_mode))  # mkdir applied the umask
        os.rename(staging, target)
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        for folder in (*folders, staging, claim):
            try:
                if folder is not None:
                    os.rmdir(folder)  # never recursive: fails unless the directory is empty
            except OSError:
                pass
        raise
    _fsync_dir(target.parent)


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------- check


def _differences(stored: Any, derived: Any, where: str, out: list[str], limit: int = 20) -> None:
    if len(out) >= limit:
        return
    if isinstance(stored, dict) and isinstance(derived, dict):
        for key in [*derived, *(k for k in stored if k not in derived)]:
            if key not in stored:
                out.append(f"{where}.{key} is missing")
            elif key not in derived:
                out.append(f"{where}.{key} is not part of the rederived provenance")
            else:
                _differences(stored[key], derived[key], f"{where}.{key}", out, limit)
    elif isinstance(stored, list) and isinstance(derived, list) and len(stored) == len(derived):
        for i, (a, b) in enumerate(zip(stored, derived)):
            _differences(a, b, f"{where}[{i}]", out, limit)
    elif (type(stored) is not type(derived) or stored != derived
          or type(stored) is float and stored.hex() != derived.hex()):
        out.append(f"{where} differs from the rederived value")


def _stored_columns(provenance: Any) -> list[dict[str, Any]]:
    """The declaration recorded in provenance.json, revalidated. Raises ValueError."""
    if not isinstance(provenance, dict) or provenance.get("format") != PROVENANCE_FORMAT:
        raise ValueError(f"format must be {PROVENANCE_FORMAT!r}")
    if type(provenance.get("version")) is not int or provenance["version"] != PROVENANCE_VERSION:
        raise ValueError(f"unsupported version, expected {PROVENANCE_VERSION}")
    unknown = sorted(set(provenance) - _PROVENANCE_KEYS)
    if unknown:
        raise ValueError(f"unknown field(s) {', '.join(unknown)}")
    transformation = provenance.get("transformation")
    if not isinstance(transformation, dict):
        raise ValueError("transformation must be an object")
    for key, value in TRANSFORMATION.items():
        if transformation.get(key) != value or type(transformation.get(key)) is not type(value):
            raise ValueError(f"unsupported transformation {key} {transformation.get(key)!r}")
    columns = transformation.get("columns")
    if not isinstance(columns, list) or not all(
        isinstance(c, dict) and c.keys() == {"name", "source"} and isinstance(c["name"], str) for c in columns
    ):
        raise ValueError("transformation.columns must list {name, source} objects")
    names = [c["name"] for c in columns]
    if len(set(names)) != len(names):
        raise ValueError("transformation.columns repeats a column name")
    declared = _normalize({c["name"]: c["source"] for c in columns})
    if declared != columns:
        raise ValueError("transformation.columns is not in normalized form")
    return declared


def check_table(
    run: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    columns: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Rederive an exported table from `run` and compare it with every recorded claim.

    Reads `destination/table.csv`, `destination/provenance.json` and the run's report.json;
    writes nothing. Pass `columns` to also require that the recorded declaration equals
    the one you expect. Returns a JSON-ready dict with status "verified", "mismatch"
    (something differs from what the run and declaration produce) or "incomplete"
    (something could not be read or rederived). Invalid `columns` raise ValueError.
    """
    expected = _normalize(columns) if columns is not None else None
    issues: list[str] = []

    def read(path: Path, what: str) -> bytes | None:
        try:
            return _read_regular(path)
        except OSError as exc:
            issues.append(f"cannot read {what}: {exc.strerror or exc}")
            return None

    report_file = _report_file(run)
    if not isinstance(destination, (str, os.PathLike)):
        raise TypeError("destination must be a path")
    folder = Path(destination)
    raw = read(report_file, "report")
    table = read(folder / TABLE_FILE, TABLE_FILE)
    provenance_raw = read(folder / PROVENANCE_FILE, PROVENANCE_FILE)
    return _check_table_bytes(raw, table, provenance_raw, expected=expected, read_issues=issues)


def _check_table_bytes(raw, table, provenance_raw, *, expected=None, read_issues=()):
    """Check the supplied bytes without reopening files, including in the workspace browser."""
    result: dict[str, Any] = {
        "format": CHECK_FORMAT, "version": RESULT_VERSION, "status": "incomplete",
        "mismatches": [], "issues": list(read_issues),
        "source_sha256": None, "table_sha256": None, "provenance_sha256": None,
        "claimed": {"source_sha256": None, "table_sha256": None, "declaration_sha256": None},
        "declaration_sha256": None, "rows": None,
    }
    mismatches, issues = result["mismatches"], result["issues"]

    if raw is not None:
        result["source_sha256"] = sha256(raw).hexdigest()
    if table is not None:
        result["table_sha256"] = sha256(table).hexdigest()
    if provenance_raw is not None:
        result["provenance_sha256"] = sha256(provenance_raw).hexdigest()

    provenance = declared = None
    if provenance_raw is not None:
        try:
            provenance = load_json(provenance_raw)
            declared = _stored_columns(provenance)
        except (ValueError, RecursionError, UnicodeDecodeError) as exc:
            issues.append(f"{PROVENANCE_FILE}: {exc}")
            declared = None
    if declared is not None:
        claims = result["claimed"]
        for key, section in (("source_sha256", "source"), ("table_sha256", "table")):
            value = provenance.get(section)
            claims[key] = value.get("sha256") if isinstance(value, dict) else None
        transformation = provenance.get("transformation")
        if isinstance(transformation, dict):
            claims["declaration_sha256"] = transformation.get("declaration_sha256")
        for key, actual, what in (("source_sha256", result["source_sha256"], "report.json"),
                                  ("table_sha256", result["table_sha256"], TABLE_FILE)):
            if actual is not None and claims[key] != actual:
                mismatches.append(f"{what} SHA-256 differs from the provenance claim")
        result["declaration_sha256"] = sha256(_canonical(declared)).hexdigest()
        if result["claimed"]["declaration_sha256"] != result["declaration_sha256"]:
            mismatches.append("recorded declaration differs from its recorded SHA-256")
        if expected is not None and expected != declared:
            mismatches.append("recorded declaration differs from the expected columns")

    if raw is not None and declared is not None:
        try:
            derived_table, derived = _derive(raw, declared)
        except _Incomplete as exc:
            issues.extend(f"rederivation: {issue}" for issue in exc.args)
        else:
            result["rows"] = len(derived["rows"])
            if table is not None and derived_table != table:
                mismatches.append(f"{TABLE_FILE} differs from the table rederived from the run")
            differences: list[str] = []
            _differences(provenance, derived, "provenance", differences)
            mismatches.extend(differences)

    if mismatches:
        result["status"] = "mismatch"
    elif not issues:
        result["status"] = "verified"
    return result
