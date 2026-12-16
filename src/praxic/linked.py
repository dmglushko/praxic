"""Project-local module definitions. Each load captures a private execution snapshot."""

from __future__ import annotations

import copy
import hashlib
import json
from contextlib import contextmanager
import tempfile
from dataclasses import replace
from pathlib import Path

from ._evidence import load_json
from ._files import directory, read_file
from ._import_files import _Files, _write, build_files
from ._import_mapping import compile_mapping
from ._import_suggest import relative, suggest
from .modules import ModuleError, _publish, pack_module


def linked_definition(root, *, previous=(), **request):
    """Suggest one editable definition from a command or Python example, without running it."""
    with directory(Path(root).resolve()) as fd:
        binding = suggest(_Files(fd), request, previous=previous)["draft"]
    binding.pop("path")
    examples = {"inputs": {}, "outputs": {}}
    for row in binding["rows"]:
        role = row["role"]
        if role in ("input", "output") and row["value"]:
            examples[role + "s"][row["name"]] = relative(row["value"])
            row["value"] = "" if role == "input" else f"outputs/{row['name']}{row['ext']}"
    return {"praxic_link": 1, "binding": binding, "examples": examples}


def materialize(root, definition):
    """Compile the reviewed mapping against current files. Never open example paths."""
    if type(definition.get("praxic_link")) is not int or definition["praxic_link"] != 1:
        raise ValueError("expected praxic_link version 1")
    if set(definition) - {"praxic_link", "binding", "examples", "contracts"}:
        raise ValueError("unknown linked module field")
    plan = copy.deepcopy(definition["binding"])
    if len(plan["commands"]) > 1:
        raise ValueError("linked definitions take one command per step")
    for row in plan["rows"]:
        if row["role"] == "input":
            row["value"] = ""
    with directory(Path(root).resolve()) as fd:
        files = _Files(fd)
        manifest, _ = compile_mapping(files, plan, linked=True)
    manifest["qualified_flags"] = True
    for field in ("examples", "contracts"):
        for group, items in definition.get(field, {}).items():
            if group not in ("inputs", "outputs"):
                raise ValueError(f"unknown port group {group}")
            for name, value in items.items():
                if name not in manifest[group]:
                    raise ValueError(f"unknown {group} port {name}")
                if field == "examples":
                    relative(value)
                else:
                    manifest[group][name]["contract"] = value
    snapshot = tempfile.TemporaryDirectory(prefix="praxic-link-")
    try:
        blobs = build_files(files, manifest, plan)
        module = _write(blobs, Path(snapshot.name))
        inventory = [
            {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
             "executable": executable}
            for name, (data, executable) in blobs.items()
        ]
        return replace(module, _snapshot=snapshot, _inventory=inventory)
    except BaseException:
        snapshot.cleanup()
        raise


def read_definition(path):
    path = Path(path).absolute()
    if path.parent.name != "modules" or not path.name.endswith(".module.json"):
        raise ValueError("linked module must be modules/<name>.module.json")
    with directory(path.parent) as fd, read_file(fd, path.name) as stream:
        return load_json(stream.read())


def load_linked(path):
    try:
        return materialize(path.absolute().parent.parent, read_definition(path))
    except (OSError, ValueError, AttributeError, KeyError, TypeError, IndexError) as exc:
        raise ModuleError(f"{path}: invalid linked module: {exc}") from exc


@contextmanager
def keep_linked_modules(modules, out):
    """Capture before execution, then publish only after the report is saved."""
    linked = {node: m for node, m in modules.items() if m._snapshot is not None}
    if not linked:
        yield
        return
    target = out / "linked-modules"
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"{target} already exists")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".praxic-packs-") as tmp:
        staging = Path(tmp) / "linked-modules"
        staging.mkdir(mode=0o700)
        archives, nodes = {}, {}
        for node, module in linked.items():
            if module.root not in archives:
                archive = Path(tmp) / "module.zip"
                digest = pack_module(module.root, archive, expected_files=module._inventory)["sha256"]
                archive.replace(staging / f"{digest}.zip")
                archives[module.root] = digest
            nodes[node] = archives[module.root]
        index = json.dumps({"version": 1, "nodes": nodes}, indent=2, sort_keys=True)
        (staging / "index.json").write_text(index + "\n", encoding="utf-8")
        yield
        _publish(staging, target)


def helper_suggestions(root, module, binding):
    """Check direct imports in the captured Python files without loading any candidates."""
    from .python_stages import _imports

    commands = binding["commands"]
    if commands and commands[0][0] not in ("python", "python3"):
        return []
    entry = Path(commands[0][1] if commands else binding["source"])
    roots = {entry.parent} if commands else {entry.parent, Path(".")}
    declared = {Path(name).relative_to("snapshot") for name in module.files if name.startswith("snapshot/")}
    candidates = set()
    for path in declared:
        if path != entry and path.suffix != ".py":
            continue
        data = (module.root / "snapshot" / path).read_bytes()
        for base in roots:
            if not path.is_relative_to(base):
                continue
            try:
                for parts in _imports(path, base, data=data):
                    prefix = base
                    for part in parts:
                        if not part.isidentifier():
                            break
                        prefix /= part
                        candidates.update((prefix.with_suffix(".py"), prefix / "__init__.py"))
            except (SyntaxError, ValueError, RecursionError):
                continue  # Some scripts target a different Python version.
    hints = []
    with directory(root) as fd:
        files = _Files(fd)
        for candidate in sorted(candidates - declared):
            try:
                if files.exists(candidate.as_posix()):
                    hints.append(candidate.as_posix())
            except (OSError, ValueError):
                continue  # Inaccessible paths and links are never suggested.
    return hints
