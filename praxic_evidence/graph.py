"""One fixed read view of the record graph. Only a queried path reads its evidence blobs.

Records cite the records that existed before them. That creation order is not
always the logical order. An objection is written after its target, yet the
target's standing depends on the objection. The view therefore orients every
edge once, from one table, so trace, impact and review see the same graph.
"""

from collections import Counter, defaultdict

from . import lean_graph, lineage
from .records import nonempty, require
from .store import Error, canonical, digest

# The record names a target in this field. The target depends on the record,
# and the record itself depends on nothing: it annotates the target.
ANNOTATIONS = {
    "objection": "target",
    "disposition": "objection",
    "science_change": "target",
    "occurrence_discredit": "target",
    "external_file": "target",
}
# The record argues for its target. The target depends on it, and it keeps
# its other parents, the premises of the argument.
ARGUMENTS = {lean_graph.JUSTIFICATION: "target"}
# A record that names a parent it does not depend on: a previous value of a
# cache name did not produce the new bytes.
SUPERSEDES = {"cache_binding": "supersedes"}
# Assessments saved by the retired claim checker. They were never part of the
# evidence inventory, so existing snapshot pins stay valid without them.
VERDICT = "verdict"
# The last revision that checks the retired claim graph, the fixed proof
# comparator and the receipts of other workflow managers.
ARCHIVE = "d50d0d5"
RETIRED = frozenset(
    {
        VERDICT,
        "claim",
        "measurement",
        "assumption",
        "justification",
        "target",
        "approval",
        "verification",
        "inventory",
        "reuse",
        "exclusion",
        "science_binding",
        "science_proof",
    }
)


def archived(rows):
    """Count records this version keeps but cannot check. They grant nothing."""
    counts = Counter()
    for row in rows.values():
        if row["kind"] in RETIRED:
            counts[row["kind"]] += 1
        elif row["kind"] == "submission" and row.get("engine", "local") != "local":
            # The engine name is supplied text. Count it without echoing it.
            counts["retired_manager_submission"] += 1
    return {"records": dict(sorted(counts.items())), "check_with": ARCHIVE} if counts else None


def check_index_fields(row):
    """Malformed index keys must not silently hide an objection or disable traversal."""
    kind = row["kind"]
    field = ANNOTATIONS.get(kind) or ARGUMENTS.get(kind)
    if field:
        require(row.get(field) in row["parents"], f"Missing {field} link", "corrupt")
    if kind in {"attempt", "execution"}:
        require(row.get("request") in row["parents"], "Missing request link", "corrupt")
    if kind in SUPERSEDES and row.get(SUPERSEDES[kind]) is not None:
        require(row[SUPERSEDES[kind]] in row["parents"], "Missing superseded link", "corrupt")
    if kind == "request" and row.get("workflow") is not None:
        require(row["workflow"] in row["parents"], "Missing workflow link", "corrupt")
        require(nonempty(row.get("step")), "Missing workflow step", "corrupt")
    if kind in {"disposition", "objection"}:
        require(nonempty(row.get("reason")), "A reason is required", "corrupt")


def orient(records, by_kind):
    """Return {record: logical dependencies} for every visible record."""
    dependencies = defaultdict(set)
    for key, row in records.items():
        kind = row["kind"]
        direct = dependencies[key]
        if kind in ANNOTATIONS:
            dependencies[row[ANNOTATIONS[kind]]].add(key)
        elif kind in ARGUMENTS:
            target = row[ARGUMENTS[kind]]
            direct.update(set(row["parents"]) - {target})
            dependencies[target].add(key)
        elif kind in SUPERSEDES:
            direct.update(set(row["parents"]) - {row.get(SUPERSEDES[kind])})
        else:
            direct.update(row["parents"])
    for declaration, used in lean_graph.declaration_edges(by_kind, records):
        dependencies[declaration].add(used)
    return dependencies


class View:
    def __init__(self, store):
        self.store = store
        self.records = {}
        self.verdict_ids = set()
        self.errors = {}
        self.by_kind = defaultdict(list)
        self.challenges = defaultdict(list)
        self.dispositions = defaultdict(list)
        rows = self._read(store.ids())
        self.archived = archived(rows)
        for key in sorted(rows):
            row = rows[key]
            if row["kind"] == VERDICT:
                self.verdict_ids.add(key)
                continue
            self.records[key] = row
            self.by_kind[row["kind"]].append(row)
            if row["kind"] == "objection":
                self.challenges[row["target"]].append(row)
            elif row["kind"] == "disposition":
                self.dispositions[row["objection"]].append(row)
        self.inventory = sorted(self.records.keys() | self.errors.keys())
        self.snapshot = digest(canonical(self.inventory))
        self.dependencies = orient(self.records, self.by_kind)
        self.consumers = defaultdict(set)
        for child, parents in self.dependencies.items():
            for parent in parents:
                self.consumers[parent].add(child)

    def _read(self, ids):
        """Read each id once, recording unreadable ones in ``errors``.

        A directory listing taken while records are being published may show a
        new record but not an older parent of it. Records are immutable and
        cite only parents that existed before them, so the view also reads
        every cited parent the listing omitted, recursively. A parent that is
        not in the store stays absent and ``require_complete`` reports it.
        """
        rows, queue = {}, list(dict.fromkeys(ids))
        listed, seen = set(queue), set(queue)
        for key in queue:  # Grows while unlisted parents are found.
            try:
                row = self.store.get(key)
            except (Error, KeyError, TypeError) as exc:
                if key not in listed and getattr(exc, "code", None) == "not_found":
                    continue
                self.errors[key] = Error("corrupt", f"Unreadable record {key}: {exc}")
                continue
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

    def notice(self):
        """Report fields telling a reader the store holds records only revision ARCHIVE checks."""
        return {"archived": self.archived} if self.archived else {}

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
            **self.notice(),
            "root": key,
            **({"matches": matches} if by_digest else {}),
            "records": sorted(seen),
            "edges": edges,
            "missing": sorted(seen - self.records.keys()),
            "unreadable_records": sorted(self.errors),
        }
