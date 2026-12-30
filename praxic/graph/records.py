"""The three kinds of records that a study consists of.

**Data** is a name with contents. **An operation** turns inputs into outputs. **A
rule** says whether one output depends on one input, and because of which claim.

An operation is *declared* or it has *happened*. Both have the same fields. A
declared one refers to data by name, so it means whatever those names stand for
now. One that happened refers to exact contents, so it never changes. Putting
the present contents in place of the names turns the first into the second, and
comparing the two says whether a result is up to date.

Every process holds the whole database in memory. Nobody shares a SQLite file. What
an ``edit`` block changes is published as one file in ``.praxic/changes``, which
others apply to their own database, see changes.py. Four rules keep the memory right:

- The records are loaded from the database as a whole, or loaded again.
- What decides about a change is read inside ``edit``. It first takes in what others
  wrote, and if someone on another machine is faster, nothing of the block counts.
- Nobody outside gets a record itself, only a copy, see ``consistent``.
- A method that only looks sees one state of the graph from beginning to end,
  see ``looking``. After a long wait it has to ask for a newer one.
"""

import functools
import inspect
import itertools
import json
import re
import secrets
import sqlite3
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import NamedTuple

from .. import machine
from ..store import Conflict, Error
from .changes import Changes

VERSION = 12
OLDER = 9, 10, 11  # these can be read, and the first change makes them current
ATTEMPTS = 10  # how often to repeat a change that another machine overtook
CLAIM_WAIT = 10  # seconds to wait for a process that is deleting stored copies
SCHEMA = """
CREATE TABLE data (
    name TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('file', 'claim', 'template')),
    -- Where the contents are: a file of the researcher, a stored copy, or neither
    -- for what an operation makes.
    path TEXT,
    content TEXT,
    run INTEGER REFERENCES operation,     -- the operation that happened and made it
    because TEXT NOT NULL DEFAULT '{}',   -- {input: claim that allowed that run another one}
    command TEXT,                         -- the contents of a template: what to run and how, as JSON
    lean TEXT,                            -- optional Lean proposition of a claim
    about TEXT NOT NULL DEFAULT '',
    withdrawn TEXT,                       -- the reason, or NULL
    CHECK (path IS NULL OR content IS NULL),
    CHECK ((kind = 'template') = (command IS NOT NULL))
) STRICT;
CREATE INDEX data_run ON data (run);
CREATE TABLE operation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,  -- never the id of one that was cleaned away
    name TEXT UNIQUE,       -- one that happened needs none, but importing twice must be harmless
    does TEXT NOT NULL,     -- declared: a template by name. Happened: its digest. Or judgment, lean, ...
    inputs TEXT NOT NULL,   -- declared: name or {"inline": name} per port. Happened: digest[/file name]
    outputs TEXT NOT NULL,  -- {port: name of data}, or {port: digest}
    happened TEXT           -- when, where and how, or who judged. NULL if only declared
) STRICT;
CREATE INDEX operation_does ON operation (does) WHERE happened IS NOT NULL;
-- Without a rule an output depends on an input. See links.py.
CREATE TABLE rule (
    id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL,        -- a declared operation, or a template for all that use it
    output TEXT NOT NULL,
    input TEXT NOT NULL,
    depends INTEGER NOT NULL CHECK (depends IN (0, 1)),
    claim TEXT REFERENCES data,  -- why not, or why the input can be trusted
    given TEXT NOT NULL,        -- {port: name of data} that the claim was made for
    pinned TEXT NOT NULL,       -- {port: digest} of these when it was said, and of the command as ''
    marked INTEGER NOT NULL,    -- 1: written by use(), for an input marked irrelevant
    CHECK (depends OR claim IS NOT NULL)
) STRICT;
CREATE INDEX rule_claim ON rule (claim);
"""
# What the workflow manager keeps about its pools, see workflow/state.py. It is in
# the same database, so that importing a result and releasing its operation are one step.
POOLS = """
CREATE TABLE pool (
    name TEXT PRIMARY KEY,
    archived INTEGER NOT NULL DEFAULT 0,
    owner TEXT,                         -- the process of a local run. NULL for Slurm
    submitter TEXT,                     -- the process that calls sbatch, until it is done
    jobs TEXT,                          -- Slurm IDs, NULL if nobody knows them
    request TEXT,                       -- the sbatch call that got no clean reply
    outcomes TEXT NOT NULL DEFAULT '{}',  -- {slot: final Slurm state}
    problems TEXT NOT NULL DEFAULT '[]',  -- those in the final report, saved before the folder moves
    delivered TEXT NOT NULL DEFAULT '[]'  -- those that reached a caller
) STRICT;
CREATE TABLE batch (
    name TEXT PRIMARY KEY,
    pool TEXT NOT NULL REFERENCES pool ON DELETE CASCADE,
    number INTEGER NOT NULL,            -- 0 for the first batch, else its entry in the pool
    admitted INTEGER NOT NULL,          -- 0 while an addition is on its way to the workers
    operations TEXT NOT NULL,
    report TEXT,                        -- what earlier polls imported
    UNIQUE (pool, number)
) STRICT;
CREATE TABLE reservation (
    operation TEXT PRIMARY KEY,         -- so two batches can never hold the same one
    batch TEXT NOT NULL REFERENCES batch ON DELETE CASCADE
) STRICT;
CREATE INDEX reservation_batch ON reservation (batch);
CREATE TABLE failure (
    operation TEXT PRIMARY KEY,
    entry TEXT NOT NULL                 -- the last collected failure, see workflow/failures.py
) STRICT
"""
# Who may change pools and stored copies now. They are files, which a change cannot
# undo. Taking this row is a change like any other, so only one machine gets it.
CLAIM = """
CREATE TABLE claim (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    holder TEXT NOT NULL                -- the process, a random id, and what it does
) STRICT
"""
_DATA = ("name", "kind", "path", "content", "run", "because", "command", "lean", "about", "withdrawn")
_RULE = ("id", "owner", "output", "input", "depends", "claim", "given", "pinned", "marked")
TEMPLATE = "template "


def exact(digest, file=None):
    """An input of an operation that happened. The file name is there only if it counts."""
    return digest and (f"{digest}/{file}" if file else digest)


def split(ref):
    """(digest, file name or None)"""
    key, _, file = (ref or "").partition("/")
    return key or None, file or None


_WRITES = re.compile(r"\s*(?:(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE|DELETE\s+FROM)\s+(\w+)"
                     r"|CREATE|DROP|ALTER|PRAGMA\s+user_version\s*=)", re.IGNORECASE)


class _Written(NamedTuple):
    table: str | None
    sql: str
    args: list
    rows: int  # how many it changed, to notice if it does something else on another machine


class _Memory(sqlite3.Connection):
    """A private database that remembers which statements changed it."""

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.written = []
        self.replaying = False

    def execute(self, sql, args=()):
        if self.replaying or not (match := _WRITES.match(sql)):
            return super().execute(sql, args)
        assert self.in_transaction, "Change records only inside edit()"
        before = self.total_changes
        found = super().execute(sql, args)
        self.written.append(_Written(match[1], sql, list(args), self.total_changes - before))
        return found


class Records:
    """Data and operations, in memory and on disk."""

    def __init__(self, home, *, create=False, read_only=False):
        self.home = Path(home)
        self.files = Changes(self.home)
        self.read_only = read_only
        self.db = sqlite3.connect(":memory:", isolation_level=None, factory=_Memory)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.loads = 0  # changes when something else than our own edits came in
        self.fence = None  # the claim that must still be ours, see workflow/state.py
        self._attempt = 0  # of the change that ``repeat`` is making
        self._depth = 0  # of blocks that look at one state
        self._calls = 0  # of public methods, one inside another
        self._loaded = False  # whether the records below are those of the database
        self._number = None  # of the last change in the database. None for a study in an older format
        self._last = None  # its id
        self._copied = 0, 0  # number and size of the full copy we started from
        self._old = None  # what the files of an older format looked like
        self._finished = False  # whether no older version can continue in the old file
        self._open(create)
        self.refresh()

    @property
    def version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def close(self):
        self.db.close()

    # Take in what is on disk ------------------------------------------------

    def _open(self, create=False):
        """Start from the newest full copy, or from a study in an older format."""
        self._loaded = False
        for _ in range(50):
            number, older = self.files.newest(), self.files.old_version()
            if number is None and older is None and create:
                self._create()
            elif number is None and older not in (None, VERSION):
                self._old = self.files.read_old(self.db)
                self._number = self._last = None
                self._check_version()
                return
            elif number is None:
                problem = "there is none"
            else:
                problem = self._read_copy(number)
                if not problem:
                    self._check_version()
                    return
            time.sleep(0.02)  # A newer copy may be about to replace this one.
        raise Error(f"Cannot read the newest full copy of this study in {self.files.directory}: {problem}. Try again")

    def _read_copy(self, number):
        """Load it, or say why not."""
        path = self.files.copy(number)
        change = self.files.read(number)
        if number and not change:
            return f"change {number} is missing"
        try:
            data = path.read_bytes()  # SQLite would create the file if it was just deleted.
            source = sqlite3.connect(":memory:")
            try:
                source.deserialize(data)
                source.backup(self.db)
            finally:
                source.close()
        except (sqlite3.Error, OSError) as exc:
            return exc
        self._copied = number, len(data)
        self._number, self._last = number, change and change["id"]
        return None

    def _check_version(self):
        if (version := self.version) not in (*OLDER, VERSION):
            raise Error(f"This study uses format {version}, but Praxic reads {OLDER[0]} to {VERSION}. "
                        f"Activate a Praxic environment that supports format {version}")

    def _catch_up(self):
        """Apply what others changed. Afterwards this is a state that the study really had."""
        while True:
            if self._number is None:
                if self.files.newest() is None and self._old == self.files.old_stamp():
                    return
            elif change := self.files.read(self._number + 1):
                self._apply(change)
                continue
            elif self.files.has(self._number):
                return
            self._open()

    def _apply(self, change):
        if change["after"] != self._last:
            raise Error(f"Change {self._number + 1} of this study does not follow change {self._number} as this "
                        "machine knows it. Either this folder is an incomplete copy of a study, or two machines "
                        "saved the same change number because the filesystem does not keep hard links exclusive. "
                        "Stop changing the study. Copy it again, or compare what each machine wrote")
        self.db.execute("BEGIN")
        self.db.replaying = True
        try:
            before = self.db.total_changes
            for sql, args in change["sql"]:
                self.db.execute(sql, args)
            if self.db.total_changes - before != change["rows"]:
                raise Error(f"Change {self._number + 1} has another effect here than where it was made")
            if change["graph"]:
                self._loaded = False
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        finally:
            self.db.replaying = False
        self._number, self._last = self._number + 1, change["id"]
        self._check_version()

    def _load(self):
        """Read everything from the database."""
        self._loaded = False  # if this is interrupted, the next look starts again
        self.loads += 1
        self.data, self.ops, self.rules = {}, {}, {}  # declared records, in the order of declaration
        self.op_ids = {}  # distinguishes a new operation after removal, even under the same name
        self.makers, self.users = {}, {}  # {data: (operation, port)}, {data: {operation: None}}
        self.about = {}  # {operation or template: {id of a rule about it: None}}
        self._runs = {row["id"]: row for row in self.db.execute(  # nobody can clean these away during a look
            "SELECT * FROM operation WHERE id IN (SELECT run FROM data)")}
        self._rank = itertools.count()
        for row in self.db.execute("SELECT * FROM data ORDER BY rowid"):
            self.data[row["name"]] = {**dict(row), "because": json.loads(row["because"]), "rank": next(self._rank)}
        for row in self.db.execute("SELECT * FROM operation WHERE happened IS NULL ORDER BY id"):
            self.op_ids[row["name"]] = row["id"]
            self._add(_declared(row["name"], row["does"], json.loads(row["inputs"]), json.loads(row["outputs"])))
        for row in self.db.execute("SELECT * FROM rule ORDER BY id"):
            self._add_rule({**dict(row), **{k: json.loads(row[k]) for k in ("given", "pinned")}})
        self._loaded = True

    def refresh(self, *, now=False):
        """Take in what another process wrote. Not during a look, unless it asks for it with ``now``."""
        if (now or not self._depth) and not self.db.in_transaction:
            if self._number is not None:
                machine.look_again(self.files.directory)
            self._catch_up()
            if not self._loaded:
                self._load()

    def overtaken(self):
        """Whether someone changed the study since the state that we look at."""
        return self._number is not None and bool(
            self.files.read(self._number + 1) or not self.files.has(self._number))

    @contextmanager
    def looking(self):
        """See one state of the graph in the whole block. Only ``edit`` can move on to a newer one."""
        self.refresh()
        self._depth += 1
        try:
            yield
        finally:
            self._depth -= 1

    # Change -----------------------------------------------------------------

    @contextmanager
    def edit(self, *, pretend=False, ask=False, claiming=False):
        """Keep all changes in the block, or none. Blocks can nest. ``pretend`` always undoes them.

        If another machine is faster, this raises ``Conflict`` and nothing was written.
        ``ask`` others to wait, for a block that is hard to repeat.
        """
        db = self.db
        if db.in_transaction:
            if not pretend:
                yield
                return
            written = len(db.written)
            db.execute("SAVEPOINT pretend")
            try:
                yield
            finally:
                db.execute("ROLLBACK TO pretend")
                db.execute("RELEASE pretend")
                del db.written[written:]
                self._load()
            return
        if self.read_only:
            raise Error("This study was opened read-only")
        with ExitStack() as turn:
            self._begin(turn, ask=self._attempt > 1 if self._attempt else ask, claiming=claiming)
            db.written.clear()
            db.execute("BEGIN")
            done = published = False
            try:
                try:
                    yield
                except Error as exc:
                    if isinstance(exc, Conflict) or not self.overtaken():
                        raise
                    # The reason may be gone, for example a copy that others have replaced and deleted.
                    raise Conflict("Another machine changed this study in the meantime. Nothing of this change "
                                   f"was saved. Try again. On the older state it failed because: {exc}") from exc
                if db.written and not pretend:
                    if self._number is None:
                        self._upgrade_first()
                    published = True  # or perhaps, if this is interrupted
                    # Whoever loses power loses its claims anyway.
                    change = self._publish(flush=not claiming)
                    db.execute("COMMIT")
                    self._number, self._last = self._number + 1, change
                    self._tidy()
                    done = True
            finally:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if not done and (db.written or pretend):
                    self._loaded = False
                    if published:
                        self._open()
                    self.refresh(now=True)

    def _begin(self, turn, *, ask, claiming):
        """Wait until this process may change the study, and take in the latest state."""
        deadline = time.monotonic() + CLAIM_WAIT
        while True:
            with ExitStack() as trial:
                trial.enter_context(self.files.turn(ask=ask))
                self.refresh(now=True)
                self._finish_upgrade()
                claim = None if claiming else self._in_the_way()
                if not claim:
                    turn.push(trial.pop_all())
                    return
            if time.monotonic() > deadline:
                raise Error(f"Busy: {claimed(claim)} is deleting stored copies. Nothing was changed. {takeover(claim)}")
            time.sleep(0.02)

    def _in_the_way(self):
        """Never continue after someone took our claim, and never use a copy that is being deleted."""
        claim = self.claim
        if self.fence:
            if claim and claim["id"] == self.fence:
                return None
            raise Error("Someone confirmed that this process had stopped, and took over its work on the pools. "
                        "Nothing more was changed. Look at praxic status before you continue")
        if not (claim and claim.get("deleting")):
            return None
        if machine.here(claim, self.home) and machine.running(claim) is False:
            return None  # The next one who changes pools clears this up.
        return claim

    def check_fence(self):
        """Raise if someone took our claim. Every change checks this too."""
        self.refresh(now=True)
        self._in_the_way()

    def repeat(self, work, edit):
        """Do this inside an ``edit``. If another machine is faster, do it again on the new state."""
        if self.db.in_transaction:
            with edit():
                return work()
        try:
            while True:
                self._attempt += 1
                try:
                    with edit():
                        return work()
                except Conflict:
                    if self._attempt == ATTEMPTS:
                        raise
        finally:
            self._attempt = 0

    def _publish(self, *, flush):
        """Save what was written since the block began. The caller then keeps it in memory too."""
        written = self.db.written
        change = {"id": secrets.token_hex(8), "after": self._last, "rows": sum(w.rows for w in written),
                  # Whether the graph has to be read again. Unknown statements count as such.
                  "graph": any(w.table in (None, "data", "operation", "rule") for w in written),
                  "sql": [[w.sql, w.args] for w in written]}
        if not self.files.add(self._number + 1, change, flush=flush):
            raise Conflict("Another machine changed this study in the meantime. Nothing of this change "
                           "was saved. Try again")
        return change["id"]

    def _tidy(self):
        """Save a full copy once reading the changes since the last one gets slow. Losing one is harmless."""
        number, size = self._copied
        if self._number - number < 32 + size // 65536:
            return
        try:
            data = self.db.serialize()
            if self.files.add_copy(self._number, data):
                self.files.forget(number)
                self._copied = self._number, len(data)
        except OSError:
            pass

    def _create(self):
        """A new study. If two are created at once, the second one is ignored."""
        db = sqlite3.connect(":memory:", isolation_level=None)
        for schema in (SCHEMA, POOLS, CLAIM):
            _run_all(db, schema)
        db.execute(f"PRAGMA user_version = {VERSION}")
        self.files.add_copy(0, db.serialize())
        db.close()
        # Earlier versions would not see that there is a study.
        self.files.add_marker(_marker())

    def _upgrade_first(self):
        """Repeat the statements of this block on the study in the current format."""
        written = list(self.db.written)
        self.db.execute("ROLLBACK")
        self._upgrade()
        self.db.written.clear()
        self.db.execute("BEGIN")
        for one in written:
            self.db.execute(one.sql, one.args)

    def _finish_upgrade(self):
        """An upgrade can be interrupted before the old file says so."""
        if self._number is not None and not self._finished:
            if self.files.old_version() not in (None, VERSION):
                with self.files.without_older_versions() as file:
                    self.files.retire(file, _marker())
            self._finished = True

    def _upgrade(self):
        """Continue a study in an older format in ``changes``, and keep the old file under another name."""
        with self.files.without_older_versions() as file:
            if self.files.newest() is None:
                if self._old != self.files.old_stamp():
                    raise Conflict("An older version of Praxic changed this study in the meantime. Try again")
                self.files.keep_old(self.version, self.db.serialize())
                self.db.replaying = True
                try:
                    self.db.execute("BEGIN")
                    for schema in (*([] if self.version == 11 else [POOLS]), CLAIM):
                        _run_all(self.db, schema)
                    self.db.execute(f"PRAGMA user_version = {VERSION}")
                    self.db.execute("COMMIT")
                finally:
                    self.db.replaying = False
                data = self.db.serialize()
                if self.files.add_copy(0, data):
                    self.files.retire(file, _marker())
                    self._number, self._last, self._copied = 0, None, (0, len(data))
                    return
        raise Conflict("Another machine brought this study to the current format in the meantime. Try again")

    def require_current(self):
        """Bring the study to the current format before any older client can see new work."""
        if self._number is None:
            with self.files.turn():
                self.refresh(now=True)
                if self._number is None:
                    try:
                        self._upgrade()
                    finally:
                        self._loaded = False
                        self.refresh(now=True)

    # Claims -------------------------------------------------------------------

    @property
    def claim(self):
        """The process that changes pools or stored copies now, or None."""
        row = self._number is not None and self.db.execute("SELECT holder FROM claim").fetchone()
        return json.loads(row["holder"]) if row else None

    def _change(self, sql, *args):
        assert self.db.in_transaction, "Change records only inside edit()"
        return self.db.execute(sql, args)

    # Data

    def put_data(self, name, **fields):
        """Declare data, or change these fields of it."""
        assert self.db.in_transaction, "Change records only inside edit()"
        if name not in self.data:
            self._change("INSERT INTO data (name, kind, command) VALUES (?, ?, ?)",
                         name, fields["kind"], fields.get("command"))
            self.data[name] = {**dict.fromkeys(_DATA), "name": name, "because": {}, "about": "",
                               "rank": next(self._rank)}
        if "because" in fields:
            fields["because"] = dict(fields["because"])
        if fields.get("run"):
            self.run(fields["run"])  # keep it, someone else may clean it away
        if fields:
            values = [json.dumps(v) if k == "because" else v for k, v in fields.items()]
            self._change(f"UPDATE data SET {', '.join(f'{k} = ?' for k in fields)} WHERE name = ?", *values, name)
            self.data[name] = {**self.data[name], **fields}
        return self.data[name]

    def drop_data(self, name):
        self._change("DELETE FROM data WHERE name = ?", name)
        del self.data[name]

    # Declared operations

    def put_op(self, name, does, inputs, outputs, *, inline=()):
        inputs = {p: {"inline": d} if p in inline else d for p, d in inputs.items()}
        saved = self._change(
            "INSERT INTO operation (name, does, inputs, outputs) VALUES (?, ?, ?, ?) ON CONFLICT (name) "
            "DO UPDATE SET does = excluded.does, inputs = excluded.inputs, outputs = excluded.outputs",
            name, does, json.dumps(inputs), json.dumps(outputs))
        if name in self.ops:
            self._forget(self.ops[name])
        else:
            self.op_ids[name] = saved.lastrowid
        return self._add(_declared(name, does, inputs, outputs))

    def drop_op(self, name):
        self._change("DELETE FROM operation WHERE name = ? AND happened IS NULL", name)
        del self.op_ids[name]
        self._forget(self.ops.pop(name))

    def _add(self, op):
        self.ops[op["name"]] = op
        for port, data in op["outputs"].items():
            self.makers[data] = op["name"], port
        for data in op["inputs"].values():
            self.users.setdefault(data, {})[op["name"]] = None
        return op

    def _forget(self, op):
        for data in op["outputs"].values():
            self.makers.pop(data, None)
        for data in op["inputs"].values():
            self.users[data].pop(op["name"], None)

    # Rules

    def put_rule(self, **fields):
        """Add a rule, or change these fields of the one with this ``id``."""
        row = {**self.rules.get(fields.get("id"), {}), **fields}
        values = [json.dumps(row[k]) if k in ("given", "pinned") else row.get(k) for k in _RULE]
        done = self._change(f"INSERT OR REPLACE INTO rule VALUES ({', '.join('?' * len(_RULE))})", *values)
        self._add_rule({**row, "id": done.lastrowid})

    def drop_rule(self, key):
        self._change("DELETE FROM rule WHERE id = ?", key)
        self.about[self.rules.pop(key)["owner"]].pop(key)

    def rules_of(self, owner):
        return [self.rules[key] for key in self.about.get(owner, ())]

    def _add_rule(self, row):
        self.rules[row["id"]] = row
        self.about.setdefault(row["owner"], {})[row["id"]] = None

    # Operations that happened

    def run(self, key):
        run = self._runs.get(key) or self.db.execute("SELECT * FROM operation WHERE id = ?", (key,)).fetchone()
        if isinstance(run, sqlite3.Row):
            run = self._runs[key] = _happened(run)
        return run

    def runs(self, does):
        """Everything that happened with this exact command, oldest first."""
        return [_happened(r) for r in self.db.execute(
            "SELECT * FROM operation WHERE does = ? AND happened IS NOT NULL ORDER BY id", (does,))]

    def add_run(self, does, inputs, outputs, facts, name=None):
        if name:
            name = f"run {name}"
            old = self.db.execute("SELECT id FROM operation WHERE name = ?", (name,)).fetchone()
            if old:
                return old[0]
        return self._change(
            "INSERT INTO operation (name, does, inputs, outputs, happened) VALUES (?, ?, ?, ?, ?)",
            name, does, *map(json.dumps, (inputs, outputs, facts))).lastrowid

    def drop_unused_runs(self):
        used = {row["run"] for row in self.data.values()}
        self._runs = {key: run for key, run in self._runs.items() if key in used}
        return self._change(
            "DELETE FROM operation WHERE happened IS NOT NULL "
            "AND id NOT IN (SELECT run FROM data WHERE run IS NOT NULL)").rowcount


def _declared(name, does, inputs, outputs):
    inline = [p for p, d in inputs.items() if isinstance(d, dict)]
    names = {p: d["inline"] if isinstance(d, dict) else d for p, d in inputs.items()}
    return {"name": name, "does": does, "kind": "execute" if does.startswith(TEMPLATE) else does,
            "inputs": names, "outputs": dict(outputs), **({"inline": inline} if inline else {})}


def _happened(row):
    facts = json.loads(row["happened"])
    return {"id": row["id"], "recipe": row["does"], "inputs": json.loads(row["inputs"]),
            "outputs": json.loads(row["outputs"]), "facts": facts, "finished": facts.pop("finished")}


def _run_all(db, schema):
    for statement in filter(str.strip, schema.split(";\n")):
        db.execute(statement)


def _marker():
    """What earlier versions find in ``study.db``. They refuse its format, and it has none of their tables."""
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.execute("CREATE TABLE this_study_continues_in_the_folder_changes (x)")
    db.execute(f"PRAGMA user_version = {VERSION}")
    data = db.serialize()
    db.close()
    return data


def claimed(claim):
    return f"process {claim['pid']} on {claim['host']}"


def takeover(claim):
    return ("Try again in a moment. Only after verifying that this process has stopped or its machine is gone, "
            f"use praxic take-over {claim['id']}")


def change(method):
    """Run a method inside ``edit``, so what it reads cannot change before it writes.

    If another machine is faster, run it again on the new state. So it may only
    change records, and files that are harmless to write twice.
    """
    @functools.wraps(method)
    def locked(self, *args, **options):
        return self.records.repeat(lambda: method(self, *args, **options), self.edit)
    return locked


def on_latest(method):
    """Repeat a method that only looks, if it failed on a state that others have replaced since."""
    @functools.wraps(method)
    def again(self, *args, **options):
        while True:
            try:
                return method(self, *args, **options)
            except Error:
                records = self.records
                if records.db.in_transaction or records._depth > 1 or not records.overtaken():
                    raise
                records.refresh(now=True)
    return again


def _copy(value):
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    return [_copy(v) for v in value] if isinstance(value, list) else value


def consistent(cls):
    """Make every public method see one state of the graph, and return nothing that is part of it."""
    def wrap(method):
        @functools.wraps(method)
        def look(self, *args, **options):
            records = self.records
            if records._calls:
                return method(self, *args, **options)
            with records.looking():
                records._calls += 1
                try:
                    return _copy(method(self, *args, **options))
                finally:
                    records._calls -= 1
        return look

    for name, method in list(vars(cls).items()):
        if not name.startswith("_") and name not in ("close", "edit") and inspect.isfunction(method):
            setattr(cls, name, wrap(method))
    return cls
