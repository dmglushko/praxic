"""One fixed read view of the record graph. Only a queried path reads its evidence blobs.

Records cite the records that existed before them. That creation order is not
always the logical order. An objection is written after its target, yet the
target's standing depends on the objection. The view therefore orients every
edge once, from one table, so trace, impact and review see the same graph.
"""

import hashlib
import weakref
from collections import defaultdict
from collections.abc import Mapping
from functools import cached_property

from . import lean_graph, lineage
from .records import nonempty, require
from .store import Error, _database_errors, _decode, canonical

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


def archive_kind(row):
    """Report retired records without echoing user-supplied engine names."""
    if row["kind"] in RETIRED:
        return row["kind"]
    if row["kind"] == "submission" and row.get("engine", "local") not in ("local", "native"):
        return "retired_manager_submission"
    return None


def check_index_fields(row):
    """Malformed index keys must not silently hide an objection or disable traversal."""
    kind = row["kind"]
    field = ANNOTATIONS.get(kind) or ARGUMENTS.get(kind)
    if field:
        require(row.get(field) in row["parents"], f"Missing {field} link", "corrupt")
    if kind in {"attempt", "execution", "cache_hit", "step_result"}:
        require(row.get("request") in row["parents"], "Missing request link", "corrupt")
    if kind in SUPERSEDES and row.get(SUPERSEDES[kind]) is not None:
        require(row[SUPERSEDES[kind]] in row["parents"], "Missing superseded link", "corrupt")
    if kind == "request" and row.get("workflow") is not None:
        require(row["workflow"] in row["parents"], "Missing workflow link", "corrupt")
        require(nonempty(row.get("step")), "Missing workflow step", "corrupt")
    if kind == "request" and row.get("pool") is not None:
        require(
            row["pool"] in row["parents"]
            and nonempty(row.get("node"))
            and nonempty(row.get("step")),
            "Missing pool link",
            "corrupt",
        )
    if kind in {"disposition", "objection"}:
        require(row["parents"] == [row[field]], "Ambiguous annotation target", "corrupt")
        require(nonempty(row.get("reason")), "A reason is required", "corrupt")
    if kind == "external_file":
        from .inspection import check_external_link

        check_external_link(row)
    if kind == lean_graph.DECLARATION:
        require(row["parents"] == [row.get("project")], "Missing project link", "corrupt")
    if kind in {"science_statement", "science_assumption"} and "declaration" in row:
        require(row["parents"] == [row["declaration"]], "Missing declaration link", "corrupt")


def links(row):
    """Orient parent links once. Keep other citations for scoped lookups only."""
    check_index_fields(row)
    kind = row["kind"]
    if kind == lean_graph.PROJECT:
        for key in lean_graph.project_references(row):
            yield key, "reference"
    for parent in row["parents"]:
        if kind in ANNOTATIONS:
            yield parent, "reverse" if parent == row[ANNOTATIONS[kind]] else "citation"
        elif kind in ARGUMENTS and parent == row[ARGUMENTS[kind]]:
            yield parent, "reverse"
        elif kind in SUPERSEDES and parent == row.get(SUPERSEDES[kind]):
            yield parent, "citation"
        else:
            yield parent, "direct"


class Lookup(dict):
    """Memoize a keyed question within a view. Iteration covers cached answers only."""

    def __init__(self, load):
        super().__init__()
        self.load = load

    def __missing__(self, key):
        self[key] = value = self.load(key)
        return value


class _Records(Mapping):
    """Limit every query to the committed prefix visible when this view opened.

    An idle view holds no read transaction, so it cannot block a publisher.
    A view inside a batch borrows that transaction until the batch ends.
    """

    def __init__(self, store):
        self.db = store._local_db
        if self.db is None:
            self.db = store._connect()
            weakref.finalize(self, self.db.close)
        self.loaded = {}
        self.verified_pin = None
        if (inventory := store._verified_inventory) is not None:
            self.limit, self.count, self.verified_pin = inventory
            return
        self.limit, self.count = self.query(
            "SELECT coalesce((SELECT seq FROM sqlite_sequence WHERE name='records'),0), "
            "(SELECT count(*) FROM records)"
        )[0]

    def query(self, sql, args=()):
        with _database_errors():
            return self.db.execute(sql, args).fetchall()

    def __iter__(self):
        # Materialize before yielding to the caller so a paused iteration
        # never holds a SQLite read lock across an unrelated publication.
        return iter([key for (key,) in self.query(self.inventory_sql, (self.limit,))])

    inventory_sql = "SELECT id FROM records WHERE kind != 'verdict' AND seq<=? ORDER BY id"

    def snapshot(self):
        """Hash the same sorted JSON list as before, streaming just the indexed IDs."""
        checksum = hashlib.sha256(b"[")
        separator = b""
        with _database_errors():
            cursor = self.db.execute(self.inventory_sql, (self.limit,))
            while rows := cursor.fetchmany(512):
                checksum.update(separator)
                checksum.update(canonical([key for (key,) in rows])[1:-1])
                separator = b","
        checksum.update(b"]")
        return checksum.hexdigest()

    def __len__(self):
        return (
            self.count
            - self.query(
                "SELECT count(*) FROM records WHERE kind='verdict' AND seq<=?", (self.limit,)
            )[0][0]
        )

    def load(self, key, kind, body, *, cache=True):
        if key in self.loaded:
            return self.loaded[key]
        row = _decode(key, body)
        require(row["kind"] == kind, f"Incorrect kind for {key}", "corrupt")
        check_index_fields(row)
        if cache:
            self.loaded[key] = row
        return row

    def scan(self):
        """Check the inventory in ID order without retaining every record in memory."""
        base = "SELECT id,kind,body FROM records WHERE kind != 'verdict' AND seq<=?"
        page = " ORDER BY id LIMIT 128"
        rows = self.query(base + page, (self.limit,))
        while rows:
            for row in rows:
                yield self.load(*row, cache=False)
            rows = self.query(base + " AND id>?" + page, (self.limit, rows[-1][0]))

    def __getitem__(self, key):
        if key in self.loaded:
            return self.loaded[key]
        found = self.query(
            "SELECT id,kind,body FROM records WHERE id=? AND seq<=? AND kind != 'verdict'",
            (key, self.limit),
        )
        if not found:
            raise KeyError(key)
        return self.load(*found[0])

    def of_kind(self, kind):
        if kind == VERDICT:
            return []
        rows = self.query(
            "SELECT id,kind,body FROM records WHERE kind=? AND seq<=? ORDER BY id",
            (kind, self.limit),
        )
        return [self.load(*row) for row in rows]


class View:
    def __init__(self, store):
        self.store = store
        self.records = _Records(store)
        self.by_kind = Lookup(self.records.of_kind)
        self._projects = set()
        self._uses = defaultdict(set)
        self._users = defaultdict(set)

    @cached_property
    def inventory(self):
        return list(self.records)

    @cached_property
    def snapshot(self):
        return self.records.verified_pin or self.records.snapshot()

    @cached_property
    def archived(self):
        counts = dict(
            self.records.query(
                "SELECT archived,count(*) FROM records WHERE archived IS NOT NULL AND seq<=? "
                "GROUP BY archived",
                (self.records.limit,),
            )
        )
        return {"records": counts, "check_with": ARCHIVE} if counts else None

    def notice(self):
        return {"archived": self.archived} if self.archived else {}

    def get(self, key):
        try:
            return self.records[key]
        except KeyError:
            raise Error(
                "not_found", f"Record {key} unavailable in snapshot {self.snapshot}"
            ) from None

    def require_complete(self):
        """Detect gaps in the append-only inventory before a launch or pinned read."""
        require(self.records.limit == self.records.count, "Missing published records", "corrupt")

    def has_kind(self, kind):
        return bool(
            self.records.query(
                "SELECT 1 FROM records WHERE kind=? AND seq<=? LIMIT 1", (kind, self.records.limit)
            )
        )

    def runs(self, study, name):
        rows = self.records.query(
            "SELECT id,kind,body FROM runs JOIN records ON seq=member "
            "WHERE study=? AND name=? AND member<=?",
            (study, name, self.records.limit),
        )
        runs = [self.records.load(*row) for row in rows]
        for row in runs:
            require(
                row["kind"] == "workflow_run"
                and row["study"] == study
                and row.get("run_id") == name,
                "Incorrect workflow run lookup",
                "corrupt",
            )
        return runs

    def related(self, kind, parent):
        return self.related_many(kind, [parent])

    def related_many(self, kind, parents):
        """Rows of one kind citing any given parent, in canonical ID order."""
        keys, rows = list(parents), {}
        for start in range(0, len(keys), 500):
            group = keys[start : start + 500]
            slots = ",".join("?" for _ in group)
            wanted = set(group)
            matches = self.records.query(
                "SELECT id,kind,body FROM records WHERE seq IN "
                f"(SELECT member FROM links WHERE target IN ({slots}) "
                "AND kind=? AND member<=? AND role!='reference')",
                (*group, kind, self.records.limit),
            )
            for key, actual, data in matches:
                row = self.records.load(key, actual, data)
                require(
                    actual == kind and not wanted.isdisjoint(row["parents"]),
                    "Incorrect parent link",
                    "corrupt",
                )
                rows[key] = row
        return [rows[k] for k in sorted(rows)]

    def _project(self, key):
        if key not in self._projects:
            for child, parent in lean_graph.project_edges(self, key):
                self._uses[child].add(parent)
                self._users[parent].add(child)
            self._projects.add(key)

    def _linked(self, key, role):
        return {
            member
            for (member,) in self.records.query(
                "SELECT id FROM links JOIN records ON seq=member "
                "WHERE target=? AND role=? AND member<=? AND records.kind != 'verdict'",
                (key, role, self.records.limit),
            )
        }

    def neighbors(self, key, *, forward=False):
        row = self.records.get(key)
        result = self._linked(key, "direct" if forward else "reverse")
        if row:
            own = "reverse" if forward else "direct"
            result.update(parent for parent, role in links(row) if role == own)
            if row["kind"] == lean_graph.DECLARATION:
                self._project(row["project"])
            elif (
                forward
                and row["kind"] in {"science_statement", "science_assumption"}
                and "declaration" in row
            ):
                self._project(self.get(row["declaration"])["project"])
        if forward:
            for project in self._linked(key, "reference"):
                self._project(project)
            result.update(self._users[key])
        else:
            result.update(self._uses[key])
        return result

    def copy_blob(self, key, destination):
        return self.store.copy_blob(key, destination)

    def blob_size(self, key):
        return self.store.blob_size(key)

    def blob(self, key):
        return self.store.blob(key)

    def disputes(self, *keys):
        result = []
        for key in keys:
            for objection in self.related("objection", key):
                resolutions = self.related("disposition", objection["id"])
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
            matches = [f for f in lineage.references(self) if f["digest"] == key]
            require(matches, f"No file references for digest {key}", "not_found")
            roots = sorted({f["record"] for f in matches})
        else:
            self.get(key)
            roots = [key]
        todo, seen, edges = roots, set(), []
        while todo:
            current = todo.pop()
            if current in seen:
                continue
            seen.add(current)
            for other in sorted(self.neighbors(current, forward=forward)):
                edges.append([current, other])
                todo.append(other)
        return {
            "snapshot": self.snapshot,
            **self.notice(),
            "root": key,
            **({"matches": matches} if by_digest else {}),
            "records": sorted(seen),
            "edges": edges,
            "missing": sorted(k for k in seen if k not in self.records),
        }
