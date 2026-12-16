"""Queries across declared file versions. A digest identifies bytes, not a launch."""

from .records import FORMAL, require
from .store import Error


def _invocation(command):
    if command.get("executable_digest"):
        yield "executable", command.get("executable"), command["executable_digest"]
    for role, field in (("code", "code"), ("input", "inputs")):
        for entry in command.get(field, ()):
            yield role, entry["path"], entry["blob"]


def _references(row):
    kind = row["kind"]
    if kind == "request":
        yield from _invocation(row)
    elif kind == "target":
        for methods in row.get("cases", {}).values():
            for command in methods.values():
                yield from _invocation(command)
    elif kind == "execution":
        for stream in ("stdout", "stderr"):
            if row.get(stream + "_blob"):
                yield stream, None, row[stream + "_blob"]
        for path, key in row.get("outputs", {}).items():
            yield "output", path, key
    elif kind == "artifact":
        yield "artifact", row.get("source"), row["blob"]
    elif kind == "claim" and row.get("predicate") == FORMAL:
        yield "challenge", None, row["challenge"]
    elif kind == "verification":
        for field in ("solution", "table"):
            if row.get(field):
                yield field, None, row[field]


def references(view, ids):
    """Include every referencing record, even if the corresponding bytes are gone."""
    for key in sorted(ids):
        row = view.records.get(key)
        if not row:
            continue
        try:
            refs = dict.fromkeys(_references(row))
        except (TypeError, AttributeError, KeyError) as exc:
            raise Error("corrupt", f"Malformed file reference in {key}") from exc
        for role, path, sha in refs:
            require(isinstance(sha, str), f"Invalid file digest in {key}", "corrupt")
            yield {
                "record": key,
                "kind": row["kind"],
                "role": role,
                "path": path,
                "digest": sha,
            }


def describe(view, trace, *, files=False):
    """Report file availability separately from a missing record or failed hash check."""
    ids = set(trace["records"])
    # A forward path from a correction need not contain the supporting
    # artifacts of a second argument. Inspect all premises of affected claims.
    todo = [claim["id"] for claim in trace.get("claims", ())]
    seen = set()
    while todo:
        key = todo.pop()
        if key not in seen:
            seen.add(key)
            todo.extend(view.dependencies[key])
    ids.update(seen)
    present, listing = {}, []
    for ref in references(view, ids):
        sha = ref["digest"]
        if ref["role"] != "executable" and sha not in present:
            present[sha] = view.store.blob_present(sha)
        if files:
            state = "digest_only"
            if ref["role"] != "executable":
                state = "present" if present[sha] else "missing"
            listing.append({**ref, "storage": state})
    if files:
        trace["files"] = listing
    trace["missing_blobs"] = sorted(sha for sha, found in present.items() if not found)
    return trace
