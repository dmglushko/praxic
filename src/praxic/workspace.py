"""Bounded, passive discovery of Praxic JSON documents on Linux."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path

from ._evidence import load_json
from ._files import directory, read_file
from ._format import _validate_hex64

__all__ = ["scan_workspace"]

_MARKERS = {
    "praxic_workflow": "workflow",
    "praxic_module": "module",
    "praxic_module_lock": "module-lock",
    "praxic_citation": "citation",
    "praxic_conformance": "conformance",
    "praxic_impact_snapshot": "impact-snapshot",
}
_FORMATS = {
    "praxic-config": "config",
    "praxic-preset": "preset",
    "praxic-review-protocol": "review-protocol",
    "praxic-verification-protocol": "verification-protocol",
    "praxic-verification-evidence": "verification-evidence",
    "praxic-table-provenance": "table-provenance",
    "praxic-figure-provenance": "figure-provenance",
}
KINDS = tuple(sorted([*_MARKERS.values(), *_FORMATS.values(), "run", "study", "queue-plan", "queue-status"]))
_SKIP = {
    "__pycache__", "node_modules", "vendor", "venv", "site-packages", "dist-packages",
    "build", "dist", "objects", "cache", "praxic_cache", "caches",
    "git", "hg", "svn", "bower_components", "wheelhouse", "htmlcov",
}
_FILE_BYTES = 2 * 1024 * 1024
_TOTAL_BYTES = 32 * 1024 * 1024
_DIRECTORY_ENTRIES = 4096
_TOTAL_ENTRIES = 20000
# Directories of raw data should not spend the JSON and folder budget. Still bound
# enumeration itself on very wide filesystems, including those with no JSON.
_DIRECTORY_NAMES = 65536
_TOTAL_NAMES = 250000
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _require(condition):
    if not condition:
        raise ValueError


def _string(value):
    return isinstance(value, str) and value.strip() != ""


def _version(value):
    return type(value) is int and value == 1


def _queue_kind(doc):
    jobs = doc.get("jobs")
    if not _version(doc.get("version")) or not isinstance(jobs, list) or not jobs:
        return None
    for job in jobs:
        if not isinstance(job, dict) or not _string(job.get("id")):
            return None
        if ("script" in job) == ("workflow" in job):
            return None
        if "script" in job:
            if not _string(job["script"]) or not job["script"].endswith(".py"):
                return None
        elif not _string(job["workflow"]):
            return None
    if doc.keys() <= {"version", "limits", "jobs"}:
        fields = {"id", "script", "workflow", "inputs", "depends_on", "cores", "memory_mb",
                  "gpus", "retries", "priority", "timeout_s", "retry_backoff_s"}
        limits = doc.get("limits", {})
        if (isinstance(limits, dict) and limits.keys() <= {"cores", "memory_mb", "gpu_ids"}
                and all(j.keys() <= fields for j in jobs)):
            return "queue-plan"
    elif (_string(doc.get("fingerprint")) and _string(doc.get("state"))
          and isinstance(doc.get("events"), list) and all(_string(j.get("state")) for j in jobs)):
        return "queue-status"
    return None


def _kind(doc):
    if not isinstance(doc, dict):
        return None
    markers = [key for key in _MARKERS if key in doc]
    fmt = doc.get("format")
    formatted = isinstance(fmt, str) and fmt in _FORMATS
    saved = doc.get("saved_run") is True
    _require(len(markers) + formatted + saved <= 1)
    if markers:
        key = markers[0]
        _require(_version(doc[key]))
        return _MARKERS[key]
    if formatted:
        _require(_version(doc.get("version")))
        if fmt == "praxic-config" and doc.get("scope") != "project":
            return None
        return _FORMATS[fmt]
    if saved:
        version = doc.get("format_version")
        _require(type(version) is int and version in (1, 2))
        return "run"
    study_fields = {"format_version", "title", "entries"}
    if ((doc.keys() == study_fields and _version(doc["format_version"]))
            or (doc.keys() == study_fields | {"scope"} and type(doc["format_version"]) is int
                and doc["format_version"] == 2 and doc["scope"] == "excerpt")):
        entries = doc["entries"]
        fields = {"id", "kind", "text", "files", "supports", "contradicts", "depends_on"}
        if (_string(doc["title"]) and isinstance(entries, list)
                and all(isinstance(e, dict) and e.keys() == fields
                        and e["kind"] in ("question", "claim", "hypothesis", "observation") for e in entries)):
            return "study"
    return _queue_kind(doc)


def _summary(kind, doc):
    def counts(*keys):
        result = {}
        for key in keys:
            value = doc.get(key, {})
            _require(isinstance(value, dict))
            result[key] = len(value)
        return result

    def rows(key):
        value = doc.get(key)
        _require(isinstance(value, list))
        return len(value)

    if kind in ("workflow", "impact-snapshot"):
        _require("nodes" in doc)
        return counts("nodes", "inputs", "sweeps", "metrics", "artifacts")
    if kind == "module":
        _require(_string(doc.get("name")))
        return counts("inputs", "outputs", "settings", "metrics")
    if kind == "module-lock":
        return {"modules": rows("modules")}
    if kind == "config":
        keys = doc.keys() - {"scope", "format", "version"}
        return {"settings": sum(len(doc[k]) if isinstance(doc[k], dict) else 1 for k in keys)}
    if kind == "run":
        branches = rows("branches")
        _require(all(isinstance(b, dict) for b in doc["branches"]))
        return {"branches": branches, "errors": sum(b.get("error") is not None for b in doc["branches"])}
    if kind == "study":
        return {"entries": rows("entries")}
    if kind == "citation":
        return {**counts("choices"), "output_depth": rows("output")}
    if kind in ("conformance", "review-protocol"):
        return {"cases": rows("cases")}
    if kind == "preset":
        _require(_string(doc.get("title")) and "metrics" in doc)
        return counts("metrics", "settings", "match")
    if kind in ("verification-protocol", "verification-evidence"):
        return {"checks": rows("checks")}
    if kind == "figure-provenance":
        figure = doc.get("figure")
        _require(isinstance(figure, dict) and isinstance(figure.get("series"), list))
        return {"points": rows("points"), "series": len(figure["series"])}
    if kind == "table-provenance":
        table = doc.get("table")
        _require(isinstance(table, dict) and isinstance(table.get("columns"), list))
        return {"rows": rows("rows"), "columns": len(table["columns"])}
    if kind == "queue-status":
        return {"jobs": rows("jobs"), "events": rows("events")}
    return {"jobs": rows("jobs")}


def _item(path, doc, raw):
    kind = _kind(doc)
    if kind is None:
        return None
    field = {"study": "title", "preset": "title", "module": "name",
             "verification-protocol": "name", "review-protocol": "name"}.get(kind)
    title = doc.get(field) if field else None
    if kind == "figure-provenance" and isinstance(doc.get("figure"), dict):
        title = doc["figure"].get("title")
    if not _string(title) or not title.isprintable() or "<" in title or ">" in title:
        file = Path(path)
        title = file.stem
        if file.parent.name and title.lower() in ("workflow", "report", "praxic", "status", "provenance",
                                                  "workflow-snapshot", "suite", "queue", "checks"):
            title = file.parent.name
        if (kind == "run" and len(file.parts) >= 5 and file.parts[-5] == "jobs"
                and file.parts[-3].isdigit() and file.parts[-2:] == ("run", "report.json")):
            title = f"{file.parts[-4]} · attempt {file.parts[-3]}"
    item = {"path": path, "kind": kind, "title": title.strip()[:96] or kind,
            "summary": _summary(kind, doc), "sha256": hashlib.sha256(raw).hexdigest()}
    # A recorded digest is only a hint for finding related documents locally.
    # Never use paths supplied by the file itself for discovery.
    if kind == "study" and "scope" in doc:
        item["scope"] = doc["scope"]
    if kind == "queue-status" and _validate_hex64(doc.get("fingerprint")):
        item["queue_fingerprint"] = doc["fingerprint"]
    if kind == "impact-snapshot" and _validate_hex64(doc.get("id")):
        item["snapshot_id"] = doc["id"]
    evidence = doc.get("workflow_evidence")
    if (kind == "run" and isinstance(evidence, dict) and evidence.get("status") == "stable"
            and _validate_hex64(evidence.get("snapshot_id"))):
        item["snapshot_id"] = evidence["snapshot_id"]
    if kind in ("table-provenance", "figure-provenance", "citation"):
        source, table = doc.get("source"), doc.get("table")
        report = doc.get("report_sha256") if kind == "citation" else (
            source.get("sha256") if isinstance(source, dict) else None)
        if _validate_hex64(report):
            item["report_sha256"] = report
        if kind == "figure-provenance" and isinstance(table, dict) and _validate_hex64(table.get("provenance_sha256")):
            item["table_provenance_sha256"] = table["provenance_sha256"]
    return item


def _unchanged(stream, before, raw):
    after = os.fstat(stream.fileno())
    return (len(raw) == before.st_size == after.st_size and after.st_nlink == 1
            and before.st_mtime_ns == after.st_mtime_ns and before.st_ctime_ns == after.st_ctime_ns)


def _read_current(root, path, *, limit=_FILE_BYTES):
    with directory(Path(root)) as fd, read_file(fd, path) as stream:
        info = os.fstat(stream.fileno())
        if info.st_nlink == 1 and info.st_size <= limit:
            raw = stream.read(info.st_size)
            if _unchanged(stream, info, raw):
                return raw
    raise ValueError(f"File changed, linked or too large: {path}")


def read_item(root, item):
    """Read exactly the selected document again before handing it to an editor."""
    raw = _read_current(root, item["path"])
    if hashlib.sha256(raw).hexdigest() != item["sha256"]:
        raise ValueError("This document changed after scanning. Refresh the workspace and select it again.")
    return raw


def _resolve_root(root) -> Path:
    """Resolve the directory the user chose once. Nested links remain out of scope."""
    try:
        path = Path(root).expanduser().resolve(strict=True)
        if not path.is_dir():
            raise NotADirectoryError
    except FileNotFoundError:
        raise ValueError("Workspace folder does not exist.") from None
    except NotADirectoryError:
        raise ValueError("Choose a directory for the workspace.") from None
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"Cannot open workspace folder: {exc}") from None
    return path


def scan_workspace(root, *, max_files=1000, max_depth=8) -> dict:
    """List document hints without resolving any references. Root files have depth zero."""
    return _scan_resolved(_resolve_root(root), max_files=max_files, max_depth=max_depth)


def _scan_resolved(root: Path, *, max_files=1000, max_depth=8) -> dict:
    if type(max_files) is not int or not 1 <= max_files <= _TOTAL_ENTRIES:
        raise ValueError(f"max_files must be an integer from 1 to {_TOTAL_ENTRIES}")
    if type(max_depth) is not int or not 0 <= max_depth <= 32:
        raise ValueError("max_depth must be an integer from 0 to 32")
    items, diagnostics, skipped = [], [], []
    limits = dict(max_files=max_files, max_depth=max_depth, file_bytes=_FILE_BYTES,
                  total_bytes=_TOTAL_BYTES, directory_entries=_DIRECTORY_ENTRIES, total_entries=_TOTAL_ENTRIES,
                  directory_names=_DIRECTORY_NAMES, total_names=_TOTAL_NAMES)
    scanned = entries = seen_names = used = omitted = skip_count = 0
    truncated = stopped = False

    def issue(path, code, message, *, limit=False):
        nonlocal truncated, omitted
        truncated |= limit
        if len(diagnostics) >= 256:
            omitted += 1
            truncated = True
            return
        diagnostics.append({"path": path, "code": code, "message": message})

    def skip(path, reason):
        nonlocal skip_count
        skip_count += 1
        if len(skipped) < 64:
            skipped.append({"path": path, "reason": reason})

    def inspect(fd, name, path):
        nonlocal scanned, used, stopped
        if scanned >= max_files:
            issue(path, "max_files", "JSON file limit reached", limit=True)
            stopped = True
            return
        scanned += 1
        with read_file(fd, name) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                skip(path, "Linked or special file")
                return
            if info.st_size > _FILE_BYTES:
                issue(path, "file_bytes", "JSON file too large", limit=True)
                return
            if info.st_size > _TOTAL_BYTES - used:
                issue(path, "total_bytes", "Scan byte budget exceeded", limit=True)
                stopped = True
                return
            raw = stream.read(info.st_size)
            used += len(raw)
            if not _unchanged(stream, info, raw):
                issue(path, "changed", "File changed during scan")
                return
        try:
            doc = load_json(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError, OverflowError):
            issue(path, "invalid_json", "Invalid or excessively complex JSON")
            return
        try:
            item = _item(path, doc, raw)
        except ValueError:
            issue(path, "invalid_document", "Unsupported or malformed Praxic document")
            return
        if item:
            items.append(item)

    def visit(fd, prefix, depth):
        nonlocal entries, seen_names, stopped
        for marker in (".lock_mode", "pyvenv.cfg"):
            try:
                os.stat(marker, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            skip(prefix or ".", "Cache or virtual environment")
            return
        # Reject the entire directory on overflow so filesystem order cannot select a subset.
        names = []
        with os.scandir(fd) as listing:
            for number, entry in enumerate(listing, 1):
                seen_names += 1
                if seen_names > _TOTAL_NAMES:
                    issue(prefix or ".", "total_names", "Workspace name limit reached", limit=True)
                    stopped = True
                    return
                if number > _DIRECTORY_NAMES:
                    issue(prefix or ".", "directory_names", "Too many names in directory", limit=True)
                    return
                if entry.name.startswith("."):
                    continue
                if not (entry.name.lower().endswith(".json") or entry.is_symlink()
                        or entry.is_dir(follow_symlinks=False)):
                    continue
                entries += 1
                if entries > _TOTAL_ENTRIES:
                    issue(prefix or ".", "total_entries", "Directory entry limit reached", limit=True)
                    stopped = True
                    return
                if len(names) >= _DIRECTORY_ENTRIES:
                    issue(prefix or ".", "directory_entries", "Directory too wide", limit=True)
                    return
                names.append(entry.name)
        for name in sorted(names):
            if stopped:
                return
            lower = name.lower()
            if not name.isprintable() or any(c in name for c in "<>\\"):
                issue(prefix or ".", "unsafe_name", "Skipped unsafe file name")
                continue
            path = f"{prefix}/{name}" if prefix else name
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    skip(path, "Symbolic link")
                elif stat.S_ISDIR(info.st_mode):
                    if lower in _SKIP or lower.endswith(".egg-info"):
                        skip(path, "Excluded folder name")
                        continue
                    if depth == max_depth:
                        issue(path, "max_depth", "Directory depth limit reached", limit=True)
                        continue
                    child = os.open(name, _DIRECTORY, dir_fd=fd)
                    try:
                        visit(child, path, depth + 1)
                    finally:
                        os.close(child)
                elif lower.endswith(".json"):
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        inspect(fd, name, path)
                    else:
                        skip(path, "Linked or special file")
            except (OSError, ValueError):
                issue(path, "unreadable", "Cannot read workspace entry")

    try:
        with directory(root) as fd:
            visit(fd, "", 0)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read workspace directory: {exc}") from None
    return {"items": sorted(items, key=lambda item: item["path"]), "diagnostics": diagnostics,
            "diagnostics_omitted": omitted, "skipped": skipped, "skipped_count": skip_count,
            "scanned": scanned, "truncated": truncated, "limits": limits}
