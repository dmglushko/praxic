"""Checked editing, job previews and evidence actions for web Studio."""
from dataclasses import asdict
import hashlib

from ._evidence import load_json, workflow_issue
from .modules import MANIFEST
from .approvals import prepare_approval, preview_approval
from .authoring import WorkflowDraft
from .citations import cite_result
from .impact import compare_workflow, snapshot_workflow
from .visual_review import write_review_html
from .workflow import plan_workflow


def operation(module):
    value = load_json((module.root / MANIFEST).read_bytes()).get("x-operation")
    return value if isinstance(value, str) else ""


def describe(draft):
    return {
        node: dict(description=m.description, label=m.label, operation=operation(m),
                   sources={key: draft.sources(node, key) for key in m.inputs},
                   ports={key: port.to_dict() for key, port in m.inputs.items()},
                   output_ports={key: port.to_dict() for key, port in m.outputs.items()},
                   settings={key: asdict(value) for key, value in m.settings.items()},
                   metrics=list(m.metrics), outputs=list(m.outputs))
        for node, m in draft.modules.items()
    }


def edit(project, body):
    """Rebuild the in-memory graph through the same authoring API as Python."""
    draft = WorkflowDraft(project.root)
    draft.path = project.workflow
    data = body["workflow"]
    for name, spec in data.get("inputs", {}).items():
        draft.add_input(name, spec["path"], spec["type"], contract=spec.get("contract"))
    for name, spec in data["nodes"].items():
        draft.add_node(name, spec["module"])
    for node, spec in data["nodes"].items():
        for key, source in spec.get("inputs", {}).items():
            draft.bind(node, key, source)
        for key, value in spec.get("settings", {}).items():
            if isinstance(value, dict):
                axis = value["sweep"]
                choices = None if axis in draft.data.get("sweeps", {}) else data["sweeps"][axis]
                draft.set_sweep(node, key, axis, choices)
            else:
                draft.set_setting(node, key, value)
    for name, value in data.get("labels", {}).items():
        draft.set_label(name, value)
    for section in ("metrics", "artifacts"):
        for name, ref in data.get(section, {}).items():
            draft.select(section, name, ref)
    # Axis order determines branch numbers. Editing a node must not reorder axes.
    if "sweeps" in draft.data:
        axes = draft.data["sweeps"]
        draft.data["sweeps"] = {name: axes[name] for name in data["sweeps"] if name in axes}
    if "comparison" in data:
        draft.data["comparison"] = data["comparison"]
    return {"workflow": draft.data, "modules": describe(draft)}


def point(project, report, index):
    snapshot = snapshot_workflow(project.workflow)
    if workflow_issue(report) or report.get("workflow_evidence", {}).get("snapshot_id") != snapshot["id"]:
        raise ValueError("Missing or changed workflow snapshot. Check changes before rerunning.")
    choices = next(b["choices"] for b in report["branches"] if b["index"] == index)
    axes = WorkflowDraft.open(project.workflow).data.get("sweeps", {})
    if not axes or set(choices) != set(axes):
        raise ValueError("This branch does not specify every sweep.")
    position = 0
    for name, values in axes.items():
        position = position * len(values) + list(map(str, values)).index(choices[name])
    if position != index:
        raise ValueError("Recorded branch and choices disagree.")
    return {"select": choices, "expect-snapshot": snapshot["id"]}


def request(project, action, body):
    if action.startswith("flow-library-"):
        from .starter_library import add_starter, list_starters, show_starter
        from .starters import create_project
        library = project.local(body["library"])
        if action == "flow-library-list":
            return {"starters": list_starters(library)}
        name, digest = body["starter"], body["pin"]
        if action == "flow-library-add":
            return add_starter(library, name, project.local(body["archive"]), sha256=digest)
        if action == "flow-library-show":
            return show_starter(library, name, sha256=digest)
        if action == "flow-library-create":
            return create_project(project.local(body["out"]), library=library, starter=name, sha256=digest)
        raise ValueError("Unknown starter library action")
    if action == "flow-edit":
        return edit(project, body)
    if action == "flow-plan":
        draft = WorkflowDraft(project.root)
        draft.path = project.workflow
        draft.data = body["workflow"]
        return plan_workflow(draft.validate())
    if action == "flow-preview":
        return preview_approval(project.workflow)
    if action == "flow-prepare":
        if not body.get("inventory"):
            raise ValueError("Preview the job first")
        return prepare_approval(project.workflow, out=project.local(body["out"]), name=body["name"],
                                expected_inventory=body["inventory"], include_inputs=body["inputs"],
                                cores=int(body["cores"]), timeout=float(body["timeout"]),
                                max_plans=int(body["plans"]), max_runs=int(body["runs"]),
                                max_new_stage_executions=int(body["budget"]))
    if action == "flow-compare":
        return compare_workflow(project.workflow, project.local(body["snapshot"]))
    run = project.reports()[body["name"]].parent
    raw = project.local(run / "report.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != body.get("sha256"):
        raise ValueError("Report changed. Reopen Review.")
    if action == "flow-cite":
        return cite_result(run, branch=int(body["branch"]), output=body["output"])
    if action == "flow-point":
        return point(project, load_json(raw), int(body["branch"]))
    if action == "flow-plot":
        from .figures import plot_results
        return plot_results(run, project.local(body["out"]), x=body["x"], y=body["y"],
                            series=body.get("series") or None, style=body["style"],
                            x_scale=body["x_scale"], y_scale=body["y_scale"],
                            expected_report=body["sha256"])
    if action == "flow-html":
        return write_review_html(run, project.local(body["protocol"]), project.local(body["out"]))
    raise ValueError("Unknown workflow operation")
