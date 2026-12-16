"""Version 1 declarative graphs of researcher modules. See docs/workflows.md."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Any

from ._evidence import WORKFLOW_DRIFT, is_number, load_json
from .cache import Cache
from .config import Settings
from .driver import Compare, RunContext, run_experiment
from .modules import Module, Port, _declared_artifact, _validate_contract, load_module, port_mismatch
from .plan_preview import build_plan, observe_stage_calls
from .report import ExperimentReport

__all__ = ["Workflow", "WorkflowError", "load_workflow", "validate_workflow", "plan_workflow", "run_workflow"]


class WorkflowError(ValueError):
    """Invalid workflow or missing declared result."""


def _object(value: Any, where: str, *fields: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WorkflowError(f"{where} must be an object")
    for key in value:
        if fields and key not in fields:
            raise WorkflowError(f"{where}: unknown field {key!r}")
        if not re.fullmatch("[a-z][a-z0-9_]{0,63}", key):
            raise WorkflowError(f"{where}: invalid name {key!r}")
    return value


def _relative(root: Path, value: Any, where: str) -> Path:
    if (not isinstance(value, str) or not value or "\\" in value or ":" in value
            or Path(value).is_absolute() or ".." in Path(value).parts):
        raise WorkflowError(f"{where}: expected a relative path inside the workflow directory")
    path = root / value
    if not path.resolve().is_relative_to(root):
        raise WorkflowError(f"{where}: path escapes workflow directory")
    return path


def _module_file(root: Path, file: Path) -> Path:
    # A linked definition resolves sources from its grandparent. Never let a graph
    # inside a modules/ folder reach files above its own project.
    if file.name.endswith(".module.json") and not file.is_dir() and file.parent != root / "modules":
        raise WorkflowError("linked definitions must be in the workflow's modules/ directory")
    return file


def _source(ref: Any, modules: dict[str, Module], *, metric: bool = False) -> tuple[str, str]:
    kind = "metric" if metric else "output"
    if not isinstance(ref, str) or ref.count(".") != 1:
        raise WorkflowError(f"expected node.{kind}, got {ref!r}")
    node, key = ref.split(".")
    if node not in modules:
        raise WorkflowError(f"unknown node {node!r} in {ref!r}")
    if key not in (modules[node].metrics if metric else modules[node].outputs):
        raise WorkflowError(f"unknown {kind} {ref!r}")
    return node, key


def _connection(ref, dest, port, modules, inputs):
    if isinstance(ref, str) and ref.startswith("inputs."):
        source = ref.removeprefix("inputs.")
        if source not in inputs:
            raise WorkflowError(f"{dest}: unknown external input {ref!r}")
        origin = inputs[source]
        kind = origin["type"]
    else:
        node, output = _source(ref, modules)
        origin = modules[node].outputs[output]
        kind = origin.type
    reason = port_mismatch(origin, port)
    if reason:
        raise WorkflowError(f"{ref} ({kind}) cannot feed {dest} ({port.type}): {reason}")
    return {"from": ref, "to": dest, "type": kind, "accepts": port.type}


def _connections(name, module, bindings, modules, inputs):
    for key in bindings.keys() - module.inputs.keys():
        raise WorkflowError(f"{name}: unknown input {key!r}")
    for key, port in module.inputs.items():
        dest = f"{name}.{key}"
        if key not in bindings:
            if port.optional:
                continue
            raise WorkflowError(f"missing required input {dest}")
        refs = bindings[key]
        if isinstance(refs, list):
            if not port.multiple or not refs:
                raise WorkflowError(f"{dest}: expected {'a nonempty list' if port.multiple else 'one file'}")
        else:
            refs = [refs]
        for ref in refs:
            yield _connection(ref, dest, port, modules, inputs)


@dataclass(frozen=True)
class Workflow:
    """A checked graph, callable as a run_experiment pipeline."""

    path: Path
    inputs: dict[str, dict[str, Any]]
    modules: dict[str, Module]
    nodes: dict[str, dict[str, Any]]
    order: tuple[str, ...]
    edges: list[dict[str, str]]
    sweeps: dict[str, list[Any]]
    labels: dict[str, Any]
    artifacts: dict[str, str]
    metrics: dict[str, str]
    comparison: dict[str, Any] | None = None

    @property
    def branches(self) -> int:
        return math.prod(map(len, self.sweeps.values()))

    def __call__(self, run: RunContext) -> dict[str, Any]:
        choices = {k: run.compare(k, values) for k, values in self.sweeps.items()}
        files = {}
        for key, spec in self.inputs.items():
            raw = run.raw_file(self.path.parent / spec["path"], name=key)
            port = Port(key, spec["type"], contract=spec.get("contract"))
            files[f"inputs.{key}"] = _declared_artifact(raw, port)
        info = {}
        for name in self.order:
            node = self.nodes[name]
            bindings = {k: [files[r] for r in ref] if isinstance(ref, list) else files[ref]
                        for k, ref in node.get("inputs", {}).items()}
            settings = {k: choices[v["sweep"]] if isinstance(v, dict) else v
                        for k, v in node.get("settings", {}).items()}
            outputs = self.modules[name].run(run, name=name, inputs=bindings, settings=settings)
            files.update({f"{name}.{k}": v for k, v in outputs.items()})
            if not run.dry_run and self.modules[name].metrics:
                info[name] = next(iter(outputs.values())).info or {}
        result = {**self.labels, **choices, **{k: files[v] for k, v in self.artifacts.items()}}
        if not run.dry_run:
            for alias, ref in self.metrics.items():
                node, key = ref.split(".")
                value = info[node].get(key)
                if not is_number(value):
                    raise WorkflowError(f"{ref}: expected a finite numeric metric, got {value!r}")
                result[alias] = value
        return result


def _external_inputs(root: Path, data: dict) -> dict:
    inputs = _object(data.get("inputs", {}), "inputs")
    for name, spec in inputs.items():
        _object(spec, f"inputs.{name}", "path", "type", "contract")
        if "contract" in spec:
            _validate_contract(spec["contract"], f"inputs.{name}")
        kind = spec.get("type")
        if not isinstance(kind, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_.+-]*(/[a-z0-9][a-z0-9_.+-]*)*", kind):
            raise WorkflowError(f"inputs.{name}: invalid type {kind!r}")
        file = _relative(root, spec.get("path"), name)
        if not file.is_file():
            raise WorkflowError(f"inputs.{name}: missing file {file}")
    return inputs


def _check_sweep(key: str, values: Any) -> None:
    if not isinstance(values, list) or any(type(v) not in (int, float, str, bool) for v in values):
        raise WorkflowError(f"sweeps.{key}: expected a list of scalar choices")
    Compare(values, name=key)


def _parse(path: Path, data: Any, *, prepared: dict[str, Module] | None = None) -> Workflow:
    data = _object(data, "workflow", "praxic_workflow",
                   "inputs", "nodes", "sweeps", "labels", "artifacts", "metrics", "comparison")
    version = data.get("praxic_workflow")
    if type(version) is not int or version != 1:
        raise WorkflowError("expected praxic_workflow version 1")
    inputs = _external_inputs(path.parent, data)
    nodes = _object(data.get("nodes"), "nodes")
    if not nodes or "inputs" in nodes:
        raise WorkflowError("provide at least one node; 'inputs' is reserved")
    modules = {}
    loaded = {}
    for name, node in nodes.items():
        _object(node, name, "module", "inputs", "settings")
        file = _module_file(path.parent, _relative(path.parent, node.get("module"), name))
        if prepared is not None:
            modules[name] = prepared[name]
        else:
            if file not in loaded:
                loaded[file] = load_module(file)
            modules[name] = loaded[file]

    sweeps = _object(data.get("sweeps", {}), "sweeps")
    for key, values in sweeps.items():
        _check_sweep(key, values)

    graph = TopologicalSorter()
    edges = []
    used = set()
    for name, module in modules.items():
        graph.add(name)
        bindings = _object(nodes[name].get("inputs", {}), f"{name}.inputs")
        for edge in _connections(name, module, bindings, modules, inputs):
            edges.append(edge)
            source = edge["from"].split(".")[0]
            if source != "inputs":
                graph.add(name, source)
        settings = _object(nodes[name].get("settings", {}), f"{name}.settings")
        sample = dict(settings)
        for key, value in settings.items():
            if isinstance(value, dict):
                _object(value, f"{name}.{key}", "sweep")
                axis = value.get("sweep")
                if not isinstance(axis, str) or axis not in sweeps:
                    raise WorkflowError(f"{name}.{key}: unknown sweep {axis!r}")
                if key not in module.settings:
                    raise WorkflowError(f"{name}: unknown setting {key!r}")
                for choice in sweeps[axis]:
                    module.settings[key].check(choice)
                used.add(axis)
                sample[key] = sweeps[axis][0]
        module.resolve_settings(sample)
    if unused := sweeps.keys() - used:
        raise WorkflowError(f"unused sweeps: {sorted(unused)}")
    try:
        order = tuple(graph.static_order())
    except CycleError as exc:
        raise WorkflowError("cycle: " + " -> ".join(exc.args[1])) from None

    labels = _object(data.get("labels", {}), "labels")
    artifacts = _object(data.get("artifacts", {}), "artifacts")
    metrics = _object(data.get("metrics", {}), "metrics")
    if not artifacts and not metrics:
        raise WorkflowError("select at least one artifact or metric")
    names = set(sweeps)
    for section in (labels, artifacts, metrics):
        for alias, value in section.items():
            if alias in names:
                raise WorkflowError(f"duplicate result name {alias!r}")
            names.add(alias)
            if section is labels:
                if type(value) not in (int, float, str, bool):
                    raise WorkflowError(f"labels.{alias}: expected a scalar")
            else:
                _source(value, modules, metric=section is metrics)
    workflow = Workflow(path, inputs, modules, nodes, order, edges, sweeps, labels, artifacts, metrics,
                        data.get("comparison"))
    if "comparison" in data:
        from .workflow_comparison import validate_pair
        validate_pair(workflow, data["comparison"])
    return workflow


def load_workflow(path: str | Path) -> Workflow:
    """Read workflow.json or its directory without importing or executing module code."""
    try:
        file = Path(path).resolve()
        if file.is_dir():
            file = file / "workflow.json"
        return _parse(file, load_json(file.read_text(encoding="utf-8")))
    except (OSError, ValueError, OverflowError, RecursionError, RuntimeError) as exc:
        raise WorkflowError(f"{path}: {exc}") from exc


def validate_workflow(path: str | Path) -> list[str]:
    """Return an empty list on success, otherwise a diagnostic."""
    try:
        load_workflow(path)
    except WorkflowError as exc:
        return [str(exc)]
    return []


def _validate_selection(workflow: Workflow, select: Mapping[str, str] | None) -> dict[str, str]:
    if select is None:
        return {}
    if not isinstance(select, Mapping):
        raise WorkflowError("select must map sweep names to choice labels")
    selection = {}
    for axis, label in select.items():
        if not isinstance(axis, str) or axis not in workflow.sweeps:
            raise WorkflowError(f"select: unknown sweep {axis!r}")
        labels = Compare(workflow.sweeps[axis], name=axis).labels
        if not isinstance(label, str) or label not in labels:
            raise WorkflowError(f"select: invalid label {label!r} for {axis!r}, expected one of {labels!r}")
        selection[axis] = label
    return selection


def plan_workflow(path: str | Path | Workflow, *, probe_cache: bool = False,
                  cache: Cache | None = None, settings: Settings | None = None,
                  select: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Describe the graph without expanding sweeps. Optionally probe Python stages."""
    w = path if isinstance(path, Workflow) else load_workflow(path)
    selection = _validate_selection(w, select)
    plan = {
        "praxic_workflow": 1, "order": list(w.order), "edges": w.edges, "inputs": w.inputs,
        "branches": w.branches, "sweeps": w.sweeps, "labels": w.labels,
        "artifacts": w.artifacts, "metrics": w.metrics,
        "nodes": {n: {**w.nodes[n], "version": w.modules[n].version,
                      "resources": w.modules[n].resources} for n in w.order},
    }
    if w.comparison:
        plan["comparison"] = w.comparison
    if selection:
        plan.update(selection=selection, total_branches=w.branches,
                    branches=math.prod(len(values) for axis, values in w.sweeps.items() if axis not in selection))
    if probe_cache:
        if any(m.runtime != "python" for m in w.modules.values()):
            raise WorkflowError("cache probing is limited to Python modules to avoid executable dependency scans")
        if cache is None:
            cache = settings.open_cache() if settings else Cache()
        options = settings.experiment_options() if settings else {}
        options.pop("lazy", None)
        with observe_stage_calls() as calls:
            report = run_experiment(w, cache=cache, select=selection, dry_run=True, probe_cache=True, **options)
        plan["cache"] = build_plan(report, cache=cache, calls=calls)
    return plan


def run_workflow(path: str | Path | Workflow, *, out: str | Path | None = None,
                 cache: Cache | None = None, cores: int | None = None, require_cached: bool = False,
                 settings: Settings | None = None, record_impact: bool = False,
                 select: Mapping[str, str] | None = None, expected_snapshot: str | None = None,
                 cache_dir: str | Path | None = None, keep_modules: bool = False) -> ExperimentReport:
    """Execute trusted modules, saving selected branches as partial runs when requested.

    keep_modules saves standalone packs of planned linked modules alongside the report.
    expected_snapshot requires the reviewed impact ID and enables impact recording.
    Pass cache_dir instead of an open cache to defer cache creation until admission.
    """
    if keep_modules and out is None:
        raise WorkflowError("keep_modules requires an output directory (out)")
    if cache is not None and cache_dir is not None:
        raise WorkflowError("Specify either cache or cache_dir")
    if expected_snapshot is not None:
        if type(expected_snapshot) is not str or not re.fullmatch(r"[0-9a-f]{64}", expected_snapshot):
            raise WorkflowError("Expected snapshot ID must be 64 lowercase hexadecimal characters")
        record_impact = True
        # A loaded graph can predate edits to workflow.json. Dict equality ignores axis order.
        w = load_workflow(path.path if isinstance(path, Workflow) else path)
        if isinstance(path, Workflow):
            # Private staging directories differ on every load. Compare their contents below.
            original = replace(path, modules={
                n: replace(m, root=w.modules[n].root) if m._snapshot and n in w.modules else m
                for n, m in path.modules.items()
            })
            if original != w or list(path.sweeps) != list(w.sweeps):
                raise WorkflowError("Loaded workflow changed on disk. Review the current snapshot before running.")
    else:
        w = path if isinstance(path, Workflow) else load_workflow(path)
    selection = _validate_selection(w, select)
    options = settings.experiment_options() if settings else {}
    if record_impact:
        from .impact import snapshot_workflow
        before = snapshot_workflow(w)
        if expected_snapshot is not None and before["id"] != expected_snapshot:
            raise WorkflowError("Workflow snapshot changed. Review the current snapshot before running.")
    budget = settings.cores(cores) if settings else (1 if cores is None else cores)
    if cache is None:
        if settings:
            cache = settings.open_cache(cache_dir, existing=require_cached)
        elif cache_dir is not None:
            cache = Cache(cache_dir)
    if settings and settings.get("machine.max_cores") is not None:
        options["_enforce_cores"] = True
    if require_cached:
        options["cache_mode"] = "use"
    packs = nullcontext()
    if keep_modules:
        from .linked import keep_linked_modules
        packs = keep_linked_modules(w.modules, Path(out))
    with packs:
        report = run_experiment(w, cache=cache, cores=budget, select=selection, require_cached=require_cached, **options)
        report.comparison = w.comparison
        bundle = settings.get("cache.bundle", "outputs") if settings else "outputs"
        if settings and cache is not None:
            report.configuration = settings.experiment_record(
                options, cores=budget, bundle=bundle, verify_hashes=cache.verify_hashes)
        if record_impact:
            try:
                stable = snapshot_workflow(w.path) == before
            except ValueError:
                stable = False
            if stable:
                report.workflow_evidence = {"status": "stable", "snapshot_id": before["id"]}
            else:
                report.workflow_evidence = {"status": "changed"}
                # Older consumers also reject these branches. Keep their recorded
                # measurements and results for diagnostics, including in the CSV.
                report.branches = [
                    replace(b, error=WORKFLOW_DRIFT + (f" {b.error}" if b.error else "")) for b in report.branches
                ]
        if out is not None:
            report.save(out, allow_partial=bool(selection), bundle="link" if bundle == "link" else "link_or_copy",
                        include="stages" if bundle == "stages" else "outputs")
            if record_impact and stable:
                with (Path(out) / "workflow-snapshot.json").open("x", encoding="utf-8") as file:
                    file.write(json.dumps(before, indent=2, allow_nan=False) + "\n")
    return report
