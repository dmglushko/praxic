"""Deterministic empirical exports. Only locally derived digests become filenames."""

import os
import stat
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import assessment, empirical, lineage, selection
from .inspection import EvidenceView
from .records import require
from .store import (
    _DIR_FLAGS,
    _READ_FLAGS,
    Error,
    Store,
    _check_id,
    canonical,
    digest,
    stream_digest,
)

SCHEMA = "praxic-empirical/1"


def _entry(view, row, check):
    source = view.get(row["source"]) if row["kind"] == selection.KIND else row
    sha = source["sha256"] if source["kind"] == "file_result" else source["manifest"]
    artifact = source.get("artifact")
    origin = check.artifacts.get(artifact, {})
    entry = {
        "kind": row["kind"],
        "scope": source["scope"],
        "source": source["id"],
        "sha256": sha,
        "size": view.blob_size(sha),
        "artifact": artifact,
        "occurrence": origin.get("occurrence"),
        "producer": origin.get("producer"),
        "original_producer": origin.get("original_producer"),
        "hit": origin.get("hit"),
        "inputs": check.requests.get(origin.get("request"), {}).get("inputs", []),
        "run": source.get("run"),
        "node": source.get("node"),
        "output": source.get("output"),
        "support": check.support,
        "blockers": check.blockers,
        "missing_external": check.missing_external,
        "measurements": check.measurements,
    }
    if "table" in source:
        entry.update(table=source["table"], runs=view.get(source["table"])["runs"])
    if row["kind"] == selection.KIND:
        entry.update(spec=row["spec"], readings=check.readings, coverage=check.coverage)
    return entry


def _derive(view, roots, self_contained=False, *, accessed=None):
    require(type(self_contained) is bool, "Use a boolean self_contained flag")
    needed = set()
    manifest = {
        "schema": SCHEMA,
        "snapshot": view.snapshot,
        "mode": "bundle" if self_contained else "project",
        "entries": {},
        "blobs": {},
        "requests": {},
        "reuse": {},
        "runs": {},
        "artifacts": {},
        "external_not_included": {},
    }
    for key in roots:
        row = view.get(key)
        require(row["kind"] in {"file_result", selection.KIND}, "Select files or selections")
        evidence = EvidenceView(view.store)
        check = empirical.verify(evidence, row)
        needed.update(evidence.checked)
        if accessed is not None:
            accessed.update(evidence.records.loaded)
            accessed.add(key)
        entry = _entry(view, row, check)
        manifest["entries"][key] = entry
        manifest["blobs"][entry["sha256"]] = entry["size"]
        for field in ("runs", "requests", "artifacts", "reuse"):
            manifest[field].update(check[field])
        for ext in check.evidence.external:
            manifest["external_not_included"][ext.id] = ext
    if self_contained:
        # The checked set includes every streamed dependency, even for cache hits,
        # sibling outputs, table projections and dynamic scheduler decisions.
        for sha in sorted(needed - manifest["blobs"].keys()):
            manifest["blobs"][sha] = view.blob_size(sha)
        manifest["inventory"] = _inventory(view)
    return manifest


def _inventory(view):
    rows = view.records.query(
        "SELECT kind,count(*),sum(length(body)+1) FROM records "
        "WHERE kind!='verdict' GROUP BY kind ORDER BY kind"
    )
    return {
        "bytes": sum(size for _, _, size in rows),
        "records": sum(count for _, count, _ in rows),
        "by_kind": {kind: count for kind, count, _ in rows},
    }


def _write_inventory(view, stream):
    for (body,) in view.records.db.execute(
        "SELECT body FROM records WHERE kind!='verdict' ORDER BY id"
    ):
        stream.write(body)
        stream.write(b"\n")


def preview(view, roots, self_contained):
    accessed = set()
    manifest = _derive(view, roots, self_contained, accessed=accessed)
    roles = defaultdict(set)
    for ref in lineage.references(view, ids=accessed):
        if ref["role"] not in {"library", "executable"}:
            roles[ref["digest"]].add(ref["role"])
    for entry in manifest["entries"].values():
        roles[entry["sha256"]].add("selected")
        roster = entry.get("coverage", {}).get("roster")
        if roster:
            roles[view.get(roster)["sha256"]].add("roster")
    for run in manifest["runs"].values():
        for node in run["nodes"].values():
            for artifact in node["outputs"].values():
                roles[manifest["artifacts"][artifact]["sha256"]].add("run_output")
    blobs = {
        sha: {"size": size, "reasons": sorted(roles[sha] or {"receipt_or_capture"})}
        for sha, size in sorted(manifest["blobs"].items())
    }
    inventory = manifest.get("inventory", {"bytes": 0, "records": 0, "by_kind": {}})
    metadata = len(canonical(manifest))
    payload = sum(manifest["blobs"].values())
    return assessment.report(
        {
            "mode": manifest["mode"],
            "snapshot": view.snapshot,
            "blobs": blobs,
            "manifest_bytes": metadata,
            "blob_bytes": payload,
            "inventory": inventory,
            "total_bytes": inventory["bytes"] + metadata + payload,
            "records_outside_check": inventory["records"] - len(accessed) if self_contained else 0,
            "external_not_included": manifest["external_not_included"],
            "exposure": "All pinned records, including unrelated metadata, paths, notes and decisions"
            if self_contained
            else "Selected metadata, including staged filenames and decisions",
        }
    )


@contextmanager
def _directory(path):
    """Anchor access to an existing directory without following any supplied links."""
    absolute = Path(path).absolute()
    fd = os.open(absolute.anchor, _DIR_FLAGS)
    try:
        for part in absolute.parts[1:]:
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except OSError as exc:
                raise Error("unsafe_path", f"Cannot open directory {absolute}: {exc}") from exc
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _create(folder, name, cleanup):
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o400, dir_fd=folder)
    cleanup.callback(os.unlink, name, dir_fd=folder)
    return os.fdopen(fd, "wb")


def export(project, roots, destination, snapshot, self_contained):
    target = Path(destination).absolute()
    require(
        not target.parent.resolve().is_relative_to(project.root),
        "Choose a fresh location outside the project",
    )
    with _directory(target.parent) as parent, ExitStack() as folders, ExitStack() as cleanup:
        with project._verified(snapshot) as checked:
            view = checked._view(snapshot)
            manifest = _derive(view, roots, self_contained)
            try:
                os.mkdir(target.name, 0o700, dir_fd=parent)
            except FileExistsError:
                raise Error("destination_exists", "Choose a fresh destination") from None
            cleanup.callback(os.rmdir, target.name, dir_fd=parent)
            folder = os.open(target.name, _DIR_FLAGS, dir_fd=parent)
            folders.callback(os.close, folder)
            os.mkdir("blobs", 0o700, dir_fd=folder)
            cleanup.callback(os.rmdir, "blobs", dir_fd=folder)
            blobs = os.open("blobs", _DIR_FLAGS, dir_fd=folder)
            folders.callback(os.close, blobs)
            for sha in manifest["blobs"]:
                with _create(blobs, sha, cleanup) as output:
                    view.copy_blob(sha, output)
            if self_contained:
                with _create(folder, "records.jsonl", cleanup) as output:
                    _write_inventory(view, output)
            with _create(folder, "manifest.json", cleanup) as output:
                output.write(canonical(manifest))
        cleanup.pop_all()
    return assessment.report({"destination": str(target), "manifest": manifest})


@contextmanager
def _regular(folder, name):
    """Read only fixed names or independently calculated digests, never manifest paths."""
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"Unsafe file {name}", "unsafe_path"
        )
        fd = os.open(name, _READ_FLAGS, dir_fd=folder)
    except FileNotFoundError:
        raise Error("missing_evidence", f"Missing export file {name}") from None
    except OSError as exc:
        raise Error("unsafe_path", f"Cannot open export file {name}: {exc}") from exc
    with os.fdopen(fd, "rb") as stream:
        require(os.path.samestat(info, os.fstat(fd)), f"Export file changed: {name}", "unsafe_path")
        yield stream


@contextmanager
def _open(directory):
    with _directory(directory) as folder:
        try:
            blobs = os.open("blobs", _DIR_FLAGS, dir_fd=folder)
        except OSError as exc:
            raise Error("unsafe_path", f"Cannot open export blobs: {exc}") from exc
        try:
            yield folder, blobs
        finally:
            os.close(blobs)


def _compare(folder, blobs, manifest):
    expected = canonical(manifest)
    with _regular(folder, "manifest.json") as stream:
        require(
            stream.read(len(expected) + 1) == expected,
            "Export manifest differs from the requested evidence",
            "export_mismatch",
        )
    for sha, size in manifest["blobs"].items():
        with _regular(blobs, sha) as stream:
            require(
                os.fstat(stream.fileno()).st_size == size and stream_digest(stream) == (sha, size),
                f"Exported bytes differ for {sha}",
                "digest_mismatch",
            )
    names = {"manifest.json", "blobs"}
    if manifest["mode"] == "bundle":
        names.add("records.jsonl")
    require(
        set(os.listdir(folder)) == names and set(os.listdir(blobs)) == manifest["blobs"].keys(),
        "Unexpected export contents",
        "export_mismatch",
    )


def _result(manifest, require_support):
    require(type(require_support) is bool, "Use a boolean support flag")
    entries = manifest["entries"]
    supported = all(e["support"] == "supported" for e in entries.values())
    result = {
        "schema": assessment.SCHEMA,
        "operation": "verify_bundle" if manifest["mode"] == "bundle" else "verify_export",
        "completeness": "all_pinned_records_and_linked_blobs"
        if manifest["mode"] == "bundle"
        else "selected_payloads_only",
        "reproduction": "not_run",
        "exit_code": 0,
        "causes": [],
        "snapshot": manifest["snapshot"],
        "mode": manifest["mode"],
        "entries": entries,
        "integrity": "verified",
        "provenance": "verified",
        "supported": supported,
        "support": "supported" if supported else "unsupported",
        "measurements": "verified"
        if any(e["kind"] == selection.KIND for e in entries.values())
        else "not_requested",
        "checked": [
            "record_inventory",
            "linked_evidence",
            "manifest",
            "exported_bytes",
            "current_support",
        ],
        "not_run": ["lean", "numerical_reproduction"],
        "external_not_included": manifest["external_not_included"],
        "verified_blobs": len(manifest["blobs"]),
    }
    if require_support and not supported:
        if any(e["missing_external"] for e in entries.values()):
            assessment._fail(result, 4, "external_required")
        assessment._fail(result, 3, "unsupported")
        raise assessment.GateError(assessment.report(result))
    return assessment.report(result)


def verify_export(view, roots, directory, require_support):
    manifest = _derive(view, roots)
    with _open(directory) as (folder, blobs):
        _compare(folder, blobs, manifest)
    return _result(manifest, require_support)


class _Bundle(Store):
    """Private reconstruction backed only by the open bundle's flat blob directory."""

    def __init__(self, directory, blobs):
        super().__init__(directory)
        self.blobs = blobs

    @contextmanager
    def _open_blob(self, key):
        _check_id(key)
        try:
            with _regular(self.blobs, key) as stream:
                yield stream
        except Error as exc:
            if exc.code == "missing_evidence":
                raise Error("not_found", f"Missing bundle blob {key}") from exc
            raise

    def blob(self, id):
        with self._open_blob(id) as stream:
            data = stream.read()
        require(digest(data) == id, f"Bundle blob differs: {id}", "digest_mismatch")
        return data


def _rows(stream):
    previous = ""
    for line in stream:
        require(line.endswith(b"\n"), "Unterminated inventory record", "corrupt")
        body = line[:-1]
        key = digest(body)
        require(key > previous, "Duplicate or unordered inventory record", "corrupt")
        previous = key
        yield key, body


def verify_bundle(roots, directory, *, snapshot, require_support=False):
    """Verify a self-contained export using only the supplied IDs, pin and directory."""
    _check_id(snapshot, "snapshot")
    require(isinstance(roots, (list, tuple)) and roots, "Supply file or selection IDs")
    keys = sorted(_check_id(key) for key in roots)
    require(len(keys) == len(set(keys)), "Supply distinct IDs")
    with _open(directory) as (folder, blobs), _regular(folder, "records.jsonl") as stream:
        store = _Bundle(directory, blobs)
        with store._verified_rows(_rows(stream), snapshot):
            view = EvidenceView(store)
            require(view.records.count == len(view.records), "Unpinned inventory record", "corrupt")
            manifest = _derive(view, keys, True)
            _compare(folder, blobs, manifest)
    return _result(manifest, require_support)
