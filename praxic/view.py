"""The graph as one HTML page that needs no server and no network."""

import json
from pathlib import Path

from .links import Links

_PAGE = Path(__file__).with_name("view.html")
_LIMIT = 400


def model(study):
    """Nodes and edges for drawing, with what tracing follows for each output."""
    rows = study._all("SELECT * FROM data ORDER BY id")
    names = {r["id"]: r["name"] for r in rows}
    states = study.states(list(names))
    nodes, edges, outputs = [], {}, {}
    for row in rows:
        maker, run = study.producer(row["id"]), study.run_of(row["id"])
        text = (study.contents(row, _LIMIT) or "") if row["content"] else ""
        if maker and row["kind"] == "file" and run and study.blobs.has(run["digest"]):
            text = _preview(study, run["digest"])
        nodes.append({
            "id": row["name"], "type": "data", "kind": row["kind"], "text": text,
            "about": row["about"], "root": maker is None, **states[row["id"]],
            **({"path": row["path"]} if row["path"] else {}),
            **({"kept": True} if row["kind"] == "file" and row["content"] else {}),
            **({"run": _run(study, row["id"], run)} if run else {}),
        })
    links = Links(study)
    for op in study._all("SELECT * FROM operation ORDER BY id"):
        command = study.template_spec(op["template"])["argv"] if op["template"] else None
        nodes.append({
            "id": op["name"], "type": "operation", "kind": op["kind"],
            "text": " ".join(command) if command else "", "label": op["template"] or op["kind"],
            **({"who": op["who"]} if op["who"] else {}),
        })
        for row in study.outputs(op["id"]).values():
            edges[op["name"], row["name"]] = "makes"
            entry = outputs[row["name"]] = {"follows": [], "uses": []}
            for edge in links.edges(row["id"]):
                used, followed = names[edge.input], names[edge.follows]
                entry["follows"].append(followed)
                entry["uses"].append(followed if edge.ignored else used)
                if used == followed:
                    edges.setdefault((used, op["name"]), "used")
                else:  # replaced for at least one output
                    edges[used, op["name"]] = "skipped"
                    edges[followed, op["name"]] = "used"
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
