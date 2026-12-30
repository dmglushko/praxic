"""The graph as one HTML page that needs no server and no network."""

import json
from pathlib import Path

from .graph import TEMPLATE, Links

_PAGE = Path(__file__).with_name("view.html")
_LIMIT = 400


def model(study):
    """Nodes and edges for drawing, with what tracing follows for each output."""
    with study.looking():
        return _model(study)


def _model(study):
    rows = [study.data(n) for n in study.names()]
    states = study._reported_states([r["name"] for r in rows])
    nodes, edges, outputs = [], {}, {}
    for row in rows:
        maker, run = study.producer(row["name"]), study.run_of(row["name"])
        text = (study.contents(row, _LIMIT) or "") if row["content"] else ""
        if maker and row["kind"] == "file" and run and study.blobs.has(run["digest"]):
            text = _preview(study, run["digest"])
        nodes.append({
            "id": row["name"], "type": "data", "kind": row["kind"], "text": text,
            "about": row["about"], "root": maker is None, **states[row["name"]],
            **({"path": row["path"]} if row["path"] else {}),
            **({"kept": True} if row["kind"] == "file" and row["content"] else {}),
            **({"run": _run(study, row["name"], run)} if run else {}),
        })
    links = Links(study)
    for node in nodes:
        # A value that only its own step uses is shown on top of it. The step has the arrow.
        name, step = node["id"], links.step(node["id"])
        if step and not study.producer(name) and not study.is_part_of_step(name):
            node["root"] = False
            edges[step["chosen"], name] = "chose"
            outputs[name] = {"follows": [step["chosen"]], "uses": [step["chosen"]]}
    for op in study.operations():
        command = study.spec_of(op)["argv"] if op["kind"] == "execute" else None
        who = study.show(op["name"]).get("who")
        nodes.append({
            "id": op["name"], "type": "operation", "kind": op["kind"],
            "text": " ".join(command) if command else "", "label": op["does"].removeprefix(TEMPLATE),
            **({"who": who} if who else {}),
        })
        for name in op["outputs"].values():
            edges[op["name"], name] = "makes"
            entry = outputs[name] = {"follows": [], "uses": []}
            for edge in links.edges(name):
                used, followed = edge.input, edge.follows
                entry["follows"].append(followed)
                entry["uses"].append(followed if edge.ignored else used)
                if used == followed:
                    edges.setdefault((used, op["name"]), "used")
                else:  # replaced for at least one output
                    edges[used, op["name"]] = "skipped"
                    edges[followed, op["name"]] = "used"
            if "chosen" in op:
                entry["follows"].append(op["chosen"])
                edges.setdefault((op["chosen"], op["name"]), "chose")
    return {
        "nodes": nodes,
        "edges": [{"from": a, "to": b, "kind": k} for (a, b), k in edges.items()],
        "outputs": outputs,
    }


def _preview(study, key):
    with open(study.blobs.path(key), "rb") as source:
        try:
            return source.read(_LIMIT).decode()
        except UnicodeDecodeError:
            return ""


def _run(study, data, run):
    facts = run["facts"]
    shown = {k: facts[k] for k in ("host", "seconds", "cores", "who", "statement") if k in facts}
    differs = study._ignored_differences(data, run)
    if differs:
        shown["reused from"] = ", ".join(f"{d['input']} = {d['used']}" for d in differs)
    return shown


def page(study):
    data = json.dumps(model(study), ensure_ascii=False).replace("<", "\\u003c")
    title = study.root.name.replace("&", "&amp;").replace("<", "&lt;")
    return _PAGE.read_text().replace("__TITLE__", title).replace("__GRAPH__", data)
