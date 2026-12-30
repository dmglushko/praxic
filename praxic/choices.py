"""Turn the contents of a decision into declared steps.

A decision is the output of an ordinary command whose template says that it
``chooses``. It is a JSON list. Each item says what ``use`` needs to know:

    {"use": "solve", "name": "solve-80", "inputs": {"code": "solver.py"},
     "values": {"panels": 80}, "outputs": {"solution": "solution-80"}}

``inputs`` name data and ``values`` are contents, so a text is never mistaken
for a name. An empty list says that nothing comes next.

This module only declares. Whether a step still is what its decision says is
compared by the graph on request, see ``Links.steps``.
"""

import json

from .graph import TEMPLATE, UNCHOSEN, UNFOLLOWED
from .store import Error

LIMIT = 100  # steps that may follow from one declared decision, unless its template says otherwise
_FIELDS = {"use": str, "name": str, "inputs": dict, "values": dict, "outputs": dict}


def _read(text, scope):
    """The steps in a decision. ``scope`` is the prefix of an imported study."""
    try:
        steps = json.loads(text)
    except ValueError as exc:
        raise Error(f"it is not JSON ({exc})") from None
    if not isinstance(steps, list):
        raise Error("it is not a list of steps. Write [] if nothing comes next")
    found = []
    for number, step in enumerate(steps, 1):
        if not isinstance(step, dict) or not isinstance(step.get("use"), str):
            raise Error(f"step {number} does not name a template, like {{\"use\": \"solve\", ...}}")
        for key, value in step.items():
            if key not in _FIELDS:
                raise Error(f"step {number} has an unknown field {key!r}. Use {', '.join(_FIELDS)}")
            if not isinstance(value, _FIELDS[key]):
                raise Error(f"{key!r} of step {number} has to be a {'name' if _FIELDS[key] is str else 'JSON object'}")
        names, values, made = (step.get(k, {}) for k in ("inputs", "values", "outputs"))
        if folder := [p for p in (*names, *values) if p.endswith("/")]:
            raise Error(f"step {number} has to give each file of {folder[0]!r} by itself, like {folder[0] + 'a.csv'!r}")
        if both := names.keys() & values.keys():
            raise Error(f"step {number} gives {min(both)!r} in both \"inputs\" and \"values\"")
        if wrong := [p for p, d in [*names.items(), *made.items()] if not isinstance(d, str)]:
            raise Error(f"{wrong[0]!r} of step {number} has to name data. Contents belong in \"values\"")
        name = step.get("name") or (made and f"{step['use']}:{next(iter(made.values()))}")
        if not name:
            raise Error(f"step {number} needs a \"name\", or names for its outputs")
        found.append({"template": scope + step["use"], "name": scope + name, "values": values,
                      "inputs": {p: scope + d for p, d in names.items()},
                      "outputs": {p: scope + d for p, d in made.items()}})
    return found


def follow(study, names):
    """Declare the steps of these decisions, where that has not been done yet.

    Returns ``{operation: {"steps": [...]}}`` and ``{operation: why its choice cannot
    be followed}``. The first also names steps that were ``dropped``, and those that
    ``changed``, so that their name stands for another result now. Only a decision
    that is up to date counts. Call it inside ``edit``.
    """
    chosen, refused, tried = {}, {}, set()
    decisions = [d for d in dict.fromkeys(names) if study.is_decision(d)]
    while decisions:
        # Following one can put another out of use, so look again each time.
        states = study.states(decisions)
        name = next((d for d in decisions if d not in tried and states[d]["state"] == UNFOLLOWED), None)
        if name is None:
            break
        tried.add(name)
        maker = study.producer(name)["name"]
        try:
            with study.records.attempt():
                chosen[maker] = _declare_all(study, name)
        except Error as exc:
            refused[maker] = f"{name} cannot be followed: {exc}"
            study.records.put_data(name, followed={"digest": _digest(study, name), "error": str(exc)})
    return chosen, refused


def _digest(study, name):
    return study.digest_of(study.records.data[name])


def _declare_all(study, decision):
    records, key = study.records, _digest(study, decision)
    spec = study.spec_of(study.producer(decision))
    steps, made = _read(study.blobs.read(key).decode(errors="replace"), spec.get("scope", "")), []
    # Let go of the earlier steps first. Another decision may have named one of the new ones until now.
    records.put_data(decision, followed={"digest": key, "steps": {}})
    before = {name: study.declaration(records.ops[name]) for name in records.chosen.get(decision, ())}
    for step in steps:
        if step["name"] in made:
            raise Error(f"two steps have the name {step['name']!r}")
        _declare(study, decision, step)
        made.append(step["name"])
    # A later step can redeclare what an earlier one used. Remember how all of them ended up.
    records.put_data(decision, followed={"digest": key, "steps": {
        name: study.declaration(records.ops[name]) for name in made}})
    limit, root = _count(study, decision)
    if limit is not None:
        raise Error(f"more than {limit} steps would follow from {root}. If that is right, declare its "
                    "template again with a higher limit")
    changed = [n for n in made if n in before and before[n] != study.declaration(records.ops[n])]
    dropped = [n for n in before if n not in made]
    return {"steps": made, **({"changed": changed} if changed else {}), **({"dropped": dropped} if dropped else {})}


def _declare(study, decision, step):
    records, name = study.records, step["name"]
    old = records.ops.get(name)
    before = old and study.declaration(old)
    by = old and old.get("chosen")
    if by and by != decision:
        out = next(iter(old["outputs"].values()))
        if study.states([out])[out]["state"] != UNCHOSEN:
            raise Error(f"{name!r} is already a step of {by}. Give each step its own name. "
                        "Equal work is reused under any name")
    values = {p: _literal(v) for p, v in step["values"].items()}
    # What somebody declared stays theirs, whatever is chosen later.
    study._use(step["template"], name=name, inputs={**step["inputs"], **values},
               outputs=step["outputs"], chosen=None if old and not by else decision)
    if old and not by and study.declaration(records.ops[name]) != before:
        raise Error(f"{name!r} was declared by hand with other inputs or outputs. Choose another name")


def _literal(value):
    from .study import Text

    return Text(value) if isinstance(value, str) else value


def _count(study, decision):
    """(limit, first decision) if too many steps follow from the decision that somebody declared."""
    records, root = study.records, decision
    while by := study.producer(root).get("chosen"):
        root = by
    limit = study.spec_of(study.producer(root)).get("limit", LIMIT)
    todo, count = [root], 0
    while todo:
        name = todo.pop()
        for step in (records.data[name]["followed"] or {}).get("steps", ()):
            op = records.ops.get(step)
            if op and op.get("chosen") == name:
                count += 1
                todo += [d for d in op["outputs"].values() if study.is_decision(d)]
    return (limit if count > limit else None), root


def goals(study, names, links):
    """These data, and all that follows from the decisions among them as far as it is known."""
    found = dict.fromkeys(names)
    todo = list(found)
    while todo:
        for step in links.steps(todo.pop())[0]:
            for name in study.records.ops[step]["outputs"].values():
                if name not in found:
                    found[name] = None
                    todo.append(name)
    return list(found)


def renamed(followed, prefix):
    """What a decision of an imported study stands for here."""
    if not followed or "steps" not in followed:
        return None
    steps = {f"{prefix}/{name}": {
        "does": f"{TEMPLATE}{prefix}/{step['does'].removeprefix(TEMPLATE)}", "values": step["values"],
        **{k: {p: f"{prefix}/{d}" for p, d in step[k].items()} for k in ("inputs", "outputs")},
    } for name, step in followed["steps"].items()}
    return {**followed, "steps": steps}
