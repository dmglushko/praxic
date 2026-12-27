"""The two kinds of records that a study consists of, and nothing else.

**Data** is a name with contents. **An operation** turns inputs into outputs.

An operation is *declared* or it has *happened*. Both have the same fields. A
declared one refers to data by name, so it means whatever those names stand for
now. One that happened refers to exact contents, so it never changes. Putting
the present contents in place of the names turns the first into the second, and
comparing the two says whether a result is up to date.

Everything else is one of these two:

- A template is data, as any other program.
- A run is an operation that happened.
- "Threads do not matter for the solution, because of this claim" is an operation.
  It takes the claim, the command and the program it was said about. When
  it happened, these were pinned like the inputs of any run.

Praxic gives such records names with a space, which no researcher can choose.

Declared records are held in memory and written through to SQLite. Operations
that happened stay in the database and are read when needed.
"""

import itertools
import json
import sqlite3
from contextlib import contextmanager

from .store import Error

VERSION = 6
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
    lean TEXT,                            -- optional Lean proposition of a claim
    about TEXT NOT NULL DEFAULT '',
    withdrawn TEXT,                       -- the reason, or NULL
    stamp TEXT,                           -- cache: the digest of the file at `path`, and when it holds
    CHECK (path IS NULL OR content IS NULL)
) STRICT;
CREATE INDEX data_run ON data (run);
CREATE TABLE operation (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE,       -- one that happened needs none, but importing twice must be harmless
    does TEXT NOT NULL,     -- declared: a template by name. Happened: its digest. Or judgment, lean, ...
    inputs TEXT NOT NULL,   -- {port: name of data}, or {port: digest[/file name]} once it happened
    outputs TEXT NOT NULL,  -- {port: name of data}, or {port: digest}
    happened TEXT           -- when, where and how, or who judged. NULL if only declared
) STRICT;
CREATE INDEX operation_does ON operation (does) WHERE happened IS NOT NULL;
"""
_DATA = ("name", "kind", "path", "content", "run", "because", "lean", "about", "withdrawn", "stamp")
TEMPLATE = "template "


def hidden(name):
    """Whether Praxic chose this name for a record of its own."""
    return " " in name


def exact(digest, file=None):
    """An input of an operation that happened. The file name is there only if it counts."""
    return digest and (f"{digest}/{file}" if file else digest)


def split(ref):
    """(digest, file name or None)"""
    key, _, file = (ref or "").partition("/")
    return key or None, file or None


class Records:
    """Data and operations, in memory and on disk."""

    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        if self._version() == 0:
            with self.edit():
                if self._version() == 0:  # nobody else was faster
                    for statement in filter(str.strip, SCHEMA.split(";\n")):
                        self.db.execute(statement)
                    self.db.execute(f"PRAGMA user_version = {VERSION}")
        if (version := self._version()) != VERSION:
            raise Error(f"This study uses format {version}, but Praxic expects {VERSION}")
        self._load()

    def _version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def _load(self):
        self._seen = self.db.execute("PRAGMA data_version").fetchone()[0]
        self.data, self.ops = {}, {}  # declared records by name, in the order of declaration
        self.makers, self.users = {}, {}  # {data: (operation, port)}, {data: {operation: None}}
        self.about = {}  # {operation or template: {rule about it: None}}
        self._runs = {}
        self._rank = itertools.count()
        for row in self.db.execute("SELECT * FROM data ORDER BY rowid"):
            self.data[row["name"]] = {**dict(row), "because": json.loads(row["because"]), "rank": next(self._rank)}
        for row in self.db.execute("SELECT * FROM operation WHERE happened IS NULL ORDER BY id"):
            self._add(_declared(row["name"], row["does"], json.loads(row["inputs"]), json.loads(row["outputs"])))

    def refresh(self):
        """Take in what another process wrote."""
        if not self.db.in_transaction and self._seen != self.db.execute("PRAGMA data_version").fetchone()[0]:
            self._load()

    @contextmanager
    def edit(self):
        """Keep all changes in the block, or none. Blocks can nest."""
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if hasattr(self, "_seen") and self._seen != self.db.execute("PRAGMA data_version").fetchone()[0]:
                self._load()
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            if hasattr(self, "_seen"):
                self._load()
            raise
        self.db.execute("COMMIT")

    @contextmanager
    def pretend(self):
        """Undo all changes in the block."""
        self.db.execute("SAVEPOINT pretend")
        try:
            yield
        finally:
            self.db.execute("ROLLBACK TO pretend")
            self.db.execute("RELEASE pretend")
            self._load()

    # Data

    def put_data(self, name, **fields):
        """Declare data, or change these fields of it."""
        row = {**(self.data.get(name) or {**dict.fromkeys(_DATA), "name": name, "because": {}, "about": "",
                                            "rank": next(self._rank)}),
               **fields}
        values = [json.dumps(row[k]) if k == "because" else row[k] for k in _DATA]
        changes = ", ".join(f"{k} = excluded.{k}" for k in _DATA[1:])
        self.db.execute(f"INSERT INTO data ({', '.join(_DATA)}) VALUES ({', '.join('?' * len(_DATA))}) "
                        f"ON CONFLICT (name) DO UPDATE SET {changes}", values)
        self.data[name] = row
        return row

    def drop_data(self, name):
        self.db.execute("DELETE FROM data WHERE name = ?", (name,))
        del self.data[name]

    # Declared operations

    def put_op(self, name, does, inputs, outputs):
        self.db.execute(
            "INSERT INTO operation (name, does, inputs, outputs) VALUES (?, ?, ?, ?) ON CONFLICT (name) "
            "DO UPDATE SET does = excluded.does, inputs = excluded.inputs, outputs = excluded.outputs",
            (name, does, json.dumps(inputs), json.dumps(outputs)))
        if name in self.ops:
            self._forget(self.ops[name])
        return self._add(_declared(name, does, inputs, outputs))

    def drop_op(self, name):
        self.db.execute("DELETE FROM operation WHERE name = ? AND happened IS NULL", (name,))
        self._forget(self.ops.pop(name))

    def _add(self, op):
        self.ops[op["name"]] = op
        for port, data in op["outputs"].items():
            self.makers[data] = op["name"], port
        for data in op["inputs"].values():
            self.users.setdefault(data, {})[op["name"]] = None
        if op["kind"] == "rule":
            self.about.setdefault(op["rule"]["of"], {})[op["name"]] = None
        return op

    def _forget(self, op):
        for data in op["outputs"].values():
            self.makers.pop(data, None)
        for data in op["inputs"].values():
            self.users[data].pop(op["name"], None)
        if op["kind"] == "rule":
            self.about[op["rule"]["of"]].pop(op["name"], None)

    # Operations that happened

    def run(self, key):
        if key not in self._runs:
            self._runs[key] = _happened(
                self.db.execute("SELECT * FROM operation WHERE id = ?", (key,)).fetchone())
        return self._runs[key]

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
        return self.db.execute(
            "INSERT INTO operation (name, does, inputs, outputs, happened) VALUES (?, ?, ?, ?, ?)",
            (name, does, *map(json.dumps, (inputs, outputs, facts)))).lastrowid

    def drop_unused_runs(self):
        self._runs = {}
        return self.db.execute(
            "DELETE FROM operation WHERE happened IS NOT NULL "
            "AND id NOT IN (SELECT run FROM data WHERE run IS NOT NULL)").rowcount


def _declared(name, does, inputs, outputs):
    kind = ("execute" if does.startswith(TEMPLATE) else "rule" if hidden(does) else does)
    op = {"name": name, "does": does, "kind": kind, "inputs": inputs, "outputs": outputs}
    if kind == "rule":
        op["rule"] = _parse(does, inputs)
    return op


def _happened(row):
    facts = json.loads(row["happened"])
    return {"id": row["id"], "recipe": row["does"], "inputs": json.loads(row["inputs"]),
            "outputs": json.loads(row["outputs"]), "facts": facts, "finished": facts.pop("finished")}


# Rules ------------------------------------------------------------------------
#
# What a rule does is a sentence: "ignore threads for solution of template solve".
# Its inputs are the claim and what the claim was made for.


def rule(depends, input, output, of, claim, command, given):
    """(name, does, inputs) of the operation that says whether an input matters."""
    does = f"{'depend' if depends else 'ignore'} {input} for {output} of {of}"
    if claim is None:
        return f"rule: {does}", does, {}
    said = ",".join(f"{p}={d}" for p, d in sorted(given.items())) or "anything"
    return (f"rule: {does} because {claim} given {said}", does,
            {"because": claim, **({"command": command} if command else {}),
             **{f"given {p}": d for p, d in given.items()}})


def _parse(does, inputs):
    verb, input, _, output, _, of = does.split(" ", 5)
    return {"depends": verb == "depend", "input": input, "output": output, "of": of,
            "claim": inputs.get("because"),
            "given": {p[6:]: d for p, d in inputs.items() if p.startswith("given ")}}
