"""Short scientific summaries and hypothetical withdrawals over one read-only inventory."""

from collections import defaultdict

from . import json_codec, lean_graph, lineage, stage_effects
from .display import plain
from .records import nonempty, require
from .science import _ASSUMPTION, _CHANGE, _DISCREDIT, _FILE, _ROLES, _STATEMENT
from .science_lean import _SYMBOL


def _label(review, key):
    """Describe an object briefly. Missing ancillary details cannot confer support."""
    obj = review.view.get(key)
    if obj["kind"] not in _ROLES:
        return {"id": key, "kind": obj["kind"]}
    state = review.status(key)
    keys = ("id", "kind", "role", "status", "text", "metric", "case_id", "value", "unit")
    result = {k: state[k] for k in keys if k in state}
    if obj["kind"] == _FILE:
        result["sha256"] = obj["sha256"]
    return result


def symbols(review, key):
    """Expand digest symbols without interpreting a recorded integer as a physical quantity."""
    state = review.status(key)
    require(state["kind"] in (_STATEMENT, _ASSUMPTION), "Select a statement or assumption")
    keys, facts = {}, {}

    def label(match):
        name, code = match.groups()
        if name == "fact":
            index = facts.setdefault(code, len(facts) + 1)
        else:
            index = keys.setdefault(code, len(keys) + 1)
        return f"{name}[{index}]"

    formula = _SYMBOL.sub(label, state["proposition"])
    results = []
    for rid, index in keys.items():
        row = review.status(rid)
        fields = (
            "id",
            "case_id",
            "metric",
            "unit",
            "scale",
            "rounding",
            "experiment",
            "file",
            "pointer",
            "status",
        )
        result = {k: row[k] for k in fields if k in row}
        results.append({**result, "index": index, "recorded_value": row["value"]})
    return {
        "id": key,
        "snapshot": review.view.snapshot,
        "display": formula,
        "results": results,
        "facts": [{"index": n, "name_digest": k} for k, n in facts.items()],
        "semantics": "readout is the recorded integer. quantity requires an explicit interpretation.",
    }


def brief(review, key):
    """Show direct evidence and separate note links from the premises used in proofs."""
    review.view.require_complete()
    root = review.status(key)
    require(root["kind"] == _STATEMENT, "Select a hypothesis or conclusion")
    paths = []
    for proof in root["proofs"]:
        paths.append(
            {
                **{k: proof[k] for k in ("id", "current", "status", "blocked_by")},
                **{
                    k: proof[k]
                    for k in (
                        "justification",
                        "reasoning",
                        "name",
                        "declaration",
                        "file",
                        "range",
                        "conditions",
                        "foundations",
                        "diagnostic",
                    )
                    if k in proof
                },
                "using": [_label(review, p) for p in proof["using"]],
            }
        )

    # Follow all currently supported deductions. A second proof can mean
    # that removing a particular assumption leaves the conclusion intact.
    reached, pending = set(), [key] if key in review.live else []
    while pending:
        rid = pending.pop()
        if rid in reached:
            continue
        reached.add(rid)
        pending.extend(review.references[rid])
        for proof in review.proofs[rid]:
            if review.path_live(proof, review.live):
                pending.extend(proof["using"])
        for justification in review.justifications[rid]:
            if justification["id"] in review.live:
                pending.extend(justification.get("evidence", []))

    assumptions = []
    for rid in sorted(reached):
        if review.objects[rid]["kind"] == _ASSUMPTION:
            premise = _label(review, rid)
            premise["required"] = key not in review._supported({rid})
            premise["proposition"] = review.objects[rid]["proposition"]
            if "citation" in review.objects[rid]:
                premise["citation"] = review.objects[rid]["citation"]
            if review.justifications[rid]:
                premise["justifications"] = [
                    {
                        "id": j["id"],
                        "method": j["method"],
                        "reasoning": j["reasoning"],
                        "evidence": [_label(review, source) for source in j["evidence"]],
                    }
                    for j in review.justifications[rid]
                    if j["id"] in review.live
                ]
            assumptions.append(premise)
    # Compute the proof summary before opening records linked only by notes.
    lean = None
    if any(review.proofs.values()):
        lean = _lean_summary(review, root)
    notes = []
    for note in root["notes"]:
        related = [_label(review, k) for k in note["parents"] if k != key]
        notes.append({"id": note["id"], "text": note["text"], "related": related})
    result = {
        **_label(review, key),
        "scope": root["scope"],
        "snapshot": review.view.snapshot,
        **review.view.notice(),
        "provenance": "recorded_receipts",
        "proofs": paths,
        "assumptions": assumptions,
        "changes": root["changes"],
        "notes": notes,
        "issues": dict(review.issues),
    }
    if "objections" in root:
        result["objections"] = root["objections"]
    if lean is not None:
        result["lean"] = lean
    return result


def _lean_summary(review, root):
    """Include blocked arguments. A missing premise is often the reason to open a finding."""
    proofs = [p for group in review.proofs.values() for p in group if "declaration" in p]
    definitions, visited = {}, set()
    todo = [p["declaration"] for p in proofs]
    while todo:
        key = todo.pop()
        if key in visited:
            continue
        visited.add(key)
        row = review.view.get(key)
        info, project = row["info"], row["project"]
        refs = review.lean.names(project).declarations
        if (
            "file" in info
            and info["category"] in {"definition", "opaque"}
            and row["name"] not in review.view.get(project)["bindings"]
            and info["module"] != "PraxicData"
            and info.get("range")
        ):
            definitions[key] = {
                "id": key,
                "name": row["name"],
                "type": info["type"],
                "value": info.get("value"),
                "file": info["file"],
                "line": info["range"][0],
            }
        todo.extend(refs[n]["id"] for n in info["type_uses"] + info["body_uses"] if n in refs)
    return {
        "proposition": root["proposition"],
        "deduction": root["deduction"],
        "unresolved": [
            {**_label(review, k), "proposition": row["proposition"]}
            for k, row in review.objects.items()
            if row["kind"] == _ASSUMPTION and k not in review.live
        ],
        "observations": [
            _label(review, k) for k, row in review.objects.items() if row["kind"] == "result"
        ],
        "incomplete": [p["name"] for p in proofs if p["status"] == "incomplete"],
        "definitions": list(definitions.values()),
        "declarations": len(visited),
        "foundations": sorted({a for p in proofs for a in p["foundations"]}),
    }


def archived_line(archived):
    """One line naming records that only an older revision can check."""
    counts = ", ".join(f"{n} {kind}" for kind, n in archived["records"].items())
    return f"Archived  {counts}. They grant nothing here. Check them with revision {archived['check_with']}."


def render(info):
    """Keep long formal expressions out of the first human-readable view."""

    lean = info.get("lean")

    def display_id(key):
        return key[:10] + "…" if lean else key

    def formula(text):
        return _SYMBOL.sub(lambda m: f"{m[1]}_{display_id(m[2])}", text)

    def describe(item):
        name = item.get("text", item.get("metric", item["kind"]))
        description = " ".join(name.split())
        if "case_id" in item and "value" in item:
            unit = " " + item["unit"] if item.get("unit") else ""
            description += f" ({item['case_id']}, {plain(item['value'])}{unit})"
        return f"{item.get('role', item['kind'])}  {display_id(item['id'])}  {description}"

    scope = info["scope"]
    lines = [
        f"{info['role']} · {info['status']} · saved receipts",
        info["text"],
        info["id"],
        "Scope  "
        + (scope if isinstance(scope, str) else json_codec.dumps(scope, ensure_ascii=False)),
    ]
    if info.get("archived"):
        lines.append(archived_line(info["archived"]))
    if lean:
        lines += [f"Deduction  {lean['deduction']}", f"Proposition  {formula(lean['proposition'])}"]
        direct = {p["id"] for path in info["proofs"] for p in path["using"]}
        for item in lean["observations"]:
            if item["id"] not in direct:
                lines.append(describe(item))
        for item in lean["unresolved"]:
            lines.append(f"{item['status'].capitalize()}  {item['text']}  {item['id']}")
            lines.append(f"  {formula(item['proposition'])}")
        if lean["incomplete"]:
            lines.append("Uses sorry  " + ", ".join(lean["incomplete"]))
        for item in lean["definitions"]:
            definition = f"{item['name']} : {item['type']}"
            if item["value"]:
                definition += f" := {plain(item['value'])}"
            lines.append(f"Definition  {definition}  ({item['file']}:{item['line']})")
        lines.append(f"Lean declarations  {lean['declarations']} including libraries")
    for path in info["proofs"]:
        label = "current" if path["current"] else path["status"] + ", inactive"
        lines += ["", f"Proof  {label}  {path['id']}"]
        if "name" in path:
            location = path["file"] + (f":{path['range'][0]}" if path["range"] else "")
            lines.append(f"  {path['name']}  {location}")
            if path["reasoning"] != "Lean theorem " + path["name"]:
                lines.append(f"  {path['reasoning']}")
            for h in path["conditions"]:
                lines.append(f"  Condition  {h['name']} : {h['type']}")
        for item in path["using"]:
            tag = "[blocked] " if item["id"] in path["blocked_by"] else ""
            lines.append("  " + tag + describe(item))
    if info["assumptions"]:
        lines += ["", "Assumptions in current proofs"]
        for item in info["assumptions"]:
            tag = "required" if item["required"] else "alternative support exists"
            lines.append(f"  {display_id(item['id'])}  {tag}  {item['text']}")
            if lean:
                lines.append("    " + formula(item["proposition"]))
            if "citation" in item:
                citation = item["citation"]
                lines.append(
                    f"    {citation['locator']}  {citation.get('result', citation['artifact'])}"
                )
            for link in item.get("justifications", []):
                lines.append(f"    {link['method'].capitalize()}  {link['reasoning']}")
                lines.extend("    " + describe(source) for source in link["evidence"])
    for change in info["changes"]:
        lines += ["", "Withdrawal  " + change["reason"]]
    for objection in info.get("objections", []):
        lines += ["", "Objection  " + objection["reason"]]
    for note in info["notes"]:
        lines += ["", "Note  " + note["text"]]
        if note["related"]:
            lines.append("Linked by this note")
            lines.extend("  " + describe(item) for item in note["related"])
    for rid, reason in info["issues"].items():
        lines.append(f"Issue  {rid}  {reason}")
    lines += ["", "Inventory  " + info["snapshot"]]
    return "\n".join(map(plain, lines))


def _affected(review, roots):
    """Propagate raw data dependencies only until a scientific decision is reached."""
    seen, stop, pending = set(), set(), list(roots)
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        kind = review.view.get(key)["kind"]
        if kind in (_CHANGE, "note"):
            continue
        if kind in _ROLES or kind == lean_graph.PROOF:
            stop.add(key)
        else:
            pending.extend(review.view.neighbors(key, forward=True))
    return stop


def _proofs(review, available, excluded):
    paths = defaultdict(dict)
    for target, proofs in review.proofs.items():
        if target in available:
            for proof in proofs:
                if review.path_live(proof, available, excluded):
                    paths[target][proof["id"]] = set(proof["using"])
    return paths


def what_if(review, keys, digests):
    """Report support after hypothetically removing objects, proofs, workers or file versions."""
    require(isinstance(digests, (list, tuple, set)), "Supply a collection of digests")
    require(
        (keys or digests) and all(nonempty(k) for k in (*keys, *digests)), "Select evidence to omit"
    )
    view = review.view
    view.require_complete()
    for key in keys:
        require(
            view.get(key)["kind"] not in ("note", _CHANGE),
            "Select evidence, not commentary or withdrawal history",
        )
    roots = set(keys)
    matches = {d: set() for d in digests}
    if matches:
        for ref in lineage.references(view):
            if ref["digest"] in matches:
                matches[ref["digest"]].add(ref["record"])
        for d, ids in matches.items():
            require(ids, f"No records refer to digest {d}", "not_found")
            roots.update(ids)
    review._assess(view.records)
    omitted = _affected(review, roots)
    before = review.live
    after = review._supported(omitted)
    current = _proofs(review, before, set())
    remaining = _proofs(review, after, omitted)
    # Include downstream findings whose support survives through the same
    # proof after an upstream conclusion loses one of its alternatives.
    touched = before - after
    while True:
        added = {
            k
            for k, proofs in current.items()
            if k not in touched
            and (proofs.keys() != remaining[k].keys() or any(v & touched for v in proofs.values()))
        }
        if not added:
            break
        touched |= added
    affected = []
    for key in sorted(touched):
        if review.objects[key]["kind"] == _STATEMENT:
            affected.append(
                {
                    "id": key,
                    "text": review.objects[key]["text"],
                    "outcome": "retained" if key in after else "lost",
                    "lost_proofs": sorted(current[key].keys() - remaining[key].keys()),
                    "remaining_proofs": sorted(remaining[key]),
                }
            )
    return {
        "snapshot": view.snapshot,
        "provenance": "recorded_receipts",
        "hypothetical": True,
        "records": sorted(set(keys)),
        "digests": {k: sorted(v) for k, v in matches.items()},
        "lost_objects": sorted(before - after),
        "stage_effects": stage_effects.explain(review, before - after, roots=roots),
        "conclusions": affected,
        "issues": review.issues,
    }


def _arguments(review):
    """One current argument per justification, including distinct uses of a single proof."""
    arguments = {}
    for key in sorted(review.live):
        for proof in review.proofs.get(key, ()):
            if review.path_live(proof, review.live):
                link = proof["justification"]
                arguments[link] = {"target": key, "proof": proof["id"], "justification": link}
        if review.objects[key]["kind"] == _ASSUMPTION:
            for link in review.justifications[key]:
                if link["id"] in review.live:
                    arguments[link["id"]] = {
                        "target": key,
                        "justification": link["id"],
                        "evidence": link["evidence"],
                    }
    return arguments


def decision_effects(before, after, candidate):
    """Compare two complete support evaluations, keeping already blocked objects separate."""
    decision = candidate["id"]
    already_recorded = decision in before.view.records
    if already_recorded:
        after = before
    else:
        after._assess(after.view.records)
    lost = sorted(before.live - after.live)
    arguments = _arguments(before)
    remaining = _arguments(after)
    return {
        "snapshot": before.view.snapshot,
        "decision": decision,
        "candidate": candidate,
        "already_recorded": already_recorded,
        "hypothetical": True,
        "provenance": "recorded_receipts",
        "lost_objects": lost,
        "stage_effects": []
        if already_recorded
        else stage_effects.explain(
            after,
            lost,
            roots=[candidate["target"]],
            discredit=candidate if candidate["kind"] == _DISCREDIT else None,
        ),
        "newly_blocked_interpretations": [k for k in lost if before.objects[k]["kind"] == _FILE],
        "newly_blocked_readings": [k for k in lost if before.objects[k]["kind"] == "result"],
        "lost_arguments": [arguments[k] for k in sorted(arguments.keys() - remaining.keys())],
        "surviving_arguments": [remaining[k] for k in sorted(remaining)],
        "issues": {"before": before.issues, "after": after.issues},
    }
