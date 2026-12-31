"""The graph as one HTML page that needs no server and no network."""

import json
from pathlib import Path

from .graph import TEMPLATE, Links
from .text import notes

_PAGE = Path(__file__).with_name("view.html")
_LIMIT = 400


def model(study, *, select=None, include_hidden=False):
    """Nodes and edges for drawing, with what tracing follows for each output.

    Where a line would lead to data that is not drawn, the output or the data
    names it under ``cut``. So the page never looks like the whole story when it is not.
    """
    with study.looking():
        return _model(study, select, include_hidden)


def _model(study, select, include_hidden):
    look = Links(study)
    aim = study._aim((), select, include_hidden, look)
    drawn = set(aim.names)
    rows = [study.data(n) for n in aim.names]
    states = study._observed(aim.names, look)
    nodes, edges, outputs = [], {}, {}
    for row in rows:
        maker, run = study.producer(row["name"]), study.run_of(row["name"])
        text = (study.contents(row, _LIMIT) or "") if row["content"] else ""
        if maker and row["kind"] == "file" and run and study.blobs.has(run["digest"]):
            text = _preview(study, run["digest"])
        nodes.append({
            "id": row["name"], "type": "data", "kind": row["kind"], "text": text,
            "about": row["about"], "root": maker is None, **study._tags(row["name"]), **states[row["name"]],
            **({"path": row["path"]} if row["path"] else {}),
            **({"kept": True} if row["kind"] == "file" and row["content"] else {}),
            **({"run": _run(study, row["name"], run)} if run else {}),
        })
    links, cut = Links(study), {}
    for node in nodes:
        # A value that only its own step uses is shown on top of it. The step has the arrow.
        name, step = node["id"], links.step(node["id"])
        if step and not study.producer(name) and not study.is_part_of_step(name):
            node["root"] = False
            if step["chosen"] not in drawn:
                cut[name] = {"from": [step["chosen"]], "to": []}
                continue
            edges[step["chosen"], name] = "chose"
            outputs[name] = {"follows": [step["chosen"]], "uses": [step["chosen"]]}
    for op in study.operations():
        if drawn.isdisjoint(op["outputs"].values()):
            for name in op["outputs"].values():
                for source in drawn & links.needs(name):
                    cut.setdefault(source, {"from": [], "to": []})["to"].append(name)
            continue
        command = study.spec_of(op)["argv"] if op["kind"] == "execute" else None
        who = study.show(op["name"]).get("who")
        nodes.append({
            "id": op["name"], "type": "operation", "kind": op["kind"],
            "text": " ".join(command) if command else "", "label": op["does"].removeprefix(TEMPLATE),
            **({"who": who} if who else {}),
        })
        for name in op["outputs"].values():
            if name not in drawn:
                for source in drawn & links.needs(name):
                    cut.setdefault(source, {"from": [], "to": []})["to"].append(name)
                continue
            edges[op["name"], name] = "makes"
            entry = outputs[name] = {"follows": [], "uses": []}
            for edge in links.edges(name):
                used, followed = edge.input, edge.follows
                if followed not in drawn:  # like a trace, which never lists what a claim stands in for
                    cut.setdefault(name, {"from": [], "to": []})["from"].append(followed)
                entry["follows"] += [followed] if followed in drawn else []
                entry["uses"] += [n for n in [followed if edge.ignored else used] if n in drawn]
                if not {followed, used} <= drawn:
                    for source in drawn & {used, followed}:
                        edges.setdefault((source, op["name"]), "used" if source == followed else "skipped")
                    continue
                if used == followed:
                    edges.setdefault((used, op["name"]), "used")
                else:  # replaced for at least one output
                    edges[used, op["name"]] = "skipped"
                    edges[followed, op["name"]] = "used"
            if "chosen" in op and op["chosen"] not in drawn:
                cut.setdefault(name, {"from": [], "to": []})["from"].append(op["chosen"])
            elif "chosen" in op:
                entry["follows"].append(op["chosen"])
                edges.setdefault((op["chosen"], op["name"]), "chose")
    for name, sides in cut.items():
        outputs.setdefault(name, {"follows": [], "uses": []})["cut"] = {
            side: list(dict.fromkeys(names)) for side, names in sides.items()}
    report = {"selected": len(rows)} if select is not None else {}
    study._mention(report, aim, aim.needed, look)
    return {
        **report, **({"select": select} if select is not None else {}),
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


def page(study, **options):
    return render(study, model(study, **options))


def render(study, shown):
    """The page of a ``model``."""
    shown = {**shown, "notes": list(notes(shown))}
    if "select" in shown:
        shown["notes"].insert(0, f"Only data that matches: {shown['select']}")
    data = json.dumps(shown, ensure_ascii=False).replace("<", "\\u003c")
    title = study.root.name.replace("&", "&amp;").replace("<", "&lt;")
    return _PAGE.read_text().replace("__TITLE__", title).replace("__GRAPH__", data)
