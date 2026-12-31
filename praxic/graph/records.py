"""The three kinds of records that a study consists of.

**Data** is a name with contents. **An operation** turns inputs into outputs. **A
rule** says whether one output depends on one input, and because of which claim.
Next to them are the researcher's tags, which only serve to find data again.

An operation is *declared* or it has *happened*. Both have the same fields. A
declared one refers to data by name, so it means whatever those names stand for
now. One that happened refers to exact contents, so it never changes. Putting
the present contents in place of the names turns the first into the second, and
comparing the two says whether a result is up to date.

Declared records are held in memory and written through to SQLite, together with
the operations that results came from. Four rules keep the memory right:

- Everything is loaded in one transaction, or loaded again.
- What decides about a change is read inside ``edit``. It locks the database, and
  first takes in what others wrote.
- Nobody outside gets a record itself, only a copy, see ``consistent``.
- A method that only looks sees one state of the graph from beginning to end,
  see ``looking``. After a long wait it has to ask for a newer one.
"""

import functools
import inspect
import itertools
import json
import sqlite3
from contextlib import contextmanager

from ..store import Error

VERSION = 15
OLDER = 9, 10, 11, 12, 13, 14  # these can be read, and the first change makes them current
WITH_POOLS = 11  # the first format that keeps the state of the pools
WITH_TAGS = 12
WITH_IMPORTS = 13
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
    followed TEXT,                        -- a decision: which contents were read, and the steps they gave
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
    -- Happened says when, where and how, or who judged. Chosen names the decision that chose this step.
    happened TEXT,
    chosen TEXT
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
    owner TEXT,                         -- the process of a local run. NULL for submitted work
    submitter TEXT,                     -- the process that submits, until it is done
    jobs TEXT,                          -- job IDs, NULL if nobody knows them
    request TEXT,                       -- the submission that got no clean reply
    outcomes TEXT NOT NULL DEFAULT '{}',  -- {slot: final job state}
    problems TEXT NOT NULL DEFAULT '[]',  -- those in the final report, saved before the folder moves
    delivered TEXT NOT NULL DEFAULT '[]', -- those that reached a caller
    -- Keep the adapter identity and the targets of the follower even if the pool folder disappears.
    machine TEXT,
    follower TEXT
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
# The researcher's own words for data. They are not part of ``data``, because nothing that
# decides about a result may depend on them.
TAGS = """
CREATE TABLE tag (
    name TEXT PRIMARY KEY,
    hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1)),  -- left out of views by default
    about TEXT NOT NULL DEFAULT ''
) STRICT;
CREATE TABLE tagged (
    data TEXT NOT NULL REFERENCES data ON DELETE CASCADE,
    tag TEXT NOT NULL REFERENCES tag ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT '',  -- the prefix of the import that brought it, or '' for the researcher
    PRIMARY KEY (data, tag, source)
) STRICT, WITHOUT ROWID
"""
# What imports brought, as it was in the other study. The next import compares it with
# both studies to tell a change there from work done here, see parts.py.
IMPORTED = """
CREATE TABLE imported (
    name TEXT PRIMARY KEY,              -- of data, a template or an operation
    prefix TEXT NOT NULL,
    was TEXT NOT NULL,                  -- as JSON, see _shape in parts.py
    withdrew INTEGER NOT NULL,          -- 1 if the import withdrew it here, 0 if that or its end was done here
    taken TEXT NOT NULL                 -- when the other study was like this
) STRICT
"""
_DATA = ("name", "kind", "path", "content", "run", "because", "command", "lean", "about", "withdrawn",
         "followed")
_RULE = ("id", "owner", "output", "input", "depends", "claim", "given", "pinned", "marked")
TEMPLATE = "template "


def exact(digest, file=None):
    """An input of an operation that happened. The file name is there only if it counts."""
    return digest and (f"{digest}/{file}" if file else digest)


def split(ref):
    """(digest, file name or None)"""
    key, _, file = (ref or "").partition("/")
    return key or None, file or None


class Records:
    """Data and operations, in memory and on disk."""

    def __init__(self, path, *, read_only=False):
        if read_only:
            path = path.as_uri() + "?mode=ro"
        self.db = sqlite3.connect(path, uri=read_only, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.loads = 0  # changes when something else than our own edits came in
        self._depth = 0  # of blocks that look at one state
        self._calls = 0  # of public methods, one inside another
        self._seen = None  # the version of the database that is in memory
        if self.version == 0:
            with self.edit():
                if self.version == 0:  # nobody else was faster
                    self._create(SCHEMA)
                    self._create(POOLS)
                    self._create(TAGS)
                    self._create(IMPORTED)
                    self.db.execute(f"PRAGMA user_version = {VERSION}")
        if (version := self.version) not in (*OLDER, VERSION):
            raise Error(f"This study uses format {version}, but Praxic reads {OLDER[0]} to {VERSION}. "
                        f"Activate a Praxic environment that supports format {version}")
        # The unmerged adapter prototype also used 12, for a different schema without tags.
        if version == WITH_TAGS and any(row["name"] == "machine" for row in self.db.execute("PRAGMA table_info(pool)")):
            self.db.close()
            raise Error("This study uses the machine adapter prototype's format 12. "
                        "Open it with the version that created it")
        if version in (12, 13) and any(row["name"] == "followed" for row in self.db.execute("PRAGMA table_info(data)")):
            self.db.close()
            raise Error(f"This study uses the decisions prototype's format {version}. "
                        "Open it with the version that created it")
        self.refresh()

    @property
    def version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def _create(self, schema):
        for statement in filter(str.strip, schema.split(";\n")):
            self.db.execute(statement)

    def require_current(self):
        """Mark a write or new batch before any older client can see it."""
        if self.version != VERSION:
            with self.edit():
                if (version := self.version) in OLDER:
                    if version < WITH_POOLS:
                        self._create(POOLS)
                    if version < WITH_TAGS:
                        self._create(TAGS)
                    if version < WITH_IMPORTS:
                        self._create(IMPORTED)
                    self.db.execute(f"PRAGMA user_version = {VERSION}")

    def _add_columns(self):
        """What a study of an older format lacks. Without another change this is undone again."""
        for table, column in (("data", "followed"), ("operation", "chosen"),
                              ("pool", "machine"), ("pool", "follower")):
            there = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
            if there and column not in there:  # formats before 11 have no table for pools yet
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")

    def _load(self):
        """Read everything. Call it inside a transaction."""
        self._seen = None  # if this is interrupted, the next look starts again
        self.loads += 1
        now = self._now()
        self.data, self.ops, self.rules = {}, {}, {}  # declared records, in the order of declaration
        self.op_ids = {}  # distinguishes a new operation after removal, even under the same name
        self.makers, self.users = {}, {}  # {data: (operation, port)}, {data: {operation: None}}
        self.inline = {}  # {value: the operation that it was written for}
        self.chosen = {}  # {decision: {operation that it chose, now or earlier: None}}
        self.about = {}  # {operation or template: {id of a rule about it: None}}
        self._runs = {row["id"]: row for row in self.db.execute(  # nobody can clean these away during a look
            "SELECT * FROM operation WHERE id IN (SELECT run FROM data)")}
        self._rank = itertools.count()
        for row in self.db.execute("SELECT * FROM data ORDER BY rowid"):
            row = {"followed": None, **dict(row)}  # an older format has no such column
            self.data[row["name"]] = {**row, "because": json.loads(row["because"]), "rank": next(self._rank),
                                      "followed": row["followed"] and json.loads(row["followed"])}
        for row in self.db.execute("SELECT * FROM operation WHERE happened IS NULL ORDER BY id"):
            self.op_ids[row["name"]] = row["id"]
            self._add(_declared(row["name"], row["does"], json.loads(row["inputs"]), json.loads(row["outputs"]),
                                dict(row).get("chosen")))
        for row in self.db.execute("SELECT * FROM rule ORDER BY id"):
            self._add_rule({**dict(row), **{k: json.loads(row[k]) for k in ("given", "pinned")}})
        self.tags, self.tagged = {}, {}  # {tag: {hidden, about}}, {data: {tag: {source}}}
        if self.version >= WITH_TAGS:
            for row in self.db.execute("SELECT * FROM tag ORDER BY name"):
                self.tags[row["name"]] = {"hidden": bool(row["hidden"]), "about": row["about"]}
            for row in self.db.execute("SELECT * FROM tagged ORDER BY data, tag"):
                self.tagged.setdefault(row["data"], {}).setdefault(row["tag"], set()).add(row["source"])
        self._seen = now

    def _now(self):
        return self.db.execute("PRAGMA data_version").fetchone()[0]

    def refresh(self, *, now=False):
        """Take in what another process wrote. Not during a look, unless it asks for it with ``now``."""
        if (now or not self._depth) and not self.db.in_transaction and self._seen != self._now():
            self.db.execute("BEGIN")
            try:
                self._load()
            finally:
                self.db.execute("COMMIT")

    @contextmanager
    def looking(self):
        """See one state of the graph in the whole block. Only ``edit`` can move on to a newer one."""
        self.refresh()
        self._depth += 1
        try:
            yield
        finally:
            self._depth -= 1

    @contextmanager
    def edit(self, *, pretend=False):
        """Keep all changes in the block, or none. Blocks can nest. ``pretend`` always undoes them."""
        if self.db.in_transaction:
            if not pretend:
                yield
                return
            self.db.execute("SAVEPOINT pretend")
            try:
                yield
            finally:
                self.db.execute("ROLLBACK TO pretend")
                self.db.execute("RELEASE pretend")
                self._load()
            return
        self.db.execute("BEGIN IMMEDIATE")
        done = False
        try:
            version = self.version
            if version and self._seen != self._now():
                self._load()
            if version in OLDER:
                self._add_columns()
            changes = self.db.total_changes
            yield
            if not pretend:
                changed = self.db.total_changes != changes or self.version != version
                if version in OLDER and changed:
                    self.require_current()
                self.db.execute("COMMIT" if changed or version not in OLDER else "ROLLBACK")
                done = True
        finally:
            if not done:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                self._seen = None
                if self.version:
                    self.refresh(now=True)

    @contextmanager
    def attempt(self):
        """A part of an ``edit`` that is undone completely if it fails, while the rest stays."""
        self.db.execute("SAVEPOINT attempt")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK TO attempt")
            self.db.execute("RELEASE attempt")
            self._load()
            self.loads -= 1  # nothing came in from elsewhere
            raise
        self.db.execute("RELEASE attempt")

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
            values = [json.dumps(v) if k in ("because", "followed") and v is not None else v
                      for k, v in fields.items()]
            self._change(f"UPDATE data SET {', '.join(f'{k} = ?' for k in fields)} WHERE name = ?", *values, name)
            self.data[name] = {**self.data[name], **fields}
        return self.data[name]

    def drop_data(self, name):
        self._change("DELETE FROM data WHERE name = ?", name)  # its tags go too
        del self.data[name]
        self.tagged.pop(name, None)

    # Tags

    def put_tag(self, name, **fields):
        """Declare a tag, or change these fields of it."""
        self.require_current()
        row = self.tags[name] = {"hidden": False, "about": "", **self.tags.get(name, {}), **fields}
        self._change("INSERT INTO tag (name, hidden, about) VALUES (?, ?, ?) ON CONFLICT (name) "
                     "DO UPDATE SET hidden = excluded.hidden, about = excluded.about",
                     name, int(row["hidden"]), row["about"])

    def drop_tag(self, name):
        self._change("DELETE FROM tag WHERE name = ?", name)
        del self.tags[name]
        for tags in self.tagged.values():
            tags.pop(name, None)

    def attach(self, data, tag, source=""):
        """Who says so matters: importing again only replaces what an import brought."""
        self._change("INSERT OR IGNORE INTO tagged (data, tag, source) VALUES (?, ?, ?)", data, tag, source)
        self.tagged.setdefault(data, {}).setdefault(tag, set()).add(source)

    def detach(self, data, tag, source=None):
        """Take off a tag, or only what one source said."""
        sources = self.tagged.get(data, {}).get(tag, set())
        for one in list(sources) if source is None else [source]:
            self._change("DELETE FROM tagged WHERE data = ? AND tag = ? AND source = ?", data, tag, one)
            sources.discard(one)
        if not sources:
            self.tagged.get(data, {}).pop(tag, None)

    def tags_of(self, data):
        return sorted(self.tagged.get(data, ()))

    # Declared operations

    def put_op(self, name, does, inputs, outputs, *, inline=(), chosen=None):
        inputs = {p: {"inline": d} if p in inline else d for p, d in inputs.items()}
        saved = self._change(
            "INSERT INTO operation (name, does, inputs, outputs, chosen) VALUES (?, ?, ?, ?, ?) ON CONFLICT (name) "
            "DO UPDATE SET does = excluded.does, inputs = excluded.inputs, outputs = excluded.outputs, "
            "chosen = excluded.chosen", name, does, json.dumps(inputs), json.dumps(outputs), chosen)
        if name in self.ops:
            self._forget(self.ops[name])
        else:
            self.op_ids[name] = saved.lastrowid
        return self._add(_declared(name, does, inputs, outputs, chosen))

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
        for port in op.get("inline", ()):
            self.inline[op["inputs"][port]] = op["name"]
        if by := op.get("chosen"):
            self.chosen.setdefault(by, {})[op["name"]] = None
        return op

    def _forget(self, op):
        for data in op["outputs"].values():
            self.makers.pop(data, None)
        for data in op["inputs"].values():
            self.users[data].pop(op["name"], None)
        for port in op.get("inline", ()):
            self.inline.pop(op["inputs"][port], None)
        if by := op.get("chosen"):
            self.chosen[by].pop(op["name"], None)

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

    def run_named(self, name):
        """The key of a run that was recorded under this name, or None."""
        row = self.db.execute("SELECT id FROM operation WHERE name = ?", (f"run {name}",)).fetchone()
        return row and row[0]

    def add_run(self, does, inputs, outputs, facts, name=None):
        if name:
            if old := self.run_named(name):
                return old
            name = f"run {name}"
        return self._change(
            "INSERT INTO operation (name, does, inputs, outputs, happened) VALUES (?, ?, ?, ?, ?)",
            name, does, *map(json.dumps, (inputs, outputs, facts))).lastrowid

    def add_log(self, key, log):
        """Attach the log of a run that came without it. Nothing else about a run ever changes."""
        run = self.run(key)
        if "log_copy" not in run["facts"]:
            facts = {**run["facts"], "log_copy": log}
            self._change("UPDATE operation SET happened = ? WHERE id = ?",
                         json.dumps({**facts, "finished": run["finished"]}), key)
            self._runs[key] = {**run, "facts": facts}

    # Imports

    def imported(self):
        """{name: what the last import brought}. Before format 13 this was not recorded."""
        if self.version < WITH_IMPORTS:
            return {}
        return {row["name"]: {"prefix": row["prefix"], "was": json.loads(row["was"]),
                               "withdrew": bool(row["withdrew"]), "taken": row["taken"]}
                 for row in self.db.execute("SELECT * FROM imported")}

    def put_imported(self, rows):
        """Replace all that is recorded."""
        self._change("DELETE FROM imported")
        for name, row in rows.items():
            self._change("INSERT INTO imported VALUES (?, ?, ?, ?, ?)",
                         name, row["prefix"], json.dumps(row["was"]), int(row["withdrew"]), row["taken"])

    def decided_here(self, name):
        """Whether this data counts was decided here, so no import may change that."""
        if self.version >= WITH_IMPORTS:
            self._change("UPDATE imported SET withdrew = 0 WHERE name = ?", name)

    def drop_unused_runs(self):
        used = {row["run"] for row in self.data.values()}
        self._runs = {key: run for key, run in self._runs.items() if key in used}
        return self._change(
            "DELETE FROM operation WHERE happened IS NOT NULL "
            "AND id NOT IN (SELECT run FROM data WHERE run IS NOT NULL)").rowcount


def _declared(name, does, inputs, outputs, chosen=None):
    inline = [p for p, d in inputs.items() if isinstance(d, dict)]
    names = {p: d["inline"] if isinstance(d, dict) else d for p, d in inputs.items()}
    return {"name": name, "does": does, "kind": "execute" if does.startswith(TEMPLATE) else does,
            "inputs": names, "outputs": dict(outputs), **({"inline": inline} if inline else {}),
            **({"chosen": chosen} if chosen else {})}


def _happened(row):
    facts = json.loads(row["happened"])
    return {"id": row["id"], "origin": row["name"], "recipe": row["does"], "inputs": json.loads(row["inputs"]),
            "outputs": json.loads(row["outputs"]), "facts": facts, "finished": facts.pop("finished")}


def change(method):
    """Run a method inside ``edit``, so what it reads cannot change before it writes."""
    @functools.wraps(method)
    def locked(self, *args, **options):
        with self.edit():
            return method(self, *args, **options)
    return locked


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
