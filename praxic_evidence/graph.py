"""One fixed read view. Only a queried path reads its evidence blobs."""

from collections import defaultdict

from . import lineage
from .records import BOUND, SPEEDUP, applies, check_scope, nonempty, require, typed
from .store import Error, canonical, digest


def check_index_fields(row):
    """Malformed index keys must not silently hide an audit or disable traversal."""
    for field in {
        "justification": ("claim", "reference", "assumption"),
        "objection": ("target",),
        "disposition": ("objection",),
        "verification": ("target",),
    }.get(row["kind"], ()):
        require(row.get(field) in row["parents"], f"Missing {field} link", "corrupt")
    if row["kind"] in {"request", "reuse"} and row.get("trial") is not None:
        trial = row["trial"]
        require(trial["target"] in row["parents"], "Invalid trial target", "corrupt")
        require(
            isinstance(trial["case"], str)
            and isinstance(trial["method"], str)
            and type(trial["rep"]) is int
            and "approval" in trial,
            "Invalid trial selection",
            "corrupt",
        )
    if row["kind"] in {"attempt", "execution"}:
        require(row.get("request") in row["parents"], "Missing request link", "corrupt")
    if row["kind"] == "cache_binding" and row.get("supersedes") is not None:
        require(row["supersedes"] in row["parents"], "Missing binding link", "corrupt")
    if row["kind"] == "request" and row.get("workflow") is not None:
        require(row["workflow"] in row["parents"], "Missing workflow link", "corrupt")
        require(nonempty(row.get("step")), "Missing workflow step", "corrupt")
    if row["kind"] == "exclusion" or (row["kind"] == "claim" and row.get("predicate") == SPEEDUP):
        require(row["target"] in row["parents"], "Missing target link", "corrupt")
    if row["kind"] == "audit":
        check_scope(row)
    if row["kind"] == "measurement":
        for field in ("case", "subject", "date"):
            require(isinstance(row.get(field), str), f"Invalid {field}", "corrupt")
    if row["kind"] == "justification":
        require(nonempty(row.get("rule")), "Missing rule", "corrupt")
    if row["kind"] in {"disposition", "objection"}:
        require(nonempty(row.get("reason")), "A reason is required", "corrupt")
    if row["kind"] == "claim" and row.get("predicate") == BOUND:
        require(row.get("measurement") in row["parents"], "Invalid measurement link", "corrupt")


def streams(view):
    """Include *all* requests, attempts and uses in the target, even unlinked failures."""
    per_target = defaultdict(set)
    requests = {}
    for kind in ("request", "reuse"):
        for row in view.by_kind[kind]:
            info = row.get("trial")
            if info:
                per_target[info["target"]].add(row["id"])
                if kind == "request":
                    requests[row["id"]] = info["target"]
    for kind in ("attempt", "execution"):
        for row in view.by_kind[kind]:
            if row["request"] in requests:
                per_target[requests[row["request"]]].add(row["id"])
    for row in view.by_kind["exclusion"]:
        per_target[row["target"]].add(row["id"])
    return per_target


def link(view):
    events = streams(view)
    for claim in view.by_kind["claim"]:
        if claim.get("predicate") == SPEEDUP:
            view.dependencies[claim["id"]].update(events[claim["target"]])
    return events


class View:
    def __init__(self, store, at=None):
        self.store = store
        self.records = {}
        self.verdict_ids = set()
        self.errors = {}
        self.by_kind = defaultdict(list)
        self.arguments = defaultdict(list)
        self.challenges = defaultdict(list)
        self.dispositions = defaultdict(list)
        self.verifications = defaultdict(list)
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
        rows = self._read(ids, live=at is None)
        for key in sorted(rows) if at is None else rows:
            row = rows[key]
            kind = row["kind"]
            if kind == "verdict":
                self.verdict_ids.add(key)
                continue
            self.records[key] = row
            self.by_kind[kind].append(row)
            if kind == "justification":
                self.arguments[row["claim"]].append(row)
            elif kind == "verification":
                self.verifications[row["target"]].append(row)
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
            elif row["kind"] in {"objection", "verification"}:
                self.dependencies[row["target"]].add(key)
            elif row["kind"] == "disposition":
                self.dependencies[row["objection"]].add(key)
            elif row["kind"] == "cache_binding":
                # The previous value of a name did not produce the new bytes.
                direct.update(set(row["parents"]) - {row.get("supersedes")})
            else:
                direct.update(row["parents"])
        self.streams = link(self)
        for child, parents in self.dependencies.items():
            for parent in parents:
                self.consumers[parent].add(child)

    def _read(self, ids, *, live):
        """Read each id once, recording unreadable ones in ``errors``.

        A directory listing taken while records are being published may show a
        new record but not an older parent of it. Records are immutable and
        cite only parents that existed before them, so a live view also reads
        every cited parent the listing omitted, recursively. A parent that is
        not in the store stays absent and ``require_complete`` reports it. A
        pinned view reads exactly its verdict's inventory and nothing more.
        """
        rows, queue = {}, list(dict.fromkeys(ids))
        listed, seen = set(queue), set(queue)
        for key in queue:  # Grows while live parents are found.
            try:
                row = self.store.get(key)
            except (Error, KeyError, TypeError) as exc:
                if key not in listed and getattr(exc, "code", None) == "not_found":
                    continue
                self.errors[key] = Error("corrupt", f"Unreadable record {key}: {exc}")
                continue
            if live:
                for parent in row["parents"]:
                    if parent not in seen:
                        seen.add(parent)
                        queue.append(parent)
            try:
                check_index_fields(row)
            except (Error, KeyError, TypeError) as exc:
                self.errors[key] = Error("corrupt", f"Unreadable record {key}: {exc}")
                continue
            rows[key] = row
        return rows

    def get(self, key):
        if key in self.errors:
            raise self.errors[key]
        if key not in self.records:
            raise Error("not_found", f"Record {key} unavailable in snapshot {self.snapshot}")
        return self.records[key]

    def require_complete(self):
        """Block launches that could duplicate missing work or reuse an older binding."""
        require(not self.errors, f"Unreadable records: {', '.join(sorted(self.errors))}", "corrupt")
        for row in self.records.values():
            for parent in row["parents"]:
                require(
                    parent in self.records or parent in self.verdict_ids,
                    f"Record {row['id']} cites missing {parent}",
                    "corrupt",
                )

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

    def walk(self, key, *, forward=False, by_digest=False):
        if by_digest:
            matches = [f for f in lineage.references(self, self.records) if f["digest"] == key]
            require(matches, f"No file references for digest {key}", "not_found")
            roots = sorted({f["record"] for f in matches})
        else:
            if key not in self.errors:
                self.get(key)
            roots = [key]
        graph = self.consumers if forward else self.dependencies
        todo, seen, edges = roots, set(), []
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
            **({"matches": matches} if by_digest else {}),
            "records": sorted(seen),
            "edges": edges,
            "missing": sorted(seen - self.records.keys()),
            "unreadable_records": sorted(self.errors),
        }
