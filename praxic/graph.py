"""The logical graph: data, operations, and which output depends on which input.

Everything a researcher declares lives in one SQLite file, next to one record
per run that a result came from. There is no log of edits. Whether a result is
up to date is worked out on request by comparing its run with the graph.
"""

import json
import os
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import contextmanager
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath

from .links import Links
from .store import Blobs, Error, digest, dumps, hash_file

VERSION = 5
SCHEMA = """
-- Data is a name and contents. The contents are a file of the researcher at
-- `path`, or a stored copy named `content`, or they come from an operation.
CREATE TABLE data (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('file', 'claim')),
    path TEXT,
    content TEXT,    -- digest of a stored copy. For a claim, of its statement
    lean TEXT,       -- optional Lean proposition of a claim
    about TEXT NOT NULL DEFAULT '',
    withdrawn TEXT,  -- the reason, or NULL
    CHECK (path IS NULL OR content IS NULL)
) STRICT;
CREATE TABLE template (
    name TEXT PRIMARY KEY,
    argv TEXT NOT NULL,
    inputs TEXT NOT NULL,     -- {input: path, own, value or hidden}, how the command gets it
    files TEXT NOT NULL,      -- {input: file name in the run directory}, for each path that is not own
    outputs TEXT NOT NULL,    -- {output: file name}
    resources TEXT NOT NULL,
    about TEXT NOT NULL DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0  -- 1: kept only for the operations that use it
) STRICT;
CREATE TABLE operation (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('execute', 'lean', 'judgment')),
    template TEXT REFERENCES template,
    who TEXT,
    CHECK ((kind = 'execute') = (template IS NOT NULL))
) STRICT;
CREATE INDEX operation_template ON operation (template);
CREATE TABLE input (
    operation INTEGER NOT NULL REFERENCES operation ON DELETE CASCADE,
    port TEXT NOT NULL,
    data INTEGER NOT NULL REFERENCES data,
    PRIMARY KEY (operation, port)
) STRICT;
CREATE INDEX input_data ON input (data);
CREATE TABLE output (
    data INTEGER PRIMARY KEY REFERENCES data ON DELETE CASCADE,
    operation INTEGER NOT NULL REFERENCES operation ON DELETE CASCADE,
    port TEXT NOT NULL,
    UNIQUE (operation, port)
) STRICT;
-- What someone said about one output and one input, for a template or for one
-- operation. Without a statement an output depends on an input. The whole map
-- of an operation is never stored. See links.py.
CREATE TABLE statement (
    id INTEGER PRIMARY KEY,
    template TEXT REFERENCES template ON DELETE CASCADE,
    operation INTEGER REFERENCES operation ON DELETE CASCADE,
    output TEXT NOT NULL,
    input TEXT NOT NULL,
    depends INTEGER NOT NULL CHECK (depends IN (0, 1)),
    claim INTEGER REFERENCES data ON DELETE CASCADE,  -- why not, or why the input can be trusted
    given TEXT NOT NULL,    -- {input: [data, digest]}: the claim was made for these contents
    recipe TEXT NOT NULL,   -- and for this command
    stamped INTEGER NOT NULL DEFAULT 0,  -- 1: written by use(), for an input marked irrelevant
    CHECK ((template IS NULL) != (operation IS NULL)),
    CHECK (depends OR claim IS NOT NULL)
) STRICT;
CREATE INDEX statement_template ON statement (template);
CREATE INDEX statement_operation ON statement (operation);
CREATE INDEX statement_claim ON statement (claim);
CREATE TABLE run (
    id INTEGER PRIMARY KEY,
    recipe TEXT NOT NULL,
    inputs TEXT NOT NULL,     -- {port: digest} of every input, also ignored ones
    files TEXT NOT NULL,      -- {port: file name} the command saw, for each path
    outputs TEXT NOT NULL,    -- {port: digest}
    facts TEXT NOT NULL,      -- where and how it ran, or who judged
    finished REAL NOT NULL,
    origin TEXT UNIQUE        -- batch and task, so importing twice is harmless
) STRICT;
CREATE INDEX run_recipe ON run (recipe);
CREATE TABLE result (
    data INTEGER PRIMARY KEY REFERENCES output ON DELETE CASCADE,
    run INTEGER NOT NULL REFERENCES run,
    port TEXT NOT NULL,
    because TEXT NOT NULL DEFAULT '{}'  -- {input: name of the claim that allowed another one}
) STRICT;
CREATE TABLE seen (path TEXT PRIMARY KEY, stamp TEXT NOT NULL, digest TEXT NOT NULL) STRICT;
"""

# States, from the most to the least serious.
WITHDRAWN = "withdrawn"
UNSUPPORTED = "unsupported"
MISSING = "missing"
NOT_RUN = "not run"
REVIEW = "needs review"
OUT_OF_DATE = "out of date"
WAITING = "waiting"
ASSUMED = "assumed"  # a claim that nothing supports. Fine, but not established
CURRENT = "current"
FINE = {CURRENT, ASSUMED}

# How a resource changes what a command does. More memory or time does not.
_COUNTED = {"cores": 1, "gpus": 0, "nodes": 1, "ranks": 1}  # with their defaults
_CANNOT_WRITE = {sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN}

_NAME = re.compile(r"[^\s{}=:,][^\s{}=,]*")


def text_of(value):
    """How a command sees a value: strings as they are, anything else as JSON."""
    return value if isinstance(value, str) else dumps(value)


def check_name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise Error(f"Invalid name {name!r}. Leave out spaces, commas, '=' and braces")
    return name


class Graph:
    FINE = FINE

    def __init__(self, root, *, create=False):
        self.root = Path(root).resolve()
        self.home = self.root / ".praxic"
        path = self.home / "study.db"
        if create:
            self.home.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            raise Error(f"No study in {self.root}. Create one with: praxic init")
        self.blobs = Blobs(self.home / "blobs")
        # Transactions are explicit. See edit().
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.seen = {}  # file digests that a read-only study cannot store
        if self._version() == 0:
            with self.edit():
                if self._version() == 0:  # nobody else was faster
                    for statement in _statements(SCHEMA):
                        self.db.execute(statement)
                    self.db.execute(f"PRAGMA user_version = {VERSION}")
        if (version := self._version()) != VERSION:
            raise Error(f"This study uses format {version}, but Praxic expects {VERSION}")

    def _version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def edit(self):
        """Keep all changes in the block, or none. Blocks can nest."""
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def _all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def _one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    # Data -----------------------------------------------------------------

    def _find(self, name):
        return self._one("SELECT * FROM data WHERE name = ?", name)

    def data(self, name):
        row = self._find(name)
        if row is None:
            raise Error(f"There is no data named {name!r}")
        return row

    def _put(self, name, kind, **fields):
        """Declare data, or change what is declared under the same name."""
        check_name(name)
        fields = {k: v for k, v in fields.items() if v is not None}
        if "path" in fields:
            fields["content"] = None
        elif "content" in fields:
            fields["path"] = None
        with self.edit():
            old = self._find(name)
            if old is None:
                if self._one("SELECT 1 FROM operation WHERE name = ?", name):
                    raise Error(f"{name!r} is already an operation")
                self.db.execute("INSERT INTO data (name, kind) VALUES (?, ?)", (name, kind))
            elif old["kind"] != kind:
                raise Error(f"{name!r} is already a {old['kind']}")
            elif kind != "claim" and self.producer(old["id"]):
                raise Error(f"{name!r} is produced by an operation")
            if fields:
                changes = ", ".join(f"{key} = ?" for key in fields)
                self.db.execute(f"UPDATE data SET {changes} WHERE name = ?", (*fields.values(), name))
        return name

    def file(self, name, path=None, *, about=None):
        """A file that already exists. Its current bytes count, not a saved version.

        A relative path stays relative, also outside the study. So a study can
        move together with the files next to it.
        """
        path = Path(path or name)
        full = path if path.is_absolute() else self.root / path
        if not full.is_file():
            raise Error(f"No file at {full}")
        return self._put(name, "file", path=self._stored(full, path.is_absolute()), about=about)

    def _stored(self, full, absolute=False):
        """The path to remember for a file."""
        full = full.resolve()
        if absolute and not full.is_relative_to(self.root):
            return str(full)
        return os.path.relpath(full, self.root)

    def value(self, name, value, *, about=None):
        """A small file that Praxic keeps: a string as it is, anything else as JSON."""
        check_name(name)
        return self._put(name, "file", content=self.blobs.put(text_of(value)), about=about)

    def contents(self, row, limit=None):
        """The contents of data that Praxic keeps, as text to show or None if they are lost."""
        try:
            with open(self.blobs.path(row["content"]), "rb") as source:
                return source.read(limit).decode(errors="replace")
        except FileNotFoundError:
            return None

    def claim(self, name, text, *, lean=None, about=None):
        """A statement. It is an assumption until a judgment or a proof produces it."""
        if not isinstance(text, str) or not text.strip():
            raise Error("A claim needs a statement")
        check_name(name)
        return self._put(name, "claim", content=self.blobs.put(text), lean=lean, about=about)

    def withdraw(self, name, reason):
        if not reason or not reason.strip():
            raise Error("Say why you withdraw it")
        with self.edit():
            affected = self.affects(name)  # before the claims it carries stop counting
            self.db.execute("UPDATE data SET withdrawn = ? WHERE name = ?", (reason, name))
        return affected

    def restore(self, name):
        self.data(name)
        with self.edit():
            self.db.execute("UPDATE data SET withdrawn = NULL WHERE name = ?", (name,))

    # Templates and operations ------------------------------------------------

    def _operation(self, name):
        row = self._one("SELECT * FROM operation WHERE name = ?", name)
        if row is None:
            raise Error(f"There is no operation named {name!r}")
        return row

    def producer(self, data):
        return self._one(
            "SELECT p.*, o.port FROM output o JOIN operation p ON p.id = o.operation "
            "WHERE o.data = ?",
            data,
        )

    def inputs(self, operation):
        """{port: data row}"""
        rows = self._all(
            "SELECT i.port, d.* FROM input i JOIN data d ON d.id = i.data "
            "WHERE i.operation = ? ORDER BY i.rowid",
            operation,
        )
        return {r["port"]: r for r in rows}

    def outputs(self, operation):
        rows = self._all(
            "SELECT o.port, d.* FROM output o JOIN data d ON d.id = o.data "
            "WHERE o.operation = ? ORDER BY o.rowid",
            operation,
        )
        return {r["port"]: r for r in rows}

    def _connect(self, name, kind, inputs, outputs, *, template=None, who=None):
        """Create an operation, or replace the inputs of the one with this name."""
        check_name(name)
        if self._find(name):
            raise Error(f"{name!r} is already data")
        old = self._one("SELECT * FROM operation WHERE name = ?", name)
        if old and old["kind"] != kind:
            raise Error(f"{name!r} is already a {old['kind']} operation")
        if old:
            op = old["id"]
            self.db.execute(
                "UPDATE operation SET template = ?, who = ? WHERE id = ?", (template, who, op)
            )
            self.db.execute("DELETE FROM input WHERE operation = ?", (op,))
        else:
            op = self.db.execute(
                "INSERT INTO operation (name, kind, template, who) VALUES (?, ?, ?, ?)",
                (name, kind, template, who),
            ).lastrowid
        for port, source in inputs.items():
            self.db.execute(
                "INSERT INTO input VALUES (?, ?, ?)", (op, port, self.data(source)["id"])
            )
        known = {r["name"]: r for r in self.outputs(op).values()}
        for port, target in outputs.items():
            row = known.pop(target, None)
            if row and row["port"] == port:
                continue
            row = self.data(target)
            maker = self.producer(row["id"])
            if maker:
                raise Error(f"{target!r} is already produced by {maker['name']!r}")
            if row["path"] or row["kind"] == "file" and row["content"]:
                raise Error(f"{target!r} is an existing file. Choose another name for the output")
            self.db.execute("INSERT INTO output VALUES (?, ?, ?)", (row["id"], op, port))
        for row in known.values():
            self._disown(row)
        ids = [self.data(t)["id"] for t in outputs.values()]
        self._drop_statements("operation", op, inputs, outputs)
        self._sweep_templates()
        return op, ids

    def _disown(self, row):
        """An operation stopped producing this. A claim becomes an assumption again."""
        if row["kind"] == "claim":
            self.db.execute("DELETE FROM output WHERE data = ?", (row["id"],))
        elif self._one("SELECT 1 FROM input WHERE data = ?", row["id"]):
            raise Error(f"{row['name']!r} would lose its producer, but other operations use it")
        else:
            self.db.execute("DELETE FROM data WHERE id = ?", (row["id"],))

    # What depends on what --------------------------------------------------------

    def ignore(self, input, *, because, given, template=None, operation=None, outputs=None, preview=False):
        """Say that outputs do not depend on an input, because of a claim.

        For a template this holds for all its operations, also later ones. For
        one operation it replaces what the template says about this input.
        ``outputs`` lists the outputs, by default all.

        ``given`` names the inputs that the claim was made for, usually the
        program, as ``{input: data}``. If their contents or the command change,
        the claim stops counting until you ``confirm`` it. Use ``{}`` for a
        claim that holds whatever the other inputs are.

        ``preview`` changes nothing and returns which results it would reach.
        """
        return self._say(0, input, because, given, template, operation, outputs, preview=preview)

    def depend(self, input, *, because=None, given=None, template=None, operation=None, outputs=None,
               preview=False):
        """Say that outputs do depend on an input. That is the default.

        For an operation this replaces what its template says. For a template
        it takes back earlier statements. With ``because``, a claim vouches for
        the input, like "the solver is correct" for the code. Tracing then goes
        to the claim, but it never allows reuse.
        """
        if because is None and given is not None:
            raise Error("Only a claim is made for something. Name it, or leave out what is given")
        return self._say(1, input, because, given, template, operation, outputs, preview=preview)

    def inherit(self, input, *, operation, outputs=None):
        """Forget what an operation says about an input. Its template counts again."""
        with self.edit():
            _, op, made = self._place(input, None, operation, outputs)
            for output in made:
                self.db.execute("DELETE FROM statement WHERE operation = ? AND output = ? AND input = ?",
                                (op["id"], output, input))
        return self.map(operation=operation)

    def _place(self, input, template, operation, outputs):
        """(spec, operation, outputs) that a statement is about."""
        if (template is None) == (operation is None):
            raise Error("Name either a template or an operation")
        outputs = [outputs] if isinstance(outputs, str) else outputs
        if template is not None:
            spec, op = self.template_spec(template), None
            known, made = spec["inputs"], spec["outputs"]
        else:
            spec, op = None, self._operation(operation)
            known, made = self.inputs(op["id"]), self.outputs(op["id"])
            known = {**known, **{p.partition("/")[0] + "/": None for p in known if "/" in p}}
        owner = template or operation
        if input not in known:
            raise Error(f"{owner!r} has no input {input!r}. It has {', '.join(known)}")
        for port in outputs or ():
            if port not in made:
                raise Error(f"{owner!r} has no output {port!r}. It has {', '.join(made)}")
        return spec, op, list(outputs or made)

    def _say(self, depends, input, because, given, template, operation, outputs, *, preview=False):
        if preview:
            self.db.execute("SAVEPOINT preview")
            try:
                return {"preview": True, **self._say(
                    depends, input, because, given, template, operation, outputs)}
            finally:
                self.db.execute("ROLLBACK TO preview")
                self.db.execute("RELEASE preview")
        return {"depends": bool(depends), **self._effect(input, *self._write(depends, input, because, given, template, operation, outputs))}

    def _write(self, depends, input, because, given, template, operation, outputs, *, stamped=0):
        with self.edit():
            spec, op, outputs = self._place(input, template, operation, outputs)
            claim = because and self.data(because)
            if claim and claim["kind"] != "claim":
                raise Error(f"{because!r} is a {claim['kind']}. Only a claim can be the reason")
            if not depends and not claim:
                raise Error("Say because of which claim")
            pins = self._given(given, input, depends, spec, op) if claim else {}
            recipe = self.recipe(op) if op else self._recipe(spec)
            column, owner = ("operation", op["id"]) if op else ("template", template)
            for output in outputs:
                place = (owner, output, input)
                where = f"WHERE {column} = ? AND output = ? AND input = ?"
                old = self._all(f"SELECT * FROM statement {where}", *place)
                if claim is None:
                    self.db.execute(f"DELETE FROM statement {where}", place)
                else:
                    self.db.execute(f"DELETE FROM statement {where} AND (depends != ? OR claim IS NULL)",
                                    (*place, depends))
                    names = {p: name for p, (name, _) in pins.items()}
                    if same := [r for r in old if (r["depends"], r["claim"]) == (depends, claim["id"])
                                and {p: n for p, (n, _) in json.loads(r["given"]).items()} == names]:
                        # Saying it again, as a script does, is not a new look at the claim.
                        self.db.execute("UPDATE statement SET stamped = MIN(stamped, ?) WHERE id = ?",
                                        (stamped, same[0]["id"]))
                        continue
                if claim or op:
                    self.db.execute(
                        f"INSERT INTO statement ({column}, output, input, depends, claim, given, recipe, "
                        "stamped) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (*place, depends, claim and claim["id"], dumps(pins), recipe, stamped))
        return claim, template, op, outputs

    def _given(self, given, input, depends, spec, op):
        """{input: [data, digest]} that a claim is made for."""
        if given is None:
            raise Error("Say which inputs the claim was made for, usually the program, like "
                        "code=solver.py. Or say that it holds whatever they are")
        if not isinstance(given, dict):
            given = dict.fromkeys([given] if isinstance(given, str) else given)
        known, pins = self.inputs(op["id"]) if op else spec["inputs"], {}
        for port, source in given.items():
            if port not in known or port.endswith("/"):
                raise Error(f"There is no single input {port!r} that a claim can be made for")
            if port == input and not depends:
                raise Error(f"{port!r} cannot be ignored and also be what the claim was made for")
            if source is None and not op:
                raise Error(f"Say for which {port} the claim was made, like {port}=DATA")
            row = self.data(source) if source is not None else known[port]
            key = self.digest_of(row)
            if key is None:
                raise Error(f"{row['name']!r} has no contents yet, so no claim can be made for it")
            pins[port] = [row["name"], key]
        return pins

    def _effect(self, input, claim, template, op, outputs):
        """Which results a statement reaches, and why it does not count for others."""
        links, reaches, others = Links(self), [], {}
        ops = [op] if op else self._all("SELECT * FROM operation WHERE template = ? ORDER BY id", template)
        for one in ops:
            for port, row in self.outputs(one["id"]).items():
                if port not in outputs:
                    continue
                for edge in links.edges(row["id"]):
                    if edge.port != input and not (input.endswith("/") and edge.port.startswith(input)):
                        continue
                    if op is None and edge.source == "operation":
                        others[row["name"]] = f"{one['name']} says something else"
                    elif claim and claim["id"] in dict(edge.unused):
                        others[row["name"]] = dict(edge.unused)[claim["id"]]
                    elif claim and all(r["claim"] != claim["id"]
                                       for r in links.said(one, port, edge.port)[1]):
                        others[row["name"]] = f"{edge.port} has a statement of its own"
                    elif row["name"] not in reaches:
                        reaches.append(row["name"])
        return {"input": input, "outputs": list(outputs), **({"claim": claim["name"]} if claim else {}),
                "of": template or op["name"],
                "counts_for": [n for n in reaches if n not in others], "not_for": others}

    def _drop_statements(self, column, owner, inputs, outputs):
        """Forget statements about inputs or outputs that are gone."""
        folders = {p.partition("/")[0] + "/" for p in inputs if "/" in p}
        for row in self._all(f"SELECT * FROM statement WHERE {column} = ?", owner):
            if (row["input"] not in {*inputs, *folders} or row["output"] not in outputs
                    or not json.loads(row["given"]).keys() <= set(inputs)):
                self.db.execute("DELETE FROM statement WHERE id = ?", (row["id"],))

    def map(self, name=None, *, template=None, operation=None):
        """Which output depends on which input, as a table.

        For an operation, or for the operation behind a result, this is what
        counts now. For a template it is what it hands down.
        """
        if name is not None:
            if row := self._find(name):
                maker = self.producer(row["id"])
                if maker is None:
                    raise Error(f"Nothing produces {name!r}, so it has no map")
                operation = maker["name"]
            elif self._one("SELECT 1 FROM template WHERE name = ?", name):
                template = name
            else:
                operation = name
        if (template is None) == (operation is None):
            raise Error("Name either a template or an operation")
        table = {}
        if template is not None:
            spec = self.template_spec(template)
            rows = Links(self)._statements("template", template)
            for output in spec["outputs"]:
                for port in spec["inputs"]:
                    said = rows.get((output, port), [])
                    table.setdefault(output, {})[port] = {
                        "depends": all(r["depends"] for r in said),
                        **({"because": [self._reason(r) for r in said]} if said else {})}
            return {"template": template, "map": table}
        op, links = self._operation(operation), Links(self)
        for output, row in self.outputs(op["id"]).items():
            for edge in links.edges(row["id"]):
                claim = edge.follows != edge.input
                table.setdefault(output, {})[edge.port] = {
                    "depends": not edge.ignored,
                    **({"because": [{"claim": links.row(edge.follows)["name"]}]} if claim else {}),
                    **({"said_by": edge.source} if edge.source else {}),
                    **({"does_not_count": self._unused(edge, links)} if edge.unused else {})}
        return {"operation": operation, **({"template": op["template"]} if op["template"] else {}),
                "map": table}

    def _reason(self, row):
        given = {p: name for p, (name, _) in row["given"].items()}
        return {"claim": self._names([row["claim"]])[row["claim"]], **({"given": given} if given else {})}

    @staticmethod
    def _unused(edge, links):
        return [{"claim": links.row(key)["name"], "why": why} for key, why in edge.unused]

    def _outdated(self, claim=None):
        """Statements made for contents or a command that have changed since."""
        found = []
        for row in self._all("SELECT * FROM statement WHERE claim IS NOT NULL ORDER BY id"):
            if claim not in (None, row["claim"]):
                continue
            given, now = json.loads(row["given"]), {}
            for port, (name, _) in given.items():
                source = self._find(name)
                now[port] = [name, source and self.digest_of(source)]
            if any(key is None for _, key in now.values()):
                continue  # nothing to look at. Say it again for something that exists
            if row["template"] is not None:
                recipe = self._recipe(self.template_spec(row["template"]))
            else:
                recipe = self.recipe(self._one("SELECT * FROM operation WHERE id = ?", row["operation"]))
            if now != given or recipe != row["recipe"]:
                found.append((row, now, recipe))
        return found

    # Removing ------------------------------------------------------------------------

    def _sweep_templates(self):
        """A deleted template goes for good with its last operation."""
        self.db.execute("DELETE FROM template WHERE deleted AND name NOT IN "
                        "(SELECT template FROM operation WHERE template IS NOT NULL)")

    def remove_template(self, name):
        """Allow no new operations. It disappears when no operation uses it any more."""
        self.template_spec(name)
        with self.edit():
            self.db.execute("UPDATE template SET deleted = 1 WHERE name = ?", (name,))
            self._sweep_templates()
        users = [r[0] for r in self._all("SELECT name FROM operation WHERE template = ? ORDER BY id", name)]
        return {"template": name, "kept_for": users}

    def remove(self, name, *, cascade=False):
        """Remove data or an operation. Everything that needs it must go too."""
        with self.edit():
            doomed_data, doomed_ops, todo = {}, {}, []
            row = self._find(name)
            todo.append(("data", row["id"]) if row else ("operation", self._operation(name)["id"]))
            while todo:
                kind, key = todo.pop()
                if kind == "data" and key not in doomed_data:
                    doomed_data[key] = self._one("SELECT name FROM data WHERE id = ?", key)["name"]
                    users = "SELECT operation FROM input WHERE data = ? "
                    users += "UNION SELECT operation FROM output WHERE data = ?"
                    todo += [("operation", r[0]) for r in self._all(users, key, key)]
                elif kind == "operation" and key not in doomed_ops:
                    op = self._one("SELECT name FROM operation WHERE id = ?", key)
                    doomed_ops[key] = op["name"]
                    # Claims outlive their judgment or proof and become assumptions.
                    todo += [
                        ("data", r["id"])
                        for r in self.outputs(key).values()
                        if r["kind"] != "claim"
                    ]
            names = sorted([*doomed_data.values(), *doomed_ops.values()])
            if not cascade:
                for row in self._all(
                    "SELECT s.*, p.name FROM statement s LEFT JOIN operation p ON p.id = s.operation "
                    f"WHERE s.claim IN ({','.join('?' * len(doomed_data))})", *doomed_data):
                    if row["operation"] not in doomed_ops:
                        raise Error(f"{name!r} is a reason in the map of {row['template'] or row['name']!r}")
            if len(names) > 1 and not cascade:
                raise Error(f"This also removes {', '.join(n for n in names if n != name)}")
            # Without its claim an operation's own statement still replaces the template's.
            self.db.executemany(
                "UPDATE statement SET depends = 1, claim = NULL, given = '{}' "
                "WHERE claim = ? AND operation IS NOT NULL", [(k,) for k in doomed_data])
            self.db.executemany("DELETE FROM operation WHERE id = ?", [(k,) for k in doomed_ops])
            self.db.executemany("DELETE FROM data WHERE id = ?", [(k,) for k in doomed_data])
            self._sweep_templates()
        return names

    # Walking the graph -------------------------------------------------------

    def _upstream(self, ids, links=None):
        """These data and all data above them, through real inputs and claims alike."""
        return self._reach(ids, (links or Links(self)).above)

    @staticmethod
    def _reach(ids, step):
        found, todo = set(ids), list(ids)
        while todo:
            for key in step(todo.pop()):
                if key not in found:
                    found.add(key)
                    todo.append(key)
        return found

    def _require_acyclic(self, ids):
        """Only real inputs can form a circle. See Links.evidence for claims."""
        links = Links(self)

        def used(key):
            op = links.maker(key)
            return links.inputs(op["id"]).values() if op else ()

        self._sorted({key: set(used(key)) for key in self._reach(ids, used)})

    def _order(self, ids, links):
        """Data ids with everything they need first."""
        return self._sorted({key: links.above(key) for key in ids})

    def _sorted(self, graph):
        try:
            return list(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            names = [self._one("SELECT name FROM data WHERE id = ?", k)["name"]
                     for k in reversed(exc.args[1])]
            raise Error("Nothing can depend on itself: " + " -> ".join(names)) from None

    def trace(self, name, *, levels=None):
        """What a result rests on. Goes to a claim where it speaks for an input."""
        start = self.data(name)
        links = Links(self, shallow=levels is not None)
        states = self.states([start["id"]], levels=levels, links=links)
        level, seen, steps = [start["id"]], {start["id"]: start}, {}
        assumptions, stopped, unchecked, depth = [], [], {}, 0
        while level:
            below = []
            for key in level:
                maker = self.producer(key)
                if maker is None:
                    assumptions.append(key)
                    continue
                if levels is not None and depth >= levels:
                    stopped.append(key)
                    continue
                followed, skipped, unused = [], [], []
                for edge in links.edges(key):
                    row = links.row(edge.follows)
                    followed.append(row["name"])
                    used = links.row(edge.input)["name"]
                    if edge.follows != edge.input:
                        skipped.append({"input": used, "because": row["name"]})
                    unused += [{"input": used, **item} for item in self._unused(edge, links)]
                    if row["id"] not in seen:
                        seen[row["id"]] = row
                        below.append(row["id"])
                steps[seen[key]["name"]] = {
                    "operation": maker["name"],
                    "kind": maker["kind"],
                    "rests_on": list(dict.fromkeys(followed)),
                    **({"skipped": skipped} if skipped else {}),
                    **({"does_not_count": unused} if unused else {}),
                }
                self._collect_environment(key, maker, unchecked)
            level, depth = below, depth + 1
        return {
            "data": name,
            "state": states[start["id"]]["state"],
            "assumptions": [self._brief(seen[k]) for k in assumptions],
            **({"stopped_at": [seen[k]["name"] for k in stopped]} if levels is not None else {}),
            "steps": steps,
            "environment_not_declared": unchecked,
        }

    def _collect_environment(self, key, maker, found):
        run = self.run_of(key)
        if maker["kind"] == "execute" and run:
            facts = run["facts"]
            label = f"{facts['program']['path']} ({facts['program']['digest'][:12]})"
            found.setdefault(f"{label} on {facts['host']}, {facts['cpu']}", []).append(
                self._one("SELECT name FROM data WHERE id = ?", key)["name"]
            )

    def _brief(self, row):
        result = {"name": row["name"], "kind": row["kind"]}
        if row["path"]:
            result["path"] = row["path"]
        else:
            result["contents"] = self.contents(row)
        for key in ("about", "withdrawn"):
            if row[key]:
                result[key] = row[key]
        return result

    def assumptions(self):
        """Every assumption in the study: data that something rests on and nothing produces."""
        links = Links(self)
        used = {e.follows for r in self._all("SELECT data FROM output") for e in links.edges(r["data"])}
        rows = self._all("SELECT * FROM data WHERE id NOT IN (SELECT data FROM output) ORDER BY name")
        return [self._brief(r) for r in rows if r["kind"] == "claim" or r["id"] in used]

    def affects(self, name):
        """What to reconsider if this data changes or turns out to be wrong."""
        start, links = self.data(name)["id"], Links(self)

        def changed(key):
            return [o for o, e in links.users(key) if e.input == key and not e.ignored]

        def touched(key):
            return [o for o, e in links.users(key) if e.follows == key or not e.ignored]

        changes = self._reach([start], changed) - {start}
        both = self._reach([start], touched) - {start}
        ignored = [{"data": links.row(o)["name"], "because": links.row(e.follows)["name"]}
                   for o, e in links.users(start) if e.input == start and e.ignored]
        names = self._names(both)
        order = [k for k in self._order(self._upstream(both, links), links) if k in both]
        return {
            "data": name,
            "may_change": [names[k] for k in order if k in changes],
            "loses_support": [names[k] for k in order if k not in changes],
            "ignored_by": ignored,
        }

    def _names(self, ids):
        return {k: self._one("SELECT name FROM data WHERE id = ?", k)["name"] for k in ids}

    # Results and their state ---------------------------------------------------

    def run_of(self, data):
        """The run a result came from, or None."""
        row = self._one(
            "SELECT r.*, s.port, s.because FROM result s JOIN run r ON r.id = s.run WHERE s.data = ?", data
        )
        if row is None:
            return None
        run = dict(row)
        for key in ("inputs", "files", "outputs", "facts", "because"):
            run[key] = json.loads(run[key])
        run["digest"] = run["outputs"][run["port"]]
        return run

    def record(self, recipe, inputs, outputs, facts, *, files=None, origin=None, finished=None):
        if origin:
            old = self._one("SELECT id FROM run WHERE origin = ?", origin)
            if old:
                return old["id"]
        return self.db.execute(
            "INSERT INTO run (recipe, inputs, files, outputs, facts, finished, origin) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (recipe, dumps(inputs), dumps(files or {}), dumps(outputs), dumps(facts), finished or time.time(), origin),
        ).lastrowid

    def bind(self, data, run, port, because=None):
        self.db.execute("INSERT OR REPLACE INTO result VALUES (?, ?, ?, ?)",
                        (data, run, port, dumps(because or {})))

    def digest_of(self, row):
        """The digest of the current bytes, or None if there are none yet."""
        if row["path"]:
            return self._file_digest(row["path"])
        if row["kind"] == "claim" and row["lean"]:  # its formal statement counts too
            text = self.contents(row)
            return text and digest(f"{text}\n{row['lean']}")
        if row["content"]:
            return row["content"]
        run = self.run_of(row["id"])
        return run and run["digest"]

    def _file_digest(self, path):
        full = self.root / path
        try:
            stat = full.stat()
        except FileNotFoundError:
            return None
        stamp = f"{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
        old = self._one("SELECT stamp, digest FROM seen WHERE path = ?", path)
        for known in (old, self.seen.get(path)):
            if known and known["stamp"] == stamp:
                return known["digest"]
        value = hash_file(full)
        # A second edit within the clock's resolution would keep the same stamp.
        if time.time() - stat.st_mtime > 2 and time.time() - stat.st_ctime > 2:
            try:
                with self.edit():
                    self.db.execute(
                        "INSERT OR REPLACE INTO seen VALUES (?, ?, ?)", (path, stamp, value)
                    )
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode & 0xFF not in _CANNOT_WRITE:
                    raise
                self.seen[path] = {"stamp": stamp, "digest": value}
        return value

    def recipe(self, op):
        """What an operation does, apart from its inputs.

        Cores set the thread limits, and GPUs, nodes and ranks are visible to
        the command too. Defaults are left out.
        """
        if op["kind"] != "execute":
            return op["kind"]
        return self._recipe(self.template_spec(op["template"]))

    @staticmethod
    def _recipe(spec):
        size = {k: spec["resources"].get(k, usual) for k, usual in _COUNTED.items()}
        size = {k: v for k, v in size.items() if v != _COUNTED[k]}
        parts = [spec["argv"], spec["inputs"], spec["files"], spec["outputs"]]
        return digest(dumps([*parts, size]))

    def template_spec(self, name):
        row = self._one("SELECT * FROM template WHERE name = ?", name)
        if row is None:
            raise Error(f"There is no template named {name!r}")
        return {
            "name": name,
            "about": row["about"],
            **({"deleted": True} if row["deleted"] else {}),
            **{k: json.loads(row[k]) for k in ("argv", "inputs", "files", "outputs", "resources")},
        }

    def differences(self, key, op, run, links=None):
        """Why a run no longer matches what the graph now says."""
        found = []
        if run["recipe"] != self.recipe(op):
            found.append({"changed": "command"})
        ports, files = set(), self.file_names(op)
        links = links or Links(self)
        for edge in links.edges(key):
            ports.add(edge.port)
            if edge.ignored:
                continue
            row, now = links.row(edge.input), links.digest(edge.input)
            if now == run["inputs"].get(edge.port):
                name, old = files.get(edge.port), run["files"].get(edge.port)
                if name != old and run["recipe"] == self.recipe(op):  # else a template set the name
                    found.append({"changed": f"the file name of {row['name']}", "used": old, "now": name})
            else:
                found.append(
                    {
                        "changed": row["name"],
                        "used": self._show_digest(run["inputs"].get(edge.port)),
                        "now": self._show_digest(now),
                    }
                )
        found += [{"changed": p, "now": "no longer an input"} for p in run["inputs"].keys() - ports]
        return found

    def file_names(self, op):
        """{port: file name} that a command sees for each input it gets as a path.

        The template sets it, unless the file keeps its own. That is None if
        there is none, for what Praxic keeps.
        """
        if op["kind"] != "execute":
            return {}
        spec, found = self.template_spec(op["template"]), {}
        for port, row in self.inputs(op["id"]).items():
            folder, _, member = port.partition("/")
            if member:
                found[port] = f"{spec['files'][folder + '/']}/{member}"
            elif spec["inputs"].get(port) == "own":
                found[port] = self.own_file_name(row)
            elif port in spec["files"]:
                found[port] = spec["files"][port]
        return found

    def own_file_name(self, row):
        """What the file behind data is called: yours, or the one a command created."""
        source = self.producer(row["id"])
        if source and source["kind"] == "execute":
            spec = self.template_spec(source["template"])
            return PurePosixPath(spec["outputs"][source["port"]]).name
        return PurePosixPath(row["path"]).name if row["path"] else None

    def _show_digest(self, key):
        """Short values are easier to read than their digests."""
        if key and self.blobs.has(key) and self.blobs.path(key).stat().st_size <= 40:
            try:
                return self.blobs.read(key).decode().strip()
            except (UnicodeDecodeError, Error):
                pass
        return key and key[:12]

    def states(self, ids, *, levels=None, links=None):
        """{id: {state, reasons}} for these data and everything above them."""
        links = links or Links(self, shallow=levels is not None)
        nearby = self._upstream(ids, links) if levels is None else self._within(ids, levels, links)
        for key in self._order({k for k in nearby if k not in links.known}, links):
            if key in nearby and key not in links.known:
                links.known[key] = self._state(key, links)
        return {key: links.known[key] for key in nearby}

    @staticmethod
    def _within(ids, levels, links):
        found = level = set(ids)
        for _ in range(levels - 1):
            level = {k for key in level for k in links.above(key)} - found
            found = found | level
        return found

    def _state(self, key, links):
        row = links.row(key)
        if row["withdrawn"]:
            return {"state": WITHDRAWN, "reasons": [{"withdrawn": row["withdrawn"]}]}
        op = self.producer(key)
        if op is None:
            if row["path"] and self.digest_of(row) is None:
                return {"state": MISSING, "reasons": [{"missing": row["path"]}]}
            if row["content"] and not self.blobs.has(row["content"]):
                return {"state": MISSING, "reasons": [{"lost": row["name"]}]}
            return {"state": ASSUMED if row["kind"] == "claim" else CURRENT, "reasons": []}
        run = self.run_of(key)
        reasons = self.differences(key, op, run, links) if run else []
        state = CURRENT
        if run is None:
            state = NOT_RUN
        elif reasons:
            state = REVIEW if op["kind"] == "judgment" else OUT_OF_DATE
        for edge in links.edges(key):
            needs = {edge.follows} if edge.ignored else {edge.input, edge.follows}
            for other in sorted(needs):
                above = links.known.get(other, {"state": CURRENT})["state"]
                if above in FINE:
                    continue
                name = links.row(other)["name"]
                reason = {"rests_on": name, "which_is": above}
                if reason in reasons:
                    continue
                reasons.append(reason)
                if above in (WITHDRAWN, UNSUPPORTED):
                    state = UNSUPPORTED
                elif state == CURRENT:
                    state = WAITING
        return {"state": state, "reasons": reasons}

    def check(self, *names, levels=None):
        """Compare results with what the graph says now. Runs nothing.

        Without names, checks everything. ``levels=1`` compares a result with
        its own inputs only and takes those inputs as they are.
        """
        if levels is not None and levels < 1:
            raise Error("Check at least one level")
        if names:
            ids = [self.data(n)["id"] for n in names]
        else:
            ids = [r["id"] for r in self._all("SELECT id FROM data ORDER BY id")]
        if levels is None:
            states = self.states(ids)
        else:
            states = {k: self.states([k], levels=levels)[k] for k in ids}
        shown = {self._names([k])[k]: states[k] for k in ids}
        counts = defaultdict(int)
        for entry in shown.values():
            counts[entry["state"]] += 1
        return {
            "current": counts.keys() <= FINE,
            "counts": dict(counts),
            "problems": {k: v for k, v in shown.items() if v["state"] not in FINE},
        }

    def listing(self):
        makers = self._all(
            "SELECT p.name, p.kind, p.template, p.id FROM operation p ORDER BY p.id"
        )
        return {
            "data": [
                {**self._brief(r), **({"from": p["name"]} if (p := self.producer(r["id"])) else {})}
                if r["path"] or r["content"]
                else {"name": r["name"], "kind": "file", "from": self.producer(r["id"])["name"]}
                for r in self._all("SELECT * FROM data ORDER BY id")
            ],
            "templates": [self.template_spec(r[0]) for r in self._all("SELECT name FROM template")],
            "operations": [
                {
                    "name": m["name"],
                    "kind": m["kind"],
                    **({"template": m["template"]} if m["template"] else {}),
                    "inputs": {p: r["name"] for p, r in self.inputs(m["id"]).items()},
                    "outputs": {p: r["name"] for p, r in self.outputs(m["id"]).items()},
                }
                for m in makers
            ],
        }


def _statements(script):
    part = ""
    for line in script.splitlines(keepends=True):
        part += line
        if sqlite3.complete_statement(part):
            yield part
            part = ""
