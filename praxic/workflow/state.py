"""What the clients of a study know about its pools, in the tables of ``study.db``.

Only clients open the database. Workers read the files of their pool and
publish their results there. A pool is listed here from before its first
worker can start until its report is archived and every failure in it has
reached a caller, so nothing depends on finding its folder.

An operation belongs to at most one batch. The primary key of ``reservation``
enforces that, even if two hosts do not see each other's file lock.
"""

import json
from contextlib import contextmanager
from typing import NamedTuple

from ..graph.records import VERSION, WITH_POOLS
from ..store import Error


class Batch(NamedTuple):
    number: int  # 0 for the first batch of a pool, else its entry
    admitted: bool  # whether we know that the workers were given it
    operations: list
    reserved: set  # operations that no other batch may take yet


class Record(NamedTuple):
    owner: dict | None = None  # the process of a local run, None for submitted work
    submitter: dict | None = None  # the process that submits, until it is done
    jobs: list | None = None  # IDs in the order of the slots, None if nobody knows them
    request: dict | None = None  # the request that got no clean reply
    outcomes: dict = {}  # slot -> final job state, plus "disputes" mapping each disputed ID to the other name
    machine: dict | None = None
    follower: dict | list | None = None  # the targets of the praxic follow that started it and may close it
    batches: dict = {}

    @property
    def reserved(self):
        return set().union(*(b.reserved for b in self.batches.values()))


class State:
    def __init__(self, records):
        self.records = records
        self.edit = records.edit

    @property
    def ready(self):
        """Only the current version can manage active pools."""
        return self.records.version == VERSION

    @contextmanager
    def _look(self):
        """Several queries, one state."""
        if self.records.db.in_transaction:
            yield self.records.db
            return
        self.records.db.execute("BEGIN")
        try:
            yield self.records.db
        finally:
            self.records.db.execute("COMMIT")

    def owners(self):
        """{active pool: owner}"""
        if not self.ready:
            return {}
        return {row["name"]: _load(row["owner"]) for row in self.records.db.execute(
            "SELECT name, owner FROM pool WHERE NOT archived ORDER BY name")}

    def active(self):
        """{pool: record}, for all pools that are not archived."""
        if not self.ready:
            return {}
        with self._look() as db:
            pools, held = {}, {}
            for row in db.execute("SELECT * FROM pool WHERE NOT archived ORDER BY name"):
                pools[row["name"]] = Record(*(_load(row[k]) for k in Record._fields[:-1]), {})
            for row in db.execute("SELECT * FROM reservation"):
                held.setdefault(row["batch"], set()).add(row["operation"])
            for row in db.execute("SELECT name, pool, number, admitted, operations FROM batch ORDER BY pool, number"):
                if row["pool"] in pools:
                    pools[row["pool"]].batches[row["name"]] = Batch(
                        row["number"], bool(row["admitted"]), json.loads(row["operations"]),
                        held.get(row["name"], set()))
            return pools

    def unread(self):
        """Archived pools with a failure that no caller has seen."""
        if self.records.version < WITH_POOLS:
            return []
        return [row["name"] for row in self.records.db.execute("SELECT name FROM pool WHERE archived ORDER BY name")]

    def given(self, pool):
        """The batches that the workers of an active pool got, as far as we know. None for any other pool."""
        rows = [row for row in self.records.db.execute(
            "SELECT batch.name, admitted FROM pool LEFT JOIN batch ON batch.pool = pool.name "
            "WHERE pool.name = ? AND NOT archived", (pool,))] if self.ready else []
        return {row["name"] for row in rows if row["admitted"]} if rows else None

    def holders(self, operations):
        """{operation: (pool, batch)} for those that a batch still holds."""
        rows = self.records.db.execute(
            "SELECT operation, pool, batch FROM reservation JOIN batch ON batch.name = reservation.batch")
        return {row["operation"]: (row["pool"], row["batch"]) for row in rows if row["operation"] in operations}

    def reserved(self, batch):
        """What this batch still holds."""
        return {row["operation"] for row in self.records.db.execute(
            "SELECT operation FROM reservation WHERE batch = ?", (batch,))}

    # Change -----------------------------------------------------------------

    def add_pool(self, name, *, owner=None, jobs=None, request=None, outcomes=None, machine=None, follower=None):
        self._run("INSERT INTO pool (name, owner, jobs, request, outcomes, machine, follower) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  name, *map(_dump, (owner, jobs, request, outcomes or {}, machine, follower)))

    def add_batch(self, pool, name, number, operations, *, admitted, reserve=None):
        """Reserve the operations, all or none. ``reserve`` leaves out those that were already imported."""
        reserve = operations if reserve is None else reserve
        with self.edit():
            if held := self.holders(set(reserve)):
                operation, (_, batch) = min(held.items())
                raise Error(f"Batch {batch} already holds {operation!r}. Collect it first")
            self._run("INSERT INTO batch (name, pool, number, admitted, operations) VALUES (?, ?, ?, ?, ?)",
                      name, pool, number, admitted, json.dumps(operations))
            for operation in reserve:
                self._run("INSERT INTO reservation VALUES (?, ?)", operation, name)

    def admitted(self, batch):
        self._run("UPDATE batch SET admitted = 1 WHERE name = ?", batch)

    def drop_batch(self, batch):
        self._run("DELETE FROM batch WHERE name = ?", batch)

    def drop_pool(self, pool):
        self._run("DELETE FROM pool WHERE name = ?", pool)

    def update(self, pool, **fields):
        self._run(f"UPDATE pool SET {', '.join(f'{k} = ?' for k in fields)} WHERE name = ?",
                  *map(_dump, fields.values()), pool)

    def remember_disputes(self, batch, record, selected, queue):
        """Save every dispute before confirmation, recovery or a later failed poll can interrupt collection."""
        saved = record.outcomes
        previous = saved.get("disputes", {})
        current = queue.disputes(selected, previous)
        if current != previous:
            saved = dict(saved)
            if current:
                saved["disputes"] = current
            else:
                del saved["disputes"]
            self.update(batch.name, outcomes=saved)
        return saved

    def report(self, batch):
        """What earlier polls of a batch imported."""
        row = self.records.db.execute("SELECT report FROM batch WHERE name = ?", (batch,)).fetchone()
        return row and _load(row["report"]) or {}

    def save_report(self, batch, report, released):
        """Another batch can take these operations from now on."""
        with self.edit():
            self._run("UPDATE batch SET report = ? WHERE name = ?", json.dumps(report), batch)
            for operation in released:
                self._run("DELETE FROM reservation WHERE operation = ? AND batch = ?", operation, batch)

    # Delivery ---------------------------------------------------------------

    def delivered(self, pool):
        """Which problems of a pool reached a caller. None if all did, or the pool is unknown."""
        if not self.ready:
            return None
        row = self.records.db.execute("SELECT delivered FROM pool WHERE name = ?", (pool,)).fetchone()
        return row and {tuple(key) for key in json.loads(row["delivered"])}

    def problems(self, pool):
        """The problems in the final report of an archived pool."""
        row = self.records.db.execute("SELECT problems FROM pool WHERE name = ?", (pool,)).fetchone()
        return {tuple(key) for key in json.loads(row["problems"])} if row else set()

    def deliver(self, pool, keys):
        """Add to what callers have seen."""
        with self.edit():
            if (seen := self.delivered(pool)) is None:
                return
            self.update(pool, delivered=sorted(seen | keys))
            if pool in self.unread():
                self.archive(pool)

    def archive(self, pool):
        """Its folder has moved. Only a failure that nobody has seen is worth remembering."""
        with self.edit():
            if self.problems(pool) - (self.delivered(pool) or set()):
                self._run("DELETE FROM batch WHERE pool = ?", pool)
                self._run("UPDATE pool SET archived = 1 WHERE name = ?", pool)
            else:
                self.drop_pool(pool)

    # Failures ---------------------------------------------------------------

    def failures(self):
        """{operation: its last collected failure}"""
        if self.records.version < WITH_POOLS:
            return {}
        return {row["operation"]: json.loads(row["entry"]) for row in self.records.db.execute("SELECT * FROM failure")}

    def set_failure(self, operation, entry):
        self._run("INSERT OR REPLACE INTO failure VALUES (?, ?)", operation, json.dumps(entry))

    def clear_failure(self, operation):
        self._run("DELETE FROM failure WHERE operation = ?", operation)

    def _run(self, sql, *args):
        with self.edit():
            self.records.db.execute(sql, args)


def _dump(value):
    return None if value is None else json.dumps(value)


def _load(value):
    return None if value is None else json.loads(value)
