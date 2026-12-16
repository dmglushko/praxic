"""Passive, portable evidence for potential workflow changes. See docs/impact.md."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any

from ._evidence import load_json
from .modules import MANIFEST, compatible
from .workflow import Workflow, load_workflow

__all__ = ["compare_workflow", "snapshot_workflow"]

_NAME = r"[a-z][a-z0-9_]{0,63}"
_TYPE = r"[a-z0-9][a-z0-9_.+-]*(/[a-z0-9][a-z0-9_.+-]*)*"
_HASH = r"[0-9a-f]{64}"
_RESULTS = ("artifacts", "metrics")


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _metric(key: str) -> str:
    # v1 allows free text for metric keys, unlike node and port identifiers.
    return key if re.fullmatch(_NAME, key) else "@" + _digest(key)


def _metric_ref(ref: str) -> str:
    name, key = ref.split(".")
    return f"{name}.{_metric(key)}"


def _node(workflow: Workflow, name: str, file_digest: Callable[[Path], str]) -> dict:
    module = workflow.modules[name]
    manifest = (module.root / MANIFEST).read_bytes()
    if hashlib.sha256(manifest).hexdigest() != module.manifest_sha256:
        raise ValueError("manifest changed during snapshot")
    spec = load_json(manifest)
    if type(spec["praxic_module"]) is not int:
        raise ValueError("invalid module version")

    # Exclude prose, display metadata and scheduling hints from the calculation.
    contract = {k: spec[k] for k in ("name", "version", "runtime", "requires") if k in spec}
    if module.qualified_flags:
        contract["qualified_flags"] = True
    if module.python_lock:
        contract["python_lock"] = dict(module.python_lock)
    for section in ("inputs", "outputs", "settings"):
        contract[section] = {
            k: {field: v for field, v in value.items() if field != "description"}
            if isinstance(value, dict) else {"type": value}
            for k, value in spec.get(section, {}).items()
        }
    contract["info_flag"] = bool(module.metrics)
    node = workflow.nodes[name]
    given = node.get("settings", {})
    axes = {k: v["sweep"] for k, v in given.items() if isinstance(v, dict)}
    settings = module.resolve_settings({
        k: workflow.sweeps[axes[k]][0] if k in axes else v for k, v in given.items()
    })
    return {
        **({"qualified_flags": True} if module.qualified_flags else {}),
        "manifest": module.manifest_sha256,
        "contract": _digest(contract),
        "entry": _digest([module.entry, file_digest(module.root / module.entry)]),
        "code": [_digest([rel, file_digest(module.root / rel)]) for rel in module.code],
        "settings": {k: _digest(v) for k, v in settings.items() if k not in axes},
        "axes": axes,
        "inputs": {k: {"type": p.type, "multiple": p.multiple, "optional": p.optional}
                   for k, p in module.inputs.items()},
        "outputs": {k: p.type for k, p in module.outputs.items()},
        "metrics": sorted(map(_metric, module.metrics)),
        "bindings": node.get("inputs", {}),
    }


def snapshot_workflow(path: str | Path | Workflow) -> dict[str, Any]:
    """Fingerprint a v1 workflow and only its declared files, without running it."""
    return _snapshot_workflow(path, _file)


def _snapshot_workflow(path: str | Path | Workflow, file_digest: Callable[[Path], str]) -> dict[str, Any]:
    """Reuse the queue planner's SHA-256 digests for large declared inputs."""
    try:
        file = path.path if isinstance(path, Workflow) else Path(path)
        if file.is_dir():
            file = file / "workflow.json"
        if not file.is_file() or file.is_symlink():
            raise ValueError("expected regular workflow file")
        workflow = path if isinstance(path, Workflow) else load_workflow(file)
        root = workflow.path.parent
        data = {
            "praxic_impact_snapshot": 1,
            "branches": workflow.branches,
            "inputs": {k: {"type": v["type"], "sha256": file_digest(root / v["path"]),
                           **({"contract": _digest(v["contract"])} if "contract" in v else {})}
                       for k, v in workflow.inputs.items()},
            "nodes": {name: _node(workflow, name, file_digest) for name in sorted(workflow.nodes)},
            "edges": sorted(workflow.edges, key=lambda edge: edge["to"]),
            "sweep_order": list(workflow.sweeps),
            "sweeps": {k: {"count": len(v), "sha256": _digest(v)} for k, v in workflow.sweeps.items()},
            "labels": {k: _digest(v) for k, v in workflow.labels.items()},
            "artifacts": workflow.artifacts,
            "metrics": {k: _metric_ref(v) for k, v in workflow.metrics.items()},
        }
        if workflow.comparison:
            data["comparison"] = _digest(workflow.comparison)
        data["id"] = _digest(data)
        _validate(data)
        return data
    except (OSError, ValueError, RuntimeError, TypeError, OverflowError, KeyError):
        # Workflow diagnostics can contain paths, source text and raw settings.
        raise ValueError("Cannot snapshot workflow. Check the v1 declarations and files.") from None


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("invalid snapshot")


def _match(value, pattern=_NAME):
    _require(type(value) is str and re.fullmatch(pattern, value) is not None)


def _fields(value, keys):
    _require(type(value) is dict and value.keys() == set(keys.split()))


def _names(value):
    _require(type(value) is dict)
    for name in value:
        _match(name)
    return value.items()


def _port(nodes, ref, section):
    _match(ref, rf"{_NAME}\.({_NAME}|@{_HASH})")
    source, key = ref.split(".")
    ports = nodes[source][section]
    _require(key in ports)


def _validate(data):
    fields = "praxic_impact_snapshot id branches inputs nodes edges sweeps sweep_order labels artifacts metrics"
    if "comparison" in data:
        _match(data["comparison"], _HASH)
        fields += " comparison"
    _fields(data, fields)
    _require(type(data["praxic_impact_snapshot"]) is int and data["praxic_impact_snapshot"] == 1)
    _require(data["id"] == _digest({k: v for k, v in data.items() if k != "id"}))
    for _, item in _names(data["inputs"]):
        if isinstance(item, dict) and "contract" in item:
            _fields(item, "type sha256 contract")
            _match(item["contract"], _HASH)
        else:
            _fields(item, "type sha256")
        _match(item["type"], _TYPE)
        _match(item["sha256"], _HASH)
    for _, item in _names(data["sweeps"]):
        _fields(item, "count sha256")
        _require(type(item["count"]) is int and item["count"] > 0)
        _match(item["sha256"], _HASH)
    axes = data["sweep_order"]
    _require(isinstance(axes, list) and len(axes) == len(data["sweeps"]) and set(axes) == set(data["sweeps"]))
    _require(type(data["branches"]) is int and
             data["branches"] == math.prod(v["count"] for v in data["sweeps"].values()))
    nodes = data["nodes"]
    _require(bool(nodes) and "inputs" not in nodes)
    graph = TopologicalSorter()
    edges = []
    used = set()
    for name, node in _names(nodes):
        graph.add(name)
        fields = "manifest contract entry code settings axes inputs outputs metrics bindings"
        qualified = isinstance(node, dict) and node.get("qualified_flags") is True
        _fields(node, fields + (" qualified_flags" if qualified else ""))
        for field in ("manifest", "contract", "entry"):
            _match(node[field], _HASH)
        _require(type(node["code"]) is list and type(node["metrics"]) is list)
        for digest in node["code"]:
            _match(digest, _HASH)
        for key in node["metrics"]:
            _match(key, rf"({_NAME}|@{_HASH})")
        _require(node["metrics"] == sorted(set(node["metrics"])) and bool(node["outputs"]))
        for _, kind in _names(node["outputs"]):
            _match(kind, _TYPE)
        for _, digest in _names(node["settings"]):
            _match(digest, _HASH)
        for _, axis in _names(node["axes"]):
            _match(axis)
            used.add(axis)
        flags = [key for field in ("settings", "axes", "inputs", "outputs") for key in node[field]]
        _require("info" not in flags and not node["settings"].keys() & node["axes"].keys())
        if not qualified:
            _require(len(flags) == len(set(flags)))
        bindings = node["bindings"]
        _require(type(bindings) is dict and bindings.keys() <= node["inputs"].keys())
        for key, port in _names(node["inputs"]):
            _fields(port, "type multiple optional")
            _match(port["type"], _TYPE)
            _require(type(port["multiple"]) is bool and type(port["optional"]) is bool)
            if key not in bindings:
                _require(port["optional"])
                continue
            refs = bindings[key]
            if type(refs) is list:
                _require(port["multiple"] and bool(refs))
            else:
                refs = [refs]
            for ref in refs:
                _match(ref, rf"{_NAME}\.{_NAME}")
                source, output = ref.split(".")
                if source == "inputs":
                    kind = data["inputs"][output]["type"]
                else:
                    graph.add(name, source)
                    kind = nodes[source]["outputs"][output]
                _require(compatible(kind, port["type"]))
                edges.append({"from": ref, "to": f"{name}.{key}", "type": kind, "accepts": port["type"]})
    graph.prepare()
    _require(data["edges"] == sorted(edges, key=lambda edge: edge["to"]))
    _require(used == data["sweeps"].keys())
    for _, digest in _names(data["labels"]):
        _match(digest, _HASH)
    _require(bool(data["artifacts"] or data["metrics"]))
    for section in _RESULTS:
        for _, ref in _names(data[section]):
            _port(nodes, ref, "outputs" if section == "artifacts" else "metrics")
    aliases = [key for section in ("labels", "sweeps", *_RESULTS) for key in data[section]]
    _require(len(set(aliases)) == len(aliases))


def _read(snapshot):
    try:
        if isinstance(snapshot, Mapping):
            data = dict(snapshot)
        else:
            file = Path(snapshot)
            _require(file.is_file())
            data = load_json(file.read_bytes())
        _validate(data)
        return data
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, AttributeError, OverflowError):
        raise ValueError("Invalid or unsupported workflow impact snapshot. Expected version 1.") from None


def _changed(before, after):
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def _axis_users(data):
    users = defaultdict(set)
    for name, node in data["nodes"].items():
        for setting, axis in node["axes"].items():
            users[axis].add((name, setting))
    return users


def compare_workflow(path: str | Path, snapshot: Mapping | str | Path, *,
                     workspace: str | Path | None = None, max_files: int | None = None) -> dict[str, Any]:
    """Compare both graphs, optionally tracing recorded evidence in a bounded workspace scan."""
    if max_files is not None and workspace is None:
        raise ValueError("A workspace is required to set the file limit.")
    old = _read(snapshot)
    new = snapshot_workflow(path)
    changes = {key: _changed(old[key], new[key]) for key in ("inputs", "sweeps", "labels", *_RESULTS)}
    if "comparison" in old or "comparison" in new:
        changes["comparison"] = old.get("comparison") != new.get("comparison")
    changes["axis_bindings"] = []
    # Truncation by branch count makes axis order observable even with equal choices.
    earlier = [k for k in old["sweep_order"] if k in new["sweeps"]]
    later = [k for k in new["sweep_order"] if k in old["sweeps"]]
    reordered = {a for a, b in zip(earlier, later) if a != b}
    changes["sweep_order"] = later if reordered else []
    old_users, new_users = _axis_users(old), _axis_users(new)
    direct = {}
    metadata = []
    children = defaultdict(set)
    consumers = defaultdict(set)
    for side in (old, new):
        for edge in side["edges"]:
            source, key = edge["from"].split(".")
            dest = edge["to"].split(".")[0]
            if source == "inputs":
                consumers[dest].add(key)
            else:
                children[source].add(dest)
    for name in sorted(old["nodes"].keys() | new["nodes"].keys()):
        before, after = old["nodes"].get(name), new["nodes"].get(name)
        if not before or not after:
            direct[name] = ["added" if after else "removed"]
            continue
        reasons = [key for key in ("entry", "code", "contract", "bindings") if before[key] != after[key]]
        if any(before[k] != after[k] for k in ("inputs", "outputs")) and "contract" not in reasons:
            reasons.append("contract")
        if before["manifest"] != after["manifest"]:
            metadata.append(name)
        reasons.extend("setting." + key for key in _changed(before["settings"], after["settings"]))
        reasons.extend("inputs." + key for key in changes["inputs"] if key in consumers[name])
        for key in sorted(before["axes"].keys() | after["axes"].keys()):
            previous = before["axes"].get(key)
            current = after["axes"].get(key)
            # Equal choices can still change which settings vary together.
            regrouped = previous != current and old_users.get(previous) != new_users.get(current)
            if regrouped or old["sweeps"].get(previous) != new["sweeps"].get(current):
                reasons.append("sweep." + key)
        if reordered.intersection(after["axes"].values()):
            reasons.append("sweep_order")
        if reasons:
            direct[name] = reasons
        if before["axes"] != after["axes"]:
            changes["axis_bindings"].append(name)
    changes["manifests"] = metadata
    affected = set(direct)
    pending = list(affected)
    while pending:
        for child in children[pending.pop()] - affected:
            affected.add(child)
            pending.append(child)
    impacted = {"nodes": sorted(affected)}
    unaffected = {"nodes": sorted(new["nodes"].keys() - affected)}
    for section in _RESULTS:
        aliases = set(changes[section])
        for side in (old, new):
            aliases.update(k for k, ref in side[section].items() if ref.split(".")[0] in affected)
        impacted[section] = sorted(aliases)
        unaffected[section] = sorted(new[section].keys() - aliases)
    report = {
        "praxic_impact": 1, "potential_only": True, "changed": old["id"] != new["id"],
        "original": old, "current": new, "changes": changes, "direct": direct,
        "downstream": sorted(affected - direct.keys()), "affected": impacted, "unaffected": unaffected,
    }
    if workspace is not None:
        from ._workspace_impact import trace
        from .workspace import _resolve_root, _scan_resolved

        root = _resolve_root(workspace)
        index = _scan_resolved(root) if max_files is None else _scan_resolved(root, max_files=max_files)
        report["workspace"] = trace(report, root, index)
    return report
