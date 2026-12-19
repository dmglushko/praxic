"""Validation helpers and the notes, objections and resolutions that annotate any object."""

from .store import Error

# Scientific objects, evidence and proof records that an objection may target.
OBJECTABLE = {
    "science_statement",
    "science_assumption",
    "science_justification",
    "science_reference",
    "experiment",
    "experiment_plan",
    "result",
    "file_result",
    "lean_proof",
    "objection",
}


def require(condition, message, code="invalid_record"):
    if not condition:
        raise Error(code, message)


def typed(store, key, kind):
    record = store.get(key)
    require(record["kind"] == kind, f"Expected {kind}, got {record['kind']} at {key}")
    return record


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def note(store, study, text, about=()):
    require(nonempty(text), "Supply a note")
    return store.add("note", study, {"text": text}, parents=about)


def objection(store, study, target, reason):
    require(nonempty(reason), "Explain the objection")
    require(
        store.get(target)["kind"] in OBJECTABLE,
        "Object to a scientific object, its evidence, a proof or another objection",
    )
    return store.add("objection", study, {"target": target, "reason": reason}, parents=[target])


def disposition(store, study, objection, reason):
    typed(store, objection, "objection")
    require(nonempty(reason), "Record why the objection was resolved")
    return store.add(
        "disposition", study, {"objection": objection, "reason": reason}, parents=[objection]
    )
