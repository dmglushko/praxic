"""Project-local graph templates. Only capture writes a file, never a workflow."""

from copy import deepcopy
import hashlib
import json
import os
import re
from tempfile import NamedTemporaryFile

from ._evidence import load_json
from ._files import directory, read_file
from .modules import load_module, port_mismatch
from .workflow import _external_inputs, _object, _parse, _relative

_SECTIONS = ("inputs", "outputs", "settings", "metrics")
_ID = r"[a-z][a-z0-9_]{0,63}"
_LABEL = r"[A-Za-z0-9][A-Za-z0-9_ .+-]{0,63}(?<![ .])"
_LIMIT = 4 << 20


def _identifier(name):
    if not isinstance(name, str) or not re.fullmatch(_ID, name):
        raise ValueError(f"Use a lowercase letter followed by up to 63 lowercase letters, digits or underscores: {name!r}")
    return name


def _label(name):
    if not isinstance(name, str) or not re.fullmatch(_LABEL, name):
        raise ValueError("Use 1 to 64 characters, starting with a letter or digit. Spaces, +, ., - and _ are allowed.")
    return name


def _module(project, node, spec):
    _object(spec, node, "module", "settings", "inputs")
    return load_module(project.local(_relative(project.root, spec.get("module"), node)))


def _check(project, workflow):
    # A draft can have no report columns yet. Validate it without changing its results.
    nodes = _object(workflow.get("nodes"), "nodes")
    if nodes and workflow.get("artifacts", {}) == {} and workflow.get("metrics", {}) == {}:
        first = next(iter(nodes))
        output = next(iter(_module(project, first, nodes[first]).outputs))
        alias = "preview"
        i = 0
        while alias in workflow.get("labels", {}) or alias in workflow.get("sweeps", {}):
            i += 1
            alias = f"preview_{i}"
        workflow = {**workflow, "artifacts": {alias: f"{first}.{output}"}}
    return _parse(project.workflow, workflow)


def _sources(inputs, modules):
    result = {f"inputs.{key}": dict(type=spec["type"], contract=spec.get("contract"))
              for key, spec in inputs.items()}
    for name, module in modules.items():
        for key, port in module.outputs.items():
            result[f"{name}.{key}"] = dict(type=port.type, contract=port.contract)
    return result


def _interface(nodes, modules, sources, sweeps):
    inputs, outputs, settings, metrics = {}, {}, {}, {}
    used = set()
    for name, spec in nodes.items():
        module = modules[name]
        for key, binding in _object(spec.get("inputs", {}), "inputs").items():
            if key not in module.inputs:
                raise ValueError(f"Unknown input {name}.{key}")
            for ref in binding if isinstance(binding, list) else [binding]:
                if not isinstance(ref, str) or ref.count(".") != 1:
                    raise ValueError(f"Invalid source {ref!r}")
                if ref.split(".")[0] not in nodes:
                    source = _object(sources.get(ref), ref, "type", "contract")
                    if not isinstance(source.get("type"), str):
                        raise ValueError(f"Missing type for {ref!r}")
                    inputs.setdefault(ref, dict(type=source["type"], contract=source.get("contract"),
                                                targets=[]))["targets"].append(f"{name}.{key}")
        for key, port in module.outputs.items():
            outputs[f"{name}.{key}"] = dict(port.to_dict(), contract=port.contract, consumers=[], results=[])
        for key, metric in module.metrics.items():
            metrics[f"{name}.{key}"] = dict(**metric.to_dict(), results=[])
        values = _object(spec.get("settings", {}), "settings")
        for key, setting in module.settings.items():
            value = values.get(key, setting.default)
            if isinstance(value, dict):
                axis = value.get("sweep")
                if not isinstance(axis, str) or axis not in sweeps:
                    raise ValueError(f"Unknown sweep for {name}.{key}")
                used.add(axis)
            settings[f"{name}.{key}"] = dict(**setting.to_dict(), value=value)
    return dict(nodes=list(nodes), inputs=inputs, outputs=outputs, settings=settings, metrics=metrics,
                sweeps={k: v for k, v in sweeps.items() if k in used})


def _selection(project, workflow, names):
    if not isinstance(names, (list, tuple, set)) or not names or not all(isinstance(n, str) for n in names):
        raise ValueError("Select one or more module nodes")
    checked = _check(project, workflow)
    selected = set(names)
    nodes = {k: v for k, v in checked.nodes.items() if k in selected}
    if len(nodes) != len(names):
        raise ValueError("Choose distinct module nodes from this workflow")
    info = _interface(nodes, checked.modules, _sources(checked.inputs, checked.modules), checked.sweeps)
    for edge in checked.edges:
        if edge["from"] in info["outputs"] and edge["to"].split(".")[0] not in nodes:
            info["outputs"][edge["from"]]["consumers"].append(edge["to"])
    for section, group in (("artifacts", "outputs"), ("metrics", "metrics")):
        for alias, ref in workflow.get(section, {}).items():
            if ref in info[group]:
                info[group][ref]["results"].append(alias)
    return info, nodes, checked.modules


def selection(project, workflow, names):
    """Describe all boundary edges, report consumers and candidate public fields."""
    return _selection(project, workflow, names)[0]


def _public(info, public):
    _object(public, "public", *_SECTIONS)
    for group in _SECTIONS:
        fields = _object(public.get(group), group)
        seen = set()
        for ref in fields.values():
            if not isinstance(ref, str) or ref not in info[group] or ref in seen:
                raise ValueError(f"Unknown or repeated {group} reference {ref!r}")
            seen.add(ref)
    if not public["outputs"] and not public["metrics"]:
        raise ValueError("Expose at least one output or metric")


def _summary(doc, raw, path):
    return dict(operation=doc["operation"], name=doc["name"], path=path,
                nodes=list(doc["nodes"]), sha256=hashlib.sha256(raw).hexdigest())


def capture(project, workflow, names, operation, name, inputs, outputs, settings, metrics):
    """Save selected nodes with public-name to original-reference mappings."""
    path = f"composites/{_label(operation)}/{_label(name)}.json"
    info, nodes, modules = _selection(project, workflow, names)
    public = dict(inputs=inputs, outputs=outputs, settings=settings, metrics=metrics)
    _public(info, public)
    for spec in nodes.values():
        project.local(spec["module"])
    doc = dict(praxic_composite=1, operation=operation, name=name, nodes=nodes,
               manifests={k: modules[k].manifest_sha256 for k in nodes},
               sources={k: dict(type=v["type"], contract=v["contract"]) for k, v in info["inputs"].items()},
               sweeps=info["sweeps"], public=public)
    raw = (json.dumps(doc, allow_nan=False, indent=2) + "\n").encode()
    if len(raw) > _LIMIT:
        raise ValueError("Template exceeds 4 MiB")
    target = project.local(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Publish atomically and never replace another author's template.
    with NamedTemporaryFile(dir=target.parent) as temp:
        temp.write(raw)
        temp.flush()
        try:
            os.link(temp.name, target)
        except FileExistsError:
            raise ValueError(f"{path} already exists. Choose another implementation name.") from None
    return _summary(doc, raw, path)


def _read(project, path):
    if not isinstance(path, str) or not re.fullmatch(rf"composites/{_LABEL}/{_LABEL}\.json", path):
        raise ValueError("Choose a template in this project's composites folder")
    with directory(project.root) as root, read_file(root, path) as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError("Template exceeds 4 MiB")
    doc = _object(load_json(raw), path, "praxic_composite", "operation", "name", "nodes", "manifests",
                  "sources", "sweeps", "public")
    version = doc.get("praxic_composite")
    if (type(version) is not int or version != 1
            or path != f"composites/{_label(doc.get('operation'))}/{_label(doc.get('name'))}.json"
            or not _object(doc.get("nodes"), "nodes") or "inputs" in doc["nodes"]):
        raise ValueError("Invalid graph template or path")
    modules = {k: _module(project, k, spec) for k, spec in doc["nodes"].items()}
    if doc.get("manifests") != {k: m.manifest_sha256 for k, m in modules.items()}:
        raise ValueError("Module declaration changed. Review the graph and capture a new implementation.")
    if not isinstance(doc.get("sources"), dict):
        raise ValueError("Expected template sources")
    info = _interface(doc["nodes"], modules, doc["sources"], _object(doc.get("sweeps"), "sweeps"))
    if doc["sweeps"].keys() != info["sweeps"].keys() or doc["sources"].keys() != info["inputs"].keys():
        raise ValueError("Unexpected sweep or source in template")
    _public(info, doc.get("public"))
    return doc, _summary(doc, raw, path), modules, info


def list_templates(project, *, errors=None):
    """Only offer readable templates. An invalid sibling cannot hide other entries."""
    library = project.local("composites")
    templates = []
    for path in sorted(library.glob("*/*.json")):
        relative = path.relative_to(project.root).as_posix()
        try:
            templates.append(_read(project, relative)[1])
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError) as exc:
            if errors is not None:
                errors.append(f"{relative}: {exc}")
    return templates


def detail(project, workflow, path):
    """Discover compatible sources for each public input, including fan-out."""
    doc, result, modules, info = _read(project, path)
    available = _sources(_external_inputs(project.root, workflow),
                         {k: _module(project, k, v) for k, v in workflow["nodes"].items()})
    for group, fields in doc["public"].items():
        result[group] = {key: dict(**info[group][ref], ref=ref) for key, ref in fields.items()}
    for item in result["inputs"].values():
        targets = [modules[n].inputs[k] for n, k in (t.split(".") for t in item["targets"])]
        item["sources"] = [ref for ref, port in available.items()
                           if all(port_mismatch(port, target) is None for target in targets)]
    result["fixed_inputs"] = {ref: v for ref, v in info["inputs"].items()
                              if ref not in doc["public"]["inputs"].values()}
    result["fixed_settings"] = {ref: v for ref, v in info["settings"].items()
                                if ref not in doc["public"]["settings"].values()}
    result["sweeps"] = info["sweeps"]
    result["modules"] = {k: spec["module"] for k, spec in doc["nodes"].items()}
    return result


def expand(project, workflow, path, prefix, sources, settings, *, sha256=None):
    """Append flat v1 nodes to a copy, leaving result selection to the caller."""
    doc, summary, _, info = _read(project, path)
    if sha256 is not None and sha256 != summary["sha256"]:
        raise ValueError("Template changed. Reopen the library.")
    public = doc["public"]
    if _object(sources, "sources").keys() != public["inputs"].keys():
        raise ValueError("Bind every public input exactly once")
    if _object(settings, "settings").keys() - public["settings"].keys():
        raise ValueError("Only public settings can be changed")
    result = deepcopy(workflow)
    nodes = result["nodes"]
    _identifier(prefix)
    names = {node: _identifier(f"{prefix}_{node}") for node in doc["nodes"]}
    if conflict := nodes.keys() & set(names.values()):
        raise ValueError(f"Stage already exists: {sorted(conflict)}. Choose another prefix.")
    bound = {ref: sources[key] for key, ref in public["inputs"].items()}
    for ref in info["inputs"]:
        source = bound.setdefault(ref, ref)
        if not isinstance(source, str) or source.split(".")[0] in names.values():
            raise ValueError(f"Choose an existing workflow source for {ref}")

    def remap(ref):
        if ref in bound:
            return bound[ref]
        node, key = ref.split(".")
        return f"{names[node]}.{key}"

    overridden = {public["settings"][key] for key in settings}
    retained = {v["value"]["sweep"] for ref, v in info["settings"].items()
                if ref not in overridden and isinstance(v["value"], dict)}
    for key, value in settings.items():
        node, field = public["settings"][key].split(".")
        if isinstance(value, dict) and (not isinstance(value.get("sweep"), str)
                                        or value["sweep"] not in workflow.get("sweeps", {})):
            raise ValueError(f"Choose an existing workflow sweep for {key}")
        doc["nodes"][node].setdefault("settings", {})[field] = deepcopy(value)
    for node, spec in doc["nodes"].items():
        for key, binding in spec.get("inputs", {}).items():
            spec["inputs"][key] = [remap(r) for r in binding] if isinstance(binding, list) else remap(binding)
        nodes[names[node]] = spec
    for axis, values in info["sweeps"].items():
        if axis in retained:
            existing = result.setdefault("sweeps", {}).setdefault(axis, values)
            if json.dumps(existing) != json.dumps(values):
                raise ValueError(f"Sweep {axis!r} has different choices in this workflow")
    _check(project, result)
    mapping = {group: {k: remap(v) for k, v in public[group].items()} for group in ("outputs", "metrics", "settings")}
    return dict(workflow=result, nodes=names, **mapping)


def request(project, action, body):
    if action == "composites-list":
        errors = []
        return {"templates": list_templates(project, errors=errors), "errors": errors}
    if action == "composites-selection":
        return selection(project, body["workflow"], body["names"])
    if action == "composites-capture":
        return capture(project, body["workflow"], body["names"], body["operation"], body["name"],
                       *(body[k] for k in _SECTIONS))
    if action == "composites-detail":
        return detail(project, body["workflow"], body["path"])
    if action == "composites-expand":
        return expand(project, body["workflow"], body["path"], body["prefix"], body["sources"],
                      body.get("settings", {}), sha256=body.get("sha256"))
    raise ValueError("Unknown composite action")
