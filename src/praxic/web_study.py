"""One project's append-only notebooks, evidence checks and reviewed transfers."""

from pathlib import Path
from tempfile import TemporaryDirectory

from . import study_exchange as exchange
from ._files import directory, read_file
from .citations import _check_citation, _read
from .study import FILE_KINDS, KINDS, _open_revision, _study_file, add_study_entry, create_study, study_status
from .study_merge import merge_studies, preview_study_merge


def _path(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("Choose a path inside the project.")
    path = root / name
    if path == root or path.resolve() != path:
        raise ValueError("Choose a project path without symbolic links.")
    return path


def _open(root, path):
    book, revision = _open_revision(path)
    return {"book": book, "path": str(path.relative_to(root)), "digest": revision,
            "kinds": KINDS, "fileKinds": FILE_KINDS}


def _preview(record, body):
    # Commit to the full inventory without sending multi-megabyte data back in a request.
    token = exchange._digest(exchange._encode(record))
    if "preview" not in body:
        return {"summary": record, "preview": token}
    if token != body["preview"]:
        raise ValueError("The selection or source changed. Preview again.")
    return None


def _restore(root, body):
    source = _path(root, body["source"])
    if "preview" not in body:
        return _preview(exchange.inspect_study_pack(source), body)
    target = _path(root, body["destination"])
    # The archive can be replaced during verification. Restore only the reviewed bytes.
    limit = max(map(len, exchange._MAGIC.values())) + 32 + exchange._METADATA + exchange._EVIDENCE
    with TemporaryDirectory() as folder, directory(source.parent) as fd:
        copy = Path(folder) / "study.pack"
        copy.write_bytes(exchange._bounded(fd, source.name, limit))
        _preview(exchange.inspect_study_pack(copy), body)
        exchange.restore_study(copy, target)
    return _open(root, target / "study.json")


def request(project, action, body):
    root = project.root
    if action == "study-restore":
        return _restore(root, body)
    if action == "study-citation":
        with directory(root) as fd, read_file(fd, body["report"]) as report, read_file(fd, body["citation"]) as citation:
            return _check_citation(report.read(), _read(citation.read())[1])

    path = _path(root, body.get("path", "study.json"))
    if action == "study-open":
        if not path.exists():
            return {"path": str(path.relative_to(root)), "book": None}
        return _open(root, path)
    if action == "study-create":
        create_study(path, body["title"])
        return _open(root, path)
    if action == "study-attach":
        name, kind = body["file"], body["kind"]
        return {"path": name, "kind": kind, "sha256": _study_file(path, name, kind)}
    digest = body.get("digest")
    if not digest:
        raise ValueError("Open the study first.")
    if action == "study-check":
        return study_status(path, expected_notebook=digest)
    if action == "study-append":
        files = body.get("files", [])
        add_study_entry(path, body["id"], body["kind"], body["text"],
                        files=[(f["kind"], f["path"]) for f in files],
                        expected_files={f["path"]: f["sha256"] for f in files},
                        expected_notebook=digest, supports=body.get("supports", []),
                        contradicts=body.get("contradicts", []), depends_on=body.get("depends_on", []))
        return _open(root, path)
    if action == "study-pack":
        ids = body.get("ids")
        include = body.get("include", [])
        inventory = exchange.study_inventory(path, entry_ids=ids, include=include)
        if inventory["source_sha256"] != digest:
            raise ValueError("Reload the changed study first.")
        if preview := _preview(inventory, body):
            return preview
        archive = _path(root, body["destination"])
        exchange.pack_study(path, archive, entry_ids=ids, include=include, expected=inventory)
        return {"archive": str(archive.relative_to(root))}
    if action == "study-merge":
        source = _path(root, body["source"])
        summary = preview_study_merge(path, source)
        if summary["left_sha256"] != digest:
            raise ValueError("Reload the changed study first.")
        if preview := _preview(summary, body):
            return preview
        target = _path(root, body["destination"])
        merge_studies(path, source, target, expected=summary["token"])
        return _open(root, target)
    raise ValueError("Unknown study action")
