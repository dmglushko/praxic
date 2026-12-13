"""Portable, declaration-only workflow handoffs. No module execution or installation."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Mapping
from functools import wraps
from pathlib import Path
from tempfile import TemporaryDirectory

from ._evidence import load_json
from ._review_protocol import parse
from .config import read_config
from .modules import MANIFEST, _path_problem
from .presets import load_preset, preset_catalog
from .workflow import load_workflow

_MAGIC = b"praxic-project-v1\n"
_LIMIT = 4 << 20
_RESERVED = {"__pycache__", "cache", "config", "credentials", "secrets", "id_rsa", "id_ed25519"}


def _validate_shapes(function):
    @wraps(function)
    def checked(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
            raise ValueError(f"malformed project declaration or inventory: {exc}") from None
    return checked


def _local(path, *, new=False):
    path = Path(path).absolute()
    for parent in reversed(path.parents):
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise ValueError(f"expected a directory without symlinks: {parent}")
    if new:
        if path.is_symlink() or path.exists():
            raise FileExistsError(f"{path} already exists")
    elif path.is_symlink():
        raise ValueError(f"symlink: {path}")
    return path


def _file(path):
    path = _local(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"expected a regular file without links: {path}")
    return path


def _relative(name):
    if (not isinstance(name, str) or _path_problem(name) or not name.isprintable()
            or any(part.lower().split(".")[0] in _RESERVED for part in name.split("/"))
            or name.lower().endswith((".pem", ".key", ".p12", ".pyc"))):
        raise ValueError(f"unsafe or reserved project path: {name!r}")
    return name


def _document(path):
    doc = load_json(_file(path).read_bytes())
    if not isinstance(doc, dict):
        raise ValueError("expected a JSON object")

    def check(value):
        if isinstance(value, dict):
            for key, item in value.items():
                check(key)
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, str) and re.search(r"(?:^|[\s=,;:([{<`'\"])(?:/(?!/)|~[/\\]|[A-Za-z]:[/\\]|\\\\|file:)", value):
            raise ValueError("machine-local path in project metadata")

    check(doc)
    return doc


@_validate_shapes
def _declarations(workflow, protocol, preset, settings):
    """Check local paths before the workflow loader resolves any of them."""
    root = workflow.parent
    files = {}
    sources = set()

    def add(name, role, source=None, **extra):
        name = _relative(name)
        if name in files:
            raise ValueError(f"duplicate project path: {name}")
        # Praxic automatically loads this file when running from the restored directory.
        if name.partition("/")[0].casefold() == "praxic.json" and role != "settings":
            raise ValueError("praxic.json is reserved for project settings")
        path = _file(source if source is not None else root / name)
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        if identity in sources:
            raise ValueError(f"duplicate project source for {name}")
        sources.add(identity)
        files[name] = (path, dict(role=role, **extra))

    add("workflow.json", "workflow", workflow)
    doc = _document(workflow)
    for name, spec in doc.get("inputs", {}).items():
        add(spec["path"], "input", input=name)
    seen = set()
    for node in doc["nodes"].values():
        folder = Path(_relative(node["module"]))
        manifest = folder if folder.name == MANIFEST else folder / MANIFEST
        if manifest in seen:
            continue
        seen.add(manifest)
        add(str(manifest), "manifest")
        module = _document(root / manifest)
        for member in [module["entry"], *module.get("code", [])]:
            executable = module.get("runtime") == "executable" and member == module["entry"]
            add(str(manifest.parent / _relative(member)), "code", executable=executable)
    if protocol is not None:
        add("review.json", "protocol", protocol)
        parse(_document(protocol))
    if preset is not None:
        add("preset.json", "preset", preset)
        load_preset(_document(preset))
    if settings is not None:
        add("praxic.json", "settings", settings)
    names = {name.casefold() for name in files}
    if len(names) != len(files) or any(str(parent) in names for name in names for parent in Path(name).parents):
        raise ValueError("duplicate or conflicting project paths ignoring case")
    load_workflow(workflow)
    return files


def _transfer(stream, size, target=None):
    digest = hashlib.sha256()
    while size:
        block = stream.read(min(size, 1 << 20))
        if not block:
            raise ValueError("project file size mismatch")
        digest.update(block)
        if target is not None:
            target.write(block)
        size -= len(block)
    return digest.hexdigest()


def _copy(path, record, target=None):
    with _file(path).open("rb") as stream:
        digest = _transfer(stream, record["size"], target)
        if stream.read(1) or digest != record.get("sha256", digest):
            raise ValueError(f"size or SHA-256 mismatch: {record['path']}")
        return digest


def _header(index):
    raw = json.dumps(index, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    if len(raw) > _LIMIT:
        raise ValueError("project inventory too large")
    return _MAGIC + hashlib.sha256(raw).digest() + raw


def project_inventory(workflow: str | Path, *, include_inputs: bool = False,
                      protocol: str | Path | None = None, preset: str | Path | None = None,
                      settings: str | Path | None = None) -> dict:
    """Preview precisely the files, digests and disclosures in a proposed handoff."""
    return _package(workflow, None, include_inputs, protocol, preset, settings, None)


def pack_project(workflow: str | Path, archive: str | Path, *, include_inputs: bool = False,
                 protocol: str | Path | None = None, preset: str | Path | None = None,
                 settings: str | Path | None = None, expected: dict | None = None) -> dict:
    """Create a new deterministic handoff, optionally pinning the previewed inventory."""
    return _package(workflow, _local(archive, new=True), include_inputs, protocol, preset, settings, expected)


def _confirm(index, expected):
    if expected is not None and _header(index) != _header(expected):
        raise ValueError("The project changed after preview. Check the inventory again.")


def _package(workflow, archive, include_inputs, protocol, preset, settings, expected):
    if type(include_inputs) is not bool:
        raise ValueError("include_inputs must be a boolean")
    workflow = _local(workflow)
    with TemporaryDirectory() as tmp:
        if isinstance(preset, str) and preset in preset_catalog():
            definition = load_preset(preset)
            preset = Path(tmp) / "preset.json"
            preset.write_text(json.dumps(definition, sort_keys=True) + "\n", encoding="utf-8")
        files = _declarations(workflow / "workflow.json" if workflow.is_dir() else workflow,
                              protocol, preset, settings)
        records = []
        for name, (path, fields) in sorted(files.items()):
            record = dict(path=name, size=path.stat().st_size, included=fields["role"] != "input" or include_inputs,
                          **fields)
            if fields["role"] == "settings":
                # Bind the archive to the exact bytes that passed validation.
                _, record["sha256"] = read_config(path, scope="project")
            else:
                record["sha256"] = _copy(path, record)
            records.append(record)
        index = {"praxic_project": 1, "files": records}
        header = _header(index)
        if archive is None:
            return index
        _confirm(index, expected)
        out = archive.open("xb")
        try:
            with out:
                out.write(header)
                for record in records:
                    if record["included"]:
                        _copy(files[record["path"]][0], record, out)
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
        return index


@_validate_shapes
def _unpack(archive, root):
    with _file(archive).open("rb") as stream:
        if stream.read(len(_MAGIC)) != _MAGIC:
            raise ValueError("expected a Praxic project v1 archive")
        checksum = stream.read(32)
        raw = stream.readline(_LIMIT + 1)
        if len(raw) > _LIMIT or hashlib.sha256(raw).digest() != checksum:
            raise ValueError("invalid project inventory size or checksum")
        index = load_json(raw)
        if (_MAGIC + checksum + raw != _header(index) or set(index) != {"praxic_project", "files"}
                or type(index["praxic_project"]) is not int or index["praxic_project"] != 1
                or not isinstance(index["files"], list)):
            raise ValueError("invalid project inventory or checksum")
        records = {}
        for record in index["files"]:
            name = _relative(record["path"])
            if (name in records or type(record["size"]) is not int or record["size"] < 0
                    or type(record["included"]) is not bool or not re.fullmatch("[0-9a-f]{64}", record["sha256"])
                    or ("executable" in record and type(record["executable"]) is not bool)
                    or (not record["included"] and record["role"] != "input")):
                raise ValueError(f"duplicate or invalid project record: {name}")
            records[name] = record
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            # Omitted inputs remain empty only during static graph validation.
            with path.open("xb") as target:
                if record["included"] and _transfer(stream, record["size"], target) != record["sha256"]:
                    raise ValueError(f"SHA-256 mismatch: {name}")
            if record.get("executable"):
                path.chmod(0o700)
        if stream.read(1):
            raise ValueError("trailing bytes in project archive")

    def optional(name, role):
        return root / name if records.get(name, {}).get("role") == role else None

    settings = optional("praxic.json", "settings")
    if settings is not None:
        read_config(settings, scope="project")
    files = _declarations(root / "workflow.json", optional("review.json", "protocol"),
                          optional("preset.json", "preset"), settings)
    if list(records) != sorted(files):
        raise ValueError("inventory differs from declared files")
    for name, (_, fields) in files.items():
        record = records[name]
        if {k: v for k, v in record.items() if k not in ("path", "size", "sha256", "included")} != fields:
            raise ValueError(f"inventory differs from declaration: {name}")
    return index


def inspect_project(archive: str | Path) -> dict:
    """Verify included bytes and contracts, returning the inventory without running code."""
    with TemporaryDirectory() as tmp:
        return _unpack(archive, Path(tmp))


def restore_project(archive: str | Path, directory: str | Path, *,
                    inputs: Mapping[str, str | Path] | None = None, expected: dict | None = None) -> dict:
    """Verify the archive and all omitted inputs before publishing a new directory."""
    directory = _local(directory, new=True)
    with TemporaryDirectory(dir=directory.parent) as tmp:
        root = Path(tmp) / "project"
        root.mkdir()
        index = _unpack(archive, root)
        _confirm(index, expected)
        needed = {r["input"]: r for r in index["files"] if not r["included"]}
        supplied = dict(inputs or {})
        if needed.keys() != supplied.keys():
            raise ValueError(f"expected local inputs {sorted(needed)}, received {sorted(supplied)}")
        for name, record in needed.items():
            with (root / record["path"]).open("wb") as target:
                _copy(supplied[name], record, target)
        _local(directory, new=True)
        root.rename(directory)
        return index
