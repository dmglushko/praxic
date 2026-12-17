"""Short scientific summaries and hypothetical withdrawals over one read-only inventory."""

import json
from collections import defaultdict

from . import lineage
from .records import nonempty, require
from .science import _ASSUMPTION, _CHANGE, _FILE, _PROOF, _ROLES, _STATEMENT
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
            if proof["status"] == "accepted" and review.live.issuperset(proof["using"]):
                pending.extend(proof["using"])

    assumptions = []
    for rid in sorted(reached):
        if review.objects[rid]["kind"] == _ASSUMPTION:
            premise = _label(review, rid)
            premise["required"] = key not in review._supported({rid})
            if "citation" in review.objects[rid]:
                premise["citation"] = review.objects[rid]["citation"]
            assumptions.append(premise)
    notes = []
    for note in root["notes"]:
        related = [_label(review, k) for k in note["parents"] if k != key]
        notes.append({"id": note["id"], "text": note["text"], "related": related})
    return {
        **_label(review, key),
        "scope": root["scope"],
        "snapshot": review.view.snapshot,
        "provenance": "recorded_receipts",
        "proofs": paths,
        "assumptions": assumptions,
        "changes": root["changes"],
        "notes": notes,
        "issues": dict(review.issues),
    }


def render(info):
    """Keep long formal expressions out of the first human-readable view."""

    def describe(item):
        name = item.get("text", item.get("metric", item["kind"]))
        description = " ".join(name.split())
        if "value" in item:
            description += f" ({item['case_id']}, {item['value']} {item.get('unit', '')})"
        return f"{item.get('role', item['kind'])}  {item['id']}  {description}"

    scope = info["scope"]
    lines = [
        f"{info['role']} · {info['status']} · saved receipts",
        info["text"],
        info["id"],
        "Scope  " + (scope if isinstance(scope, str) else json.dumps(scope, ensure_ascii=False)),
    ]
    for path in info["proofs"]:
        label = "current" if path["current"] else path["status"] + ", inactive"
        lines += ["", f"Proof  {label}  {path['id']}"]
        for item in path["using"]:
            tag = "[blocked] " if item["id"] in path["blocked_by"] else ""
            lines.append("  " + tag + describe(item))
    if info["assumptions"]:
        lines += ["", "Unchecked assumptions in current proofs"]
        for item in info["assumptions"]:
            tag = "required" if item["required"] else "alternative support exists"
            lines.append(f"  {item['id']}  {tag}  {item['text']}")
            if "citation" in item:
                citation = item["citation"]
                lines.append(
                    f"    {citation['locator']}  {citation.get('result', citation['artifact'])}"
                )
    for change in info["changes"]:
        lines += ["", "Withdrawal  " + change["reason"]]
    for note in info["notes"]:
        lines += ["", "Note  " + note["text"]]
        if note["related"]:
            lines.append("Linked by this note")
            lines.extend("  " + describe(item) for item in note["related"])
    for rid, reason in info["issues"].items():
        lines.append(f"Issue  {rid}  {reason}")
    lines += ["", "Inventory  " + info["snapshot"]]
    return "\n".join(lines)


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
        if kind in _ROLES or kind == _PROOF:
            stop.add(key)
        else:
            pending.extend(review.view.consumers[key])
    return stop


def _proofs(review, available, excluded):
    paths = defaultdict(dict)
    for target, proofs in review.proofs.items():
        if target in available:
            for proof in proofs:
                if (
                    proof["id"] not in excluded
                    and proof["status"] == "accepted"
                    and available.issuperset(proof["using"])
                ):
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
        for ref in lineage.references(view, view.records):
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
        "conclusions": affected,
        "issues": review.issues,
    }
