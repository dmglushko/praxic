"""Bounded workspace inspection and offline handoffs for local Studio."""

from pathlib import Path

from ._evidence import load_json
from ._workspace_impact import describe, trace
from .citations import _check_citation
from .figures import FIGURE_FILE, _check_figure_bytes
from .impact import compare_workflow
from .project import inspect_project, pack_project, project_inventory, restore_project
from .tables import TABLE_FILE, _check_table_bytes
from .workspace import _read_current, _scan_resolved, read_item


def _local(root, value):
    if (not isinstance(value, str) or not value.isprintable() or not value
            or value.startswith("/") or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError("Choose a relative path inside the workspace.")
    path = root / value
    if path.resolve() != path:
        raise ValueError("Paths through links are not allowed.")
    return path


def _selected(index, ref, kind=None):
    if isinstance(ref, dict):
        for item in index["items"]:
            if (item["path"] == ref.get("path") and item["sha256"] == ref.get("sha256")
                    and (not kind or item["kind"] == kind)):
                return item
    raise ValueError("Document changed or missing. Refresh the workspace.")


def _check(root, item, raw, index):
    def source(kind, digest):
        for candidate in index["items"]:
            if candidate["kind"] == kind and candidate["sha256"] == digest:
                return candidate
        raise ValueError(f"No matching {kind} in this scan. Check the source files and limits.")

    def companion(entry, name):
        path = Path(entry["path"]).with_name(name)
        return _read_current(root, path.as_posix(), limit=16 * 1024 * 1024)

    run = source("run", item.get("report_sha256"))
    report = read_item(root, run)
    sources = {"run": run["path"]}
    record = load_json(raw)
    if item["kind"] == "citation":
        result = _check_citation(report, record)
    elif item["kind"] == "table-provenance":
        result = _check_table_bytes(report, companion(item, TABLE_FILE), raw)
    elif item["kind"] == "figure-provenance":
        table = source("table-provenance", item.get("table_provenance_sha256"))
        sources["table"] = table["path"]
        result = _check_figure_bytes(report, companion(table, TABLE_FILE), read_item(root, table),
                                     companion(item, FIGURE_FILE), raw)
    else:
        raise ValueError("Choose a citation, table or figure.")
    response = {"result": result, "sources": sources}
    if result["status"] == "verified":
        response["record"] = record
    return response


def request(project, action, body):
    root = project.root
    if action in ("workspace-pack", "workspace-restore") and not isinstance(body.get("expected"), dict):
        raise ValueError("Preview the inventory first.")
    if action in ("workspace-inspect", "workspace-restore"):
        archive = _local(root, body.get("archive"))
        if action == "workspace-inspect":
            return inspect_project(archive)
        inputs = body.get("inputs", {})
        if not isinstance(inputs, dict):
            raise ValueError("Expected input names and paths.")
        return restore_project(archive, _local(root, body.get("destination")), expected=body["expected"],
                               inputs={name: _local(root, path) for name, path in inputs.items()})

    index = _scan_resolved(root, max_files=body.get("max_files", 1000), max_depth=body.get("max_depth", 8))
    if action == "workspace-scan":
        return index
    item = _selected(index, body.get("item"))
    raw = read_item(root, item)
    if action == "workspace-read":
        text = raw.decode("utf-8")
        return {"text": text[:131072], "truncated": len(text) > 131072}
    if action == "workspace-branch" and item["kind"] == "run":
        for row in load_json(raw)["branches"]:
            if row.get("index") == body.get("branch"):
                return row
        raise ValueError("Branch missing from the source report.")
    if action == "workspace-check":
        return _check(root, item, raw, index)
    if action == "workspace-compare":
        workflow = _selected(index, body.get("workflow"), "workflow")
        snapshot = _selected(index, body.get("snapshot"), "impact-snapshot")
        if item["kind"] == "run" and snapshot.get("snapshot_id") != item.get("snapshot_id"):
            raise ValueError("Choose the matching snapshot for this run.")
        read_item(root, workflow)
        report = compare_workflow(root / workflow["path"], load_json(read_item(root, snapshot)))
        read_item(root, workflow)
        evidence = trace(report, root, index)
        review = evidence["review"]
        for row in review:
            row["description"] = describe(row, review)
        return {"workspace": evidence, **{k: report[k] for k in ("changed", "changes", "direct", "affected")}}
    if item["kind"] == "workflow" and action in ("workspace-preview", "workspace-pack"):
        options = {"include_inputs": body.get("include_inputs", False)}
        for name, kind in (("protocol", "review-protocol"), ("settings", "config"), ("preset", "preset")):
            if body.get(name):
                entry = _selected(index, body[name], kind)
                read_item(root, entry)
                options[name] = root / entry["path"]
        workflow = root / item["path"]
        if action == "workspace-preview":
            return project_inventory(workflow, **options)
        return pack_project(workflow, _local(root, body.get("archive")), expected=body["expected"], **options)
    raise ValueError("Unsupported workspace operation")
