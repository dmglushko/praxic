"""Reviewable imports. Only confirmed node.port references reach the v1 planner."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from ._files import directory
from ._import_suggest import relative
from .authoring import WorkflowDraft
from .linked import helper_suggestions, linked_definition, materialize, read_definition
from .workflow import WorkflowError, _object, _parse


def split_commands(root, commands: str, *, ordered=False, in_place=()) -> dict:
    """Start an editable recipe. Each nonempty line is a separate proposed module."""
    steps, previous, edits = {}, set(), set(in_place)
    for line in commands.splitlines():
        if not line.strip():
            continue
        definition = linked_definition(root, kind="cli", command=line, previous=previous)
        name = base = definition["binding"]["name"]
        i = 1
        while name in steps or name == "inputs":
            i += 1
            name = f"{base}_{i}"
        for row in definition["binding"]["rows"]:
            key = row["name"]
            ref = f"{name}.{key}"
            if row["role"] == "input" and ref in edits:
                edits.remove(ref)
                row["in_place"] = True
                evidence = definition["examples"]
                if key in evidence["outputs"]:
                    raise WorkflowError(f"{ref} already has an output")
                evidence["outputs"][key] = evidence["inputs"][key]
                definition["binding"]["result"]["mode"] = "none"
        steps[name] = {"definition": definition}
        if ordered:
            previous.update(definition["examples"]["outputs"].values())
    if edits:
        raise WorkflowError(f"unknown in-place input(s): {sorted(edits)}")
    if not steps:
        raise WorkflowError("expected at least one command")
    return {"steps": steps, "order": list(steps) if ordered else [], "inputs": {}}


def _digest(obj):
    # Order matters for command lines and repeated inputs.
    return hashlib.sha256(json.dumps(obj, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _examples(definition):
    hints = definition.get("examples", {})
    return {group: {k: relative(v) for k, v in hints.get(group, {}).items()}
            for group in ("inputs", "outputs")}


def _rank(draft, dest, port, ref, paths, example, writer):
    src, key = ref.split(".")
    if src == "inputs":
        kind = draft.data["inputs"][key]["type"]
        ext = Path(paths[ref]).suffix
    else:
        output = draft.modules[src].outputs[key]
        kind, ext = output.type, output.ext
    reasons = []
    if ref == writer:
        reasons.append("ordered handoff")
    if example and paths.get(ref) == example:
        reasons.append("example path")
    if port.contract:
        reasons.append("required contract")
    if kind == port.type and kind not in ("file", "json"):
        reasons.append("specific type")
    if example and ext and Path(example).suffix == ext:
        reasons.append("extension")
    if key == dest:
        reasons.append("port name")
    return {"source": ref, "reasons": reasons}


def suggest_links(draft, *, examples=None, order=()):
    """Rank compatible sources for unbound inputs without modifying the draft."""
    examples = examples or {}
    if order and (len(order) != len(draft.modules) or set(order) != set(draft.modules)):
        raise WorkflowError("order must list each step exactly once")
    paths = {f"inputs.{name}": relative(spec["path"])
             for name, spec in draft.data.get("inputs", {}).items()}
    for name in draft.modules:
        paths.update({f"{name}.{key}": relative(value)
                      for key, value in examples.get(name, {}).get("outputs", {}).items()})
    writers, proposals = {}, {}
    priority = ("ordered handoff", "example path", "required contract",
                "specific type", "extension", "port name")
    preceding = {"inputs"}
    for node in order or draft.modules:
        module = draft.modules[node]
        for key, port in module.inputs.items():
            if key in draft.data["nodes"][node].get("inputs", {}):
                continue
            path = examples.get(node, {}).get("inputs", {}).get(key)
            if path:
                path = relative(path)
            writer = writers.get(path)
            choices = [_rank(draft, key, port, ref, paths, path, writer)
                       for ref in draft.sources(node, key)
                       if not order or ref.split(".")[0] in preceding]
            choices.sort(key=lambda c: (tuple(r not in c["reasons"] for r in priority), c["source"]))
            pick = None
            if not port.multiple and not port.optional:
                if writer:
                    if choices and choices[0]["source"] == writer:
                        pick = writer
                elif len(choices) == 1 and port.type not in ("file", "json") and not path:
                    pick = choices[0]["source"]
            proposals[f"{node}.{key}"] = {"example": path, "candidates": choices,
                                          "proposed": pick, "required": not port.optional}
        if order:
            written = {}
            for key in module.outputs:
                path = paths.get(f"{node}.{key}")
                if path:
                    if path in written:
                        raise WorkflowError(f"{node}: multiple outputs claim {path}")
                    written[path] = f"{node}.{key}"
            writers.update(written)
            preceding.add(node)
    return proposals


def _identity(module):
    digests = []
    for name in module.files:
        with (module.root / name).open("rb") as stream:
            digests.append(hashlib.file_digest(stream, "sha256").hexdigest())
    return digests


def _prepare(root, recipe):
    draft = WorkflowDraft(root)
    _object(recipe, "recipe", "steps", "order", "inputs", "artifacts")
    steps = _object(recipe["steps"], "steps")
    if not steps:
        raise WorkflowError("empty import")
    for name, spec in recipe.get("inputs", {}).items():
        draft.add_input(name, spec["path"], spec["type"], contract=spec.get("contract"))
    examples, identities, hints = {}, {}, {}
    definitions = {f"modules/{name}.module.json": step["definition"]
                   for name, step in steps.items() if "definition" in step}
    prepared = {}
    for node, step in steps.items():
        _object(step, node, "definition", "module", "inputs", "settings")
        if ("module" in step) == ("definition" in step) or node == "inputs":
            raise WorkflowError(f"{node}: supply one module or definition, avoid reserved name inputs")
        path = step.get("module", f"modules/{node}.module.json")
        if path in definitions:
            definition = definitions[path]
            if path not in prepared:
                prepared[path] = materialize(draft.root, definition)
            draft.modules[node] = prepared[path]
            draft.data["nodes"][node] = {"module": path}
        else:
            draft.add_node(node, path)
            definition = read_definition(draft.root / path) if path.endswith(".module.json") else {}
        if definition:
            candidates = helper_suggestions(draft.root, draft.modules[node], definition["binding"])
            if candidates:
                hints[node] = candidates
        examples[node] = _examples(definition)
        identities[node] = [_identity(draft.modules[node]), definition]
        for key, value in step.get("settings", {}).items():
            draft.set_setting(node, key, value)
    for node, step in steps.items():
        for key, source in step.get("inputs", {}).items():
            draft.bind(node, key, source)
    order = recipe.get("order", [])
    if not isinstance(order, list):
        raise WorkflowError("order must be a list")
    proposals = suggest_links(draft, examples=examples, order=order)
    missing = []
    for dest, item in proposals.items():
        if item["proposed"]:
            draft.bind(*dest.split("."), item["proposed"])
        elif item["required"]:
            missing.append(dest)
    last = (order or list(steps))[-1]
    draft.data["artifacts"] = recipe.get("artifacts", {
        key: f"{last}.{key}" for key in draft.modules[last].outputs})
    if not missing:
        _parse(draft.path, draft.data, prepared=draft.modules)
    review = {"workflow": draft.data, "suggestions": proposals, "unresolved": missing}
    if hints:
        review["suggested_code"] = hints
    review["digest"] = _digest([recipe, identities, review])
    return review, definitions, draft, identities


def review_import(root, recipe):
    """Return a review including all proposed edges and the exact confirmation digest."""
    return _prepare(root, recipe)[0]


def apply_links(root, recipe, digest):
    """Publish a new project graph last. Never replace existing module or workflow files."""
    root = Path(root).resolve()
    with directory(root, writing=True):
        review, definitions, draft, identities = _prepare(root, recipe)
        if digest != review["digest"]:
            raise WorkflowError("stale review: check the recipe, modules and links again")
        if review["unresolved"]:
            raise WorkflowError("resolve required inputs or import the segment as a compound stage: "
                                + ", ".join(review["unresolved"]))
        modules = root / "modules"
        if definitions:
            modules.mkdir(exist_ok=True)
        created = []
        with tempfile.TemporaryDirectory(dir=root) as temp, directory(modules if definitions else root) as fd:
            try:
                for path, definition in definitions.items():
                    name = Path(path).name
                    file = Path(temp) / name
                    file.write_text(json.dumps(definition, indent=2, allow_nan=False) + "\n")
                    os.link(file, name, dst_dir_fd=fd)
                    created.append((name, file.stat()))
                raw, workflow = draft._checked()
                for node, module in workflow.modules.items():
                    if _identity(module) != identities[node][0]:
                        raise WorkflowError(f"{node}: changed during publication, review again")
                draft._publish(raw, workflow)
            except BaseException:
                for name, record in created:
                    try:
                        if os.path.samestat(record, os.stat(name, dir_fd=fd, follow_symlinks=False)):
                            os.unlink(name, dir_fd=fd)
                    except FileNotFoundError:
                        pass
                raise
    return draft.path
