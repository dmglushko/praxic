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

from .graph import CURRENT, FINE, TEMPLATE, UNCHOSEN, UNFOLLOWED, text_of
from .store import Error, digest

LIMIT = 100  # steps that may follow from one declared decision, unless its template says otherwise
_FIELDS = {"use": str, "name": str, "inputs": dict, "values": dict, "outputs": dict}


def _read(study, decision):
    """The steps in the contents of a decision."""
    scope = study.spec_of(study.producer(decision)).get("scope", "")  # the prefix of an imported study
    try:
        steps = json.loads(study.blobs.read(_digest(study, decision)).decode())
        json.dumps(steps, ensure_ascii=False).encode()
    except UnicodeDecodeError as exc:
        raise Error(f"it is not UTF-8 text ({exc.reason} at byte {exc.start})") from None
    except UnicodeEncodeError:
        raise Error("it contains half of a surrogate pair, which is not text") from None
    except ValueError as exc:
        raise Error(f"it is not JSON ({exc})") from None
    except RecursionError:
        raise Error("it is nested too deeply") from None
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
            study.records.put_data(name, followed={
                "digest": _digest(study, name), "error": str(exc), "before": _before(study, name)})
    return chosen, refused


def _digest(study, name):
    return study.digest_of(study.records.data[name])


def _before(study, decision):
    """The steps that it stood for last."""
    said = study.records.data[decision]["followed"] or {}
    return said.get("steps") or said.get("before") or {}


def _declare_all(study, decision):
    records, key = study.records, _digest(study, decision)
    steps, made = _read(study, decision), []
    basis = {op["name"] for data in study._upstream([decision]) if (op := study.producer(data))}
    before = _before(study, decision)
    # Let go of the earlier steps first. Another decision may have named one of the new ones until now.
    records.put_data(decision, followed={"digest": key, "steps": {}})
    for step in steps:
        if step["name"] in made:
            raise Error(f"two steps have the name {step['name']!r}")
        if step["name"] in basis:
            raise Error(f"{decision} rests on {step['name']!r}, so it cannot choose it")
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
    dropped = [n for n in before if n not in made and records.ops.get(n, {}).get("chosen") == decision]
    return {"steps": made, **({"changed": changed} if changed else {}), **({"dropped": dropped} if dropped else {})}


def _declare(study, decision, step):
    records, name = study.records, step["name"]
    old = records.ops.get(name)
    by = old and old.get("chosen")
    if old and not by:
        # What somebody declared stays theirs, whatever is chosen later.
        if not _is_declared(study, old, step):
            raise Error(f"{name!r} was declared by hand with other inputs or outputs. Choose another name")
        return
    if by and by != decision:
        state = study.states([by])[by]["state"]
        if state != UNCHOSEN and not (state in (CURRENT, UNFOLLOWED) and _lets_go(study, by, name)):
            raise Error(f"{name!r} is already a step of {by}{'' if state in FINE else f', which is {state}'}. "
                        "Give each step its own name. Equal work is reused under any name")
    if by:
        kept = _outputs(study, step).values()
        if lost := [out for out in old["outputs"].values() if out not in kept and study.run_of(out)]:
            raise Error(f"{name!r} would no longer make {lost[0]}, which has a result. Give the changed step a "
                        f"new name, or remove the old one with praxic remove {name} --cascade")
    values = {p: _literal(v) for p, v in step["values"].items()}
    study._use(step["template"], name=name, inputs={**step["inputs"], **values},
               outputs=step["outputs"], chosen=decision)


def _lets_go(study, decision, name):
    """Whether what an up-to-date decision says now leaves out this step, even if nobody read it yet."""
    try:
        return all(step["name"] != name for step in _read(study, decision))
    except Error:
        return False


def _outputs(study, step):
    ports = study.template_spec(step["template"])["outputs"]
    if extra := step["outputs"].keys() - ports.keys():
        raise Error(f"{step['template']!r} has no {', '.join(sorted(extra))}")
    return {port: step["outputs"].get(port, f"{step['name']}.{port}") for port in ports}


def _is_declared(study, op, step):
    """Whether an operation is what this step asks for. Only looks."""
    now, inline = study.declaration(op), op.get("inline", ())
    return (op["does"] == TEMPLATE + step["template"] and op["outputs"] == _outputs(study, step)
            and now["values"] == {p: digest(text_of(v)) for p, v in step["values"].items()}
            and {p: d for p, d in op["inputs"].items() if p not in inline}
            == {p: study._result(d) for p, d in step["inputs"].items()})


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
    if not followed:
        return None
    field = "steps" if "steps" in followed else "before"
    steps = {f"{prefix}/{name}": {
        "does": f"{TEMPLATE}{prefix}/{step['does'].removeprefix(TEMPLATE)}", "values": step["values"],
        **{k: {p: f"{prefix}/{d}" for p, d in step[k].items()} for k in ("inputs", "outputs")},
    } for name, step in followed[field].items()}
    return {**followed, field: steps}
