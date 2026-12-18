"""Queries across declared file versions. A digest identifies bytes, not a launch."""

from .records import FORMAL, require
from .store import Error

_DIGEST_ONLY = {"executable", "library"}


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
        facts = row.get("observed", {})
        if isinstance(facts, dict) and isinstance(facts.get("libraries"), dict):
            for name, key in facts["libraries"].items():
                if isinstance(key, str):
                    yield "library", name, key
    elif kind == "experiment_plan":
        for material in row["materials"].values():
            yield from _invocation(material)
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
    elif kind == "measurement_table":
        yield "measurement_table", None, row["blob"]
    elif kind == "science_binding":
        yield "challenge", None, row["challenge"]
    elif kind == "science_proof":
        for field in ("term", "solution"):
            yield field, None, row[field]
    elif kind in {"lean_project", "lean_attempt"}:
        for path, key in row["files"].items():
            role = (
                "lean_library"
                if path.startswith(".lake/")
                else ("lean_source" if path.endswith(".lean") else "lean_config")
            )
            yield role, path, key
    elif kind in {"manager_run", "performance_check"}:
        fields = (
            ("native", "plan", "receipts")
            if kind == "manager_run"
            else ("input", "output", "native")
        )
        for field in fields:
            if row.get(field):
                yield field, None, row[field]
    elif kind == "batch_job":
        for path, key in row["receipts"].items():
            yield "batch_receipt", path, key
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
    todo.extend(k for k, obj in trace.get("objects", {}).items() if obj["role"] == "Conclusion")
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
        if ref["role"] not in _DIGEST_ONLY and sha not in present:
            present[sha] = view.store.blob_present(sha)
        if files:
            state = "digest_only"
            if ref["role"] not in _DIGEST_ONLY:
                state = "present" if present[sha] else "missing"
            listing.append({**ref, "storage": state})
    if files:
        trace["files"] = listing
    trace["missing_blobs"] = sorted(sha for sha, found in present.items() if not found)
    return trace
