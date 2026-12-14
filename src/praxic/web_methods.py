"""Non-executing Studio edits and paired results for the Experiment view."""

from copy import deepcopy
from dataclasses import asdict
import hashlib
from pathlib import Path

from ._evidence import check_saved_report, coverage_flags, is_number, load_json, workflow_issue
from .impact import _digest, _metric_ref, _read
from .modules import load_module
from .workflow_comparison import boundary
from .web_composites import selection
from .web_modules import _inside
from .web_workflow import operation
from .workflow import _parse
from .workspace import scan_workspace


def _describe(project, path):
    module = load_module(_inside(project, path))
    return dict(name=module.name, path=module.root.relative_to(project.root).as_posix(),
                label=module.label, operation=operation(module), description=module.description,
                inputs={k: v.to_dict() for k, v in module.inputs.items()},
                outputs={k: v.to_dict() for k, v in module.outputs.items()},
                settings={k: asdict(v) for k, v in module.settings.items()},
                metrics={k: v.to_dict() for k, v in module.metrics.items()})


def _catalog(project):
    index = scan_workspace(project.root)
    methods, errors = [], []
    for item in index["items"]:
        path = item["path"]
        if item["kind"] == "module" and Path(path).name == "module.json":
            try:
                methods.append(_describe(project, path))
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
    return dict(methods=methods, truncated=index["truncated"], errors=errors)


def _unused(stem, taken):
    candidate = stem
    suffix = 2
    while candidate in taken:
        candidate = f"{stem}_{suffix}"
        suffix += 1
    return candidate


def _compare(project, body):
    w = deepcopy(body["workflow"])
    if "comparison" in w:
        raise ValueError("This graph already has a comparison. Remove its rule first.")
    check = _describe(project, body["checker"])
    if body["metric"] not in check["metrics"] or body["port"] not in check["inputs"]:
        raise ValueError("Choose a checker with a result input and a numerical metric.")
    paths = body["paths"]
    if not isinstance(paths, list) or len(paths) != 2:
        raise ValueError("Choose two paths.")
    shared = boundary(w["nodes"], paths[0]["stages"], paths[0]["result"])
    taken = {k for section in ("labels", "sweeps", "artifacts", "metrics") for k in w.get(section, {})}
    pair = {k: body[k] for k in ("operation", "port", "metric", "relation", "threshold")}
    pair.update(inputs=sorted(shared), paths=[])
    for tag, path in zip(("a", "b"), paths):
        name = _unused(f"check_{tag}", w["nodes"])
        alias = _unused(f"score_{tag}", taken)
        taken.add(alias)
        inputs = {**body["references"], body["port"]: path["result"]}
        w["nodes"][name] = dict(module=check["path"], inputs=inputs, settings=body["settings"])
        w.setdefault("metrics", {})[alias] = f"{name}.{body['metric']}"
        if body.get("retain") is True and path["result"] not in w.get("artifacts", {}).values():
            output = _unused(f"result_{tag}", taken)
            w.setdefault("artifacts", {})[output] = path["result"]
            taken.add(output)
        pair["paths"].append(dict(stages=path["stages"], result=path["result"], check=name, score=alias))
    w["comparison"] = pair
    _parse(project.workflow, w)
    return {"workflow": w}


def _replace(project, body):
    """Replace a complete connected path, including every downstream binding."""
    w, old, new = deepcopy(body["workflow"]), body["old"], body["new"]
    if set(old["stages"]) & set(new["stages"]):
        raise ValueError("Choose disjoint paths.")
    before, after = [selection(project, w, p["stages"]) for p in (old, new)]
    for p in (old, new):
        boundary(w["nodes"], p["stages"], p["result"])
    if before["inputs"].keys() != after["inputs"].keys():
        raise ValueError("Replacement must use the same input sources. Include conversions in your selection.")
    source, target = old["result"], new["result"]
    original = before["outputs"][source]
    replacement = after["outputs"][target]
    if any(original[key] != replacement[key] for key in ("type", "contract")):
        raise ValueError("Replacement needs the same output type and contract. Add a conversion stage.")
    if (any(v["results"] for v in before["metrics"].values())
            or any(ref != source and (v["consumers"] or v["results"]) for ref, v in before["outputs"].items())):
        raise ValueError("This selection has other public outputs or metrics. Move their consumers or change "
                         "the reported results before replacing it.")
    for name in old["stages"]:
        del w["nodes"][name]

    def remap(ref):
        return target if ref == source else ref

    for spec in w["nodes"].values():
        for key, binding in spec.get("inputs", {}).items():
            spec["inputs"][key] = list(map(remap, binding)) if isinstance(binding, list) else remap(binding)
    for alias, ref in w.get("artifacts", {}).items():
        w["artifacts"][alias] = remap(ref)
    if "comparison" in w:
        for path in w["comparison"]["paths"]:
            if set(path["stages"]) == set(old["stages"]) and path["result"] == source:
                path.update(result=target, stages=new["stages"])
    # The parser also rejects lost sweep bindings and a changed comparison scope.
    _parse(project.workflow, w)
    return {"workflow": w}


def _scorecard(project, body):
    """Read the recorded pair without consulting today's settings or today's modules."""
    directory = project.reports()[body["name"]].parent
    report_path = project.local(directory / "report.json")
    raw = report_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != body.get("sha256"):
        raise ValueError("Report changed. Reopen Review.")
    data = load_json(raw)
    if "comparison" not in data:
        return {}
    check_saved_report(data, report_path)
    if workflow_issue(data) or data["dry_run"]:
        raise ValueError("No stable comparison. Check the recorded files.")
    pair = data["comparison"]
    snapshot = _read(project.local(directory / "workflow-snapshot.json"))
    if (snapshot["id"] != data.get("workflow_evidence", {}).get("snapshot_id")
            or snapshot.get("comparison") != _digest(pair)):
        raise ValueError("This run has no matching comparison snapshot.")
    branch = next((b for b in data["branches"] if b["index"] == body["branch"]), None)
    if branch is None:
        raise ValueError("The selected branch is missing from this report.")
    if branch["error"]:
        raise ValueError(f"Branch failed: {branch['error']}")
    traces = {s["stage"]: s for s in branch["stages"]}
    if len(traces) != len(branch["stages"]) or traces.keys() != snapshot["nodes"].keys():
        raise ValueError("Stage coverage differs from the snapshot.")
    scores = []
    for path in pair["paths"]:
        value = branch["outputs"][path["score"]]
        check = traces[path["check"]]
        ref = _metric_ref(f"{path['check']}.{pair['metric']}")
        if (not is_number(value) or check["info"].get(pair["metric"]) != value
                or snapshot["metrics"][path["score"]] != ref):
            raise ValueError("The recorded check and reported metric disagree.")
        passed = value <= pair["threshold"] if pair["relation"] == "<=" else value >= pair["threshold"]
        stages = [name for name in traces if name in path["stages"]]
        scores.append(dict(result=path["result"], stages=stages, value=value, passed=passed,
                           check=path["check"]))
    fields = ("settings", "status", "wall_time_s", "request_key", "content_ids")
    return dict(pair=pair, scores=scores, snapshot=snapshot["id"], partial=bool(coverage_flags(data)),
                stages={name: {k: s[k] for k in fields} for name, s in traces.items()})


def request(project, action, body):
    if action == "methods-catalog":
        return _catalog(project)
    if action == "methods-describe":
        return _describe(project, body["path"])
    if action == "methods-compare":
        return _compare(project, body)
    if action == "methods-replace":
        return _replace(project, body)
    if action == "methods-scorecard":
        return _scorecard(project, body)
    raise ValueError("Unknown method action")
