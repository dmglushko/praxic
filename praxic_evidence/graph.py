"""One fixed read view. Only a queried path reads its evidence blobs."""

from collections import defaultdict

from .records import BOUND, applies, check_scope, require, typed
from .store import Error, canonical, digest


def check_index_fields(row):
    """Malformed index keys must not silently hide an audit or disable traversal."""
    for field in {
        "justification": ("claim",),
        "objection": ("target",),
        "disposition": ("objection",),
    }.get(row["kind"], ()):
        require(row.get(field) in row["parents"], f"Missing {field} link", "corrupt")
    if row["kind"] == "audit":
        check_scope(row)
    if row["kind"] == "measurement":
        for field in ("case", "subject", "date"):
            require(isinstance(row.get(field), str), f"Invalid {field}", "corrupt")
    if row["kind"] == "justification" and "reference" in row:
        require(row["reference"] in row["parents"], "Invalid reference link", "corrupt")
    if row["kind"] == "claim" and row.get("predicate") == BOUND:
        require(row.get("measurement") in row["parents"], "Invalid measurement link", "corrupt")


class View:
    def __init__(self, store, at=None):
        self.store = store
        self.records = {}
        self.errors = {}
        self.by_kind = defaultdict(list)
        self.arguments = defaultdict(list)
        self.challenges = defaultdict(list)
        self.dispositions = defaultdict(list)
        self.audits = defaultdict(list)
        if at is None:
            ids = store.ids()
        else:
            verdict = typed(store, at, "verdict")
            ids = verdict["inventory"]
            require(
                digest(canonical(ids)) == verdict["assessment"]["snapshot"],
                "Snapshot digest mismatch",
                "corrupt",
            )
        for key in ids:
            try:
                row = store.get(key)
                check_index_fields(row)
            except (Error, KeyError, TypeError) as exc:
                self.errors[key] = Error("corrupt", f"Unreadable record {key}: {exc}")
                continue
            kind = row["kind"]
            if kind == "verdict":
                continue
            self.records[key] = row
            self.by_kind[kind].append(row)
            if kind == "justification":
                self.arguments[row["claim"]].append(row)
            elif kind == "audit":
                self.audits[row["subject"]].append(row)
            elif kind == "objection":
                self.challenges[row["target"]].append(row)
            elif kind == "disposition":
                self.dispositions[row["objection"]].append(row)
        self.inventory = sorted(self.records.keys() | self.errors.keys())
        self.snapshot = digest(canonical(self.inventory))
        self.dependencies = defaultdict(set)
        self.consumers = defaultdict(set)
        for key, row in self.records.items():
            direct = self.dependencies[key]
            if row["kind"] == "justification":
                # In the file graph an argument references its claim. For
                # scientific impact, the claim depends on that argument.
                direct.update(set(row["parents"]) - {row["claim"]})
                self.dependencies[row["claim"]].add(key)
                if "reference" in row:
                    direct.update(a["id"] for a in self.applicable(row["reference"]))
                claim = self.records.get(row["claim"])
                if claim and claim.get("predicate") == BOUND:
                    direct.update(a["id"] for a in self.applicable(claim["measurement"]))
            elif row["kind"] == "objection":
                self.dependencies[row["target"]].add(key)
            elif row["kind"] == "disposition":
                self.dependencies[row["objection"]].add(key)
            else:
                direct.update(row["parents"])
        for child, parents in self.dependencies.items():
            for parent in parents:
                self.consumers[parent].add(child)

    def get(self, key):
        if key in self.errors:
            raise self.errors[key]
        if key not in self.records:
            raise Error("not_found", f"Record {key} unavailable in snapshot {self.snapshot}")
        return self.records[key]

    def blob(self, key):
        return self.store.blob(key)

    def applicable(self, reference):
        reading = self.records.get(reference)
        if not reading:
            return []
        return [r for r in self.audits[reading["subject"]] if applies(r, reading)]

    def disputes(self, *keys):
        result = []
        for key in keys:
            for objection in self.challenges[key]:
                resolutions = self.dispositions[objection["id"]]
                result.append(
                    {
                        "id": objection["id"],
                        "target": key,
                        "reason": objection["reason"],
                        "resolutions": [r["id"] for r in resolutions],
                    }
                )
        return result

    def walk(self, key, *, forward=False):
        if key not in self.errors:
            self.get(key)
        graph = self.consumers if forward else self.dependencies
        todo, seen, edges = [key], set(), []
        while todo:
            current = todo.pop()
            if current in seen:
                continue
            seen.add(current)
            for other in sorted(graph[current]):
                edges.append([current, other])
                todo.append(other)
        return {
            "snapshot": self.snapshot,
            "root": key,
            "records": sorted(seen),
            "edges": edges,
            "missing": sorted(seen - self.records.keys()),
            "unreadable_records": sorted(self.errors),
        }
