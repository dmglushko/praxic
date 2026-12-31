"""What the clients of a study know about its pools, in the records of the study.

Only clients open the database. Workers read the files of their pool and
publish their results there. A pool is listed here from before its first
worker can start until its report is archived and every failure in it has
reached a caller, so nothing depends on finding its folder.

An operation belongs to at most one batch. The primary key of ``reservation``
enforces that, and every change of these tables comes after one that all machines
agree on.

Pools and stored copies are files, which a change of the records cannot undo. So
only the process that holds the ``claim`` touches them. Starting a new pool needs no claim: its
folder is new, and its reservations decide who gets the operations.
"""

import json
import os
from functools import partial
from typing import NamedTuple

from .. import machine
from ..graph.records import NeedsClaim, change
from ..store import Error


class Batch(NamedTuple):
    number: int  # 0 for the first batch of a pool, else its entry
    admitted: bool  # whether we know that the workers were given it
    operations: list
    reserved: set  # operations that no other batch may take yet
    attempt: str | None = None  # which folder an addition has, see engine.addition


class Record(NamedTuple):
    owner: dict | None = None  # the process of a local run, None for submitted work
    submitter: dict | None = None  # the process that submits, until it is done
    jobs: list | None = None  # IDs in the order of the slots, None if nobody knows them
    request: dict | None = None  # the request that got no clean reply
    outcomes: dict = {}  # slot -> final job state, plus "disputes" mapping each disputed ID to the other name
    machine: dict | None = None
    follower: dict | list | None = None  # the targets of the praxic follow that started it and may close it
    cluster: str | None = None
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
        """Studies before format 11 have no tables for pools yet."""
        self.records.refresh()
        return self.records.has("pool")

    @property
    def _db(self):
        """The latest state, except in the middle of a look or an edit."""
        self.records.refresh()
        return self.records.db

    def owners(self):
        """{active pool: owner}"""
        if not self.ready:
            return {}
        return {row["name"]: _load(row["owner"]) for row in self._db.execute(
            "SELECT name, owner FROM pool WHERE NOT archived ORDER BY name")}

    def active(self):
        """{pool: record}, for all pools that are not archived."""
        if not self.ready:
            return {}
        db = self._db
        pools, held = {}, {}
        for row in db.execute("SELECT * FROM pool WHERE NOT archived ORDER BY name"):
            pools[row["name"]] = Record(
                **{k: _load(row[k]) for k in Record._fields if k in row.keys()}, batches={})
        for row in db.execute("SELECT * FROM reservation"):
            held.setdefault(row["batch"], set()).add(row["operation"])
        for row in db.execute("SELECT * FROM batch ORDER BY pool, number"):
            if row["pool"] in pools:
                pools[row["pool"]].batches[row["name"]] = Batch(
                    row["number"], bool(row["admitted"]), json.loads(row["operations"]),
                    held.get(row["name"], set()), row["attempt"] if "attempt" in row.keys() else None)
        return pools

    def unread(self):
        """Archived pools with a failure that no caller has seen."""
        if not self.ready:
            return []
        return [row["name"] for row in self._db.execute("SELECT name FROM pool WHERE archived ORDER BY name")]

    def given(self, pool):
        """The batches that the workers of an active pool got, as far as we know. None for any other pool."""
        rows = [row for row in self.records.db.execute(
            "SELECT batch.name, admitted FROM pool LEFT JOIN batch ON batch.pool = pool.name "
            "WHERE pool.name = ? AND NOT archived", (pool,))] if self.ready else []
        return {row["name"] for row in rows if row["admitted"]} if rows else None

    def holders(self, operations):
        """{operation: (pool, batch)} for those that a batch still holds."""
        if not self.ready:
            return {}
        rows = self._db.execute(
            "SELECT operation, pool, batch FROM reservation JOIN batch ON batch.name = reservation.batch")
        return {row["operation"]: (row["pool"], row["batch"]) for row in rows if row["operation"] in operations}

    def reserved(self, batch):
        """What this batch still holds."""
        return {row["operation"] for row in self._db.execute(
            "SELECT operation FROM reservation WHERE batch = ?", (batch,))}

    # Claim ------------------------------------------------------------------

    def claim(self):
        """Who changes pools or stored copies now, or None."""
        self.records.refresh()
        return self.records.claim

    def over(self, claim):
        """Whether its process is gone for certain. If we may not look, or cannot, it is not."""
        home = self.records.home
        if machine.restarted(claim, home):
            return True
        if not machine.here(claim, home):
            return False
        if claim["pid"] == os.getpid() and machine.running(claim):
            return True  # We could not give it back.
        return machine.running(claim) is False

    def take(self, claim):
        """Become the one who changes pools. Returns who does it now, if we cannot."""
        def work():
            other = self.records.claim
            if other and not self.over(other):
                return other
            self._run("INSERT OR REPLACE INTO claim VALUES (1, ?)", _dump(claim))
            return None
        return self.records.repeat(work, partial(self.edit, claiming=True))

    def give_back(self, key, archived=()):
        """Say which pools have moved to the archive, and end the claim. False if someone took it from us."""
        def work():
            if not (claim := self.records.claim) or claim["id"] != key:
                return False
            for pool in archived:
                self.archive(pool)
            self._run("DELETE FROM claim")
            return True
        return self.records.repeat(work, partial(self.edit, claiming=True))

    @change
    def deleting(self, now=True):
        """While this is on, no graph edit starts, and one that started before is refused.

        Both changes also tell others that a plan from before may count on copies that are gone.
        """
        if not self.records.claim:
            raise NeedsClaim
        if now and (active := self.owners()):  # A new pool needs no claim, so one can start at any time.
            raise Error(f"Collect or cancel the unfinished batches first: {', '.join(active)}")
        self._run("UPDATE claim SET holder = ?", _dump({**self.records.claim, "deleting": now}))

    # Change -----------------------------------------------------------------

    def add_pool(self, name, **fields):
        fields = {"name": name, "outcomes": _dump({}), **{k: _dump(v) for k, v in fields.items() if v is not None}}
        self._run(f"INSERT INTO pool ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})", *fields.values())

    @change
    def add_batch(self, pool, name, number, operations, *, admitted, reserve=None, attempt=None, check=lambda: None):
        """Reserve the operations, all or none. ``reserve`` leaves out those that were already imported.

        ``check`` raises if that is no longer right in the latest state.
        """
        check()
        reserve = operations if reserve is None else reserve
        if held := self.holders(set(reserve)):
            operation, (holder, batch) = min(held.items())
            raise Error(f"Batch {batch} already holds {operation!r}. Collect {holder} later, or cancel it")
        self._run("INSERT INTO batch (name, pool, number, admitted, operations, attempt) VALUES (?, ?, ?, ?, ?, ?)",
                  name, pool, number, admitted, json.dumps(operations), attempt)
        for operation in reserve:
            self._run("INSERT INTO reservation VALUES (?, ?)", operation, name)

    def admitted(self, batch):
        self._run("UPDATE batch SET admitted = 1 WHERE name = ?", batch)

    def drop_batch(self, batch):
        self._run("DELETE FROM batch WHERE name = ?", batch)

    def drop_pool(self, pool):
        self._run("DELETE FROM pool WHERE name = ?", pool)

    @change
    def update(self, pool, *, check=lambda: None, **fields):
        """Change these fields, if there is such a pool and they differ."""
        check()
        row = self._db.execute("SELECT * FROM pool WHERE name = ?", (pool,)).fetchone()
        fields = {k: value for k, v in fields.items() if row and row[k] != (value := _dump(v))}
        if fields:
            self._run(f"UPDATE pool SET {', '.join(f'{k} = ?' for k in fields)} WHERE name = ?", *fields.values(), pool)

    def check_disputes(self, pool, expected):
        """Another client can report a conflicting ticket while we hold the claim."""
        row = self._db.execute("SELECT outcomes FROM pool WHERE name = ?", (pool,)).fetchone()
        if not row or (_load(row["outcomes"]) or {}).get("disputes", {}) != expected:
            raise Error(f"Job ownership changed during the poll of {pool}. Try again")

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
            self.update(batch.name, outcomes=saved, check=partial(self.check_disputes, batch.name, previous))
        return saved

    def report(self, batch):
        """What earlier polls of a batch imported."""
        row = self._db.execute("SELECT report FROM batch WHERE name = ?", (batch,)).fetchone()
        return row and _load(row["report"]) or {}

    @change
    def save_report(self, batch, report, released):
        """Another batch can take these operations from now on."""
        self._run("UPDATE batch SET report = ? WHERE name = ?", json.dumps(report), batch)
        for operation in released:
            self._run("DELETE FROM reservation WHERE operation = ? AND batch = ?", operation, batch)

    # Delivery ---------------------------------------------------------------

    def delivered(self, pool):
        """Which problems of a pool reached a caller. None if all did, or the pool is unknown."""
        if not self.ready:
            return None
        row = self._db.execute("SELECT delivered FROM pool WHERE name = ?", (pool,)).fetchone()
        return row and {tuple(key) for key in json.loads(row["delivered"])}

    def problems(self, pool):
        """The problems in the final report of an archived pool."""
        row = self._db.execute("SELECT problems FROM pool WHERE name = ?", (pool,)).fetchone()
        return {tuple(key) for key in json.loads(row["problems"])} if row else set()

    @change
    def deliver(self, pool, keys):
        """Add to what callers have seen."""
        if (seen := self.delivered(pool)) is None:
            return
        self.update(pool, delivered=sorted(seen | keys))
        if pool in self.unread():
            self.archive(pool)

    @change
    def archive(self, pool):
        """Its folder has moved. Only a failure that nobody has seen is worth remembering."""
        if self.problems(pool) - (self.delivered(pool) or set()):
            self._run("DELETE FROM batch WHERE pool = ?", pool)
            self._run("UPDATE pool SET archived = 1 WHERE name = ?", pool)
        else:
            self.drop_pool(pool)

    # Failures ---------------------------------------------------------------

    def failures(self):
        """{operation: its last collected failure}"""
        if not self.ready:
            return {}
        return {row["operation"]: json.loads(row["entry"]) for row in self._db.execute("SELECT * FROM failure")}

    def set_failure(self, operation, entry):
        self._run("INSERT OR REPLACE INTO failure VALUES (?, ?)", operation, json.dumps(entry))

    def clear_failure(self, operation):
        self._run("DELETE FROM failure WHERE operation = ?", operation)

    @change
    def _run(self, sql, *args):
        self._db.execute(sql, args)


def _dump(value):
    return None if value is None else json.dumps(value)


def _load(value):
    return None if value is None else json.loads(value)
