"""The three kinds of records that a study consists of.

**Data** is a name with contents. **An operation** turns inputs into outputs. **A
rule** says whether one output depends on one input, and because of which claim.
Next to them are the researcher's tags, which only serve to find data again.

An operation is *declared* or it has *happened*. Both have the same fields. A
declared one refers to data by name, so it means whatever those names stand for
now. One that happened refers to exact contents, so it never changes. Putting
the present contents in place of the names turns the first into the second, and
comparing the two says whether a result is up to date.

Every process holds the whole database in memory. Nobody shares a SQLite file. What
an ``edit`` block changes is published as one file in ``.praxic/changes``, which
others apply to their own database, see changes.py. SQLite itself refuses a write that
would not end up in that file, and we refuse one that could do something else there. Four rules keep the memory right:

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
from collections.abc import Iterator
from contextlib import ExitStack, closing, suppress
from pathlib import Path

from .. import machine
from ..store import Conflict, Error, Unclear, block
from .changes import PATIENCE, SINCE, Changes, incomplete

# How to get from each format to the next, for example {17: "CREATE TABLE notes (...) STRICT"}.
# The first change to a study makes these steps, and new studies make them all. Until
# then a table can be missing, see ``Records.has``.
STEPS = {17: """
CREATE TABLE attempt (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    origin TEXT NOT NULL UNIQUE,
    run INTEGER UNIQUE REFERENCES operation ON DELETE SET NULL,
    entry TEXT NOT NULL,
    bytes INTEGER NOT NULL
) STRICT;
CREATE INDEX retained ON attempt (id) WHERE bytes >= 0;
CREATE TABLE retention (id INTEGER PRIMARY KEY CHECK (id = 1), budget INTEGER NOT NULL) STRICT;
CREATE TABLE disposal (token TEXT PRIMARY KEY) STRICT
"""}
VERSION = max([SINCE, *STEPS])
WITH_TAGS = 12
WITH_IMPORTS = 13
OLDER = 9, 10, 11, 12, 13, 14, 15  # in one file. These can be read, and the first change makes them current
ATTEMPTS = 10  # how often to repeat a change that another machine overtook
COPY_AFTER = 32  # save a full copy after so many changes, or more if the study is large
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
# Who may change pools and stored copies now. They are files, which a change cannot
# undo. Taking this row is a change like any other, so only one machine gets it.
CLAIM = """
CREATE TABLE claim (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    holder TEXT NOT NULL                -- the process, a random id, and what it does
) STRICT;
CREATE TABLE study (
    id TEXT PRIMARY KEY                 -- the same in every copy of a study, and never in another one
) STRICT;
-- The Slurm cluster that has the jobs, if known.
ALTER TABLE pool ADD COLUMN cluster TEXT;
-- An addition has a folder of its own for each attempt, see engine.addition.
ALTER TABLE batch ADD COLUMN attempt TEXT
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


# Statements that no view of the graph depends on. After any other one, everybody
# reads the records again, so nothing goes wrong if a new table is forgotten here.
_QUIET = re.compile(r"\s*(?:INSERT OR REPLACE INTO claim|DELETE FROM claim|"
                    r"(?:INSERT INTO|INSERT OR REPLACE INTO|UPDATE|DELETE FROM)\s+(?:pool|batch|reservation|failure|attempt|retention|disposal))\b")
# Statements that this class makes along with the same change in memory.
_KNOWN = re.compile(r"\s*(?:INSERT INTO|INSERT OR REPLACE INTO|UPDATE|DELETE FROM)\s+(?:data|operation|rule)\b")
# Others would get another result from these.
_UNSURE = re.compile(r"\b(?:random|randomblob|last_insert_rowid|changes|total_changes|date|time|datetime|julianday|"
                     r"strftime|unixepoch|timediff)[\"\]`]?(?:\s|/\*.*?\*/|--[^\n]*\n)*\(|"
                     r"\bcurrent_(?:date|time|timestamp)\b", re.IGNORECASE | re.DOTALL)
# After this statement, copies that a plan counts on can be gone.
_REMOVES = re.compile(r"\s*UPDATE claim\b")


class _Memory(sqlite3.Connection):
    """A private database that remembers which statements changed it, and lets nothing else change it."""

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.written = []  # (statement, its values, how many rows it changed)
        super().execute("PRAGMA query_only = ON")

    def execute(self, sql, args=()):
        args = args if isinstance(args, dict) else tuple(args)
        try:
            return super().execute(sql, args)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 0xFF != sqlite3.SQLITE_READONLY:
                raise
        if not self.in_transaction:
            raise AssertionError("Change records only inside edit()")
        if _UNSURE.search(sql):
            raise AssertionError(f"This can have another effect on other machines. Compute the value first: {sql}")
        try:
            repeated = json.loads(json.dumps(args))
        except TypeError:
            raise AssertionError(f"Use text, numbers or None, so that others can repeat this: {sql}") from None
        with self.writable():
            before = self.total_changes
            found = super().execute(sql, args)
            if found.description:
                raise AssertionError(f"Ask for the rows separately, not with RETURNING: {sql}")
            self.written.append((sql, repeated, self.total_changes - before))
        return found

    def executemany(self, sql, rows):
        for args in rows:
            self.execute(sql, args)

    def executescript(self, sql):
        raise AssertionError("Use execute() for each statement, so that others can repeat it")

    @block
    def writable(self):
        """Allow writes that ``written`` does not list."""
        super().execute("PRAGMA query_only = OFF")
        try:
            yield super()
        finally:
            super().execute("PRAGMA query_only = ON")

    def leave(self):
        """End whatever was going on, without saving it."""
        super().execute("PRAGMA query_only = ON")
        if self.in_transaction:
            super().execute("ROLLBACK")


class NeedsClaim(Exception):
    """This process only looks at pools, and found something to change."""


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
        self.before_upgrade = lambda: None  # Study also checks for work that still needs the old version.
        self.only_look = False  # whether a change needs more preparation first, see workflow/batches.py
        self.fence = None  # the claim that must still be ours, see workflow/state.py
        self._attempt = 0  # of the change that ``repeat`` is making
        self._depth = 0  # of blocks that look at one state
        self._calls = 0  # of public methods, one inside another
        self._loaded = False  # whether the records below are those of the database
        self._unsure = False  # whether an interrupt may have left the database between two states
        self._number = None  # of the last change in the database. None for a study in an older format
        self.last = None  # its id
        self._copied = 0, 0  # number and size of the newest full copy we know
        self._replay = 0  # how many statements there were since
        self._old = None  # what the files of an older format looked like
        self._finished = False  # whether no older version can continue in the old file
        self._gaps = []  # changes before our copy that were missing when we opened the study
        self.removals = 0  # changes when stored copies may be gone that were there before
        try:
            self._open(create)
            self.refresh()
        except BaseException:
            self.db.close()
            raise

    @property
    def version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def has(self, table):
        """Whether the study has this table already."""
        return bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                                    (table,)).fetchone())

    @property
    def in_changes(self):
        """Whether the study has left the single file of earlier formats."""
        return self._number is not None

    def problems_on_disk(self):
        """(numbers of missing changes, the first damaged one or None), after reading all of them."""
        if not self.in_changes:
            return [], None
        missing = self.files.missing(patience=PATIENCE)
        return missing, self.files.damaged(self._number, set(missing))

    def close(self):
        self.db.close()

    # Take in what is on disk ------------------------------------------------

    def _open(self, create=False):
        """Start from the newest full copy, or from a study in an older format."""
        self._loaded = False
        self.removals += 1
        deadline = time.monotonic() + PATIENCE
        while True:
            self.files.look_again(0)
            later = []  # sound copies of changes that we do not see
            if self._start_from_copy(later) or self._start_from_base():
                break
            older = self.files.old_version()
            if older is None and create:
                self._create()
            elif older is not None and older < SINCE:
                self._old = self.files.read_old(self.db)
                self._number = self.last = None
                self._check_version()
                if self.version == 12 and self._column("pool", "machine"):
                    raise Error("This study uses the machine adapter prototype's format 12. Open it with the version that created it")
                if self.version in (12, 13) and self._column("data", "followed"):
                    raise Error(f"This study uses the decisions prototype's format {self.version}. Open it with the version that created it")
                return
            elif time.monotonic() > deadline:
                raise Error(f"Cannot find the start of this study, {self.files.path(0)}. Either this is an "
                            "incomplete copy, or this machine cannot see that file yet. Try again")
            time.sleep(0.02)
        self._gaps = self.files.missing(covered=self._number)
        if needed := [number for number in self._gaps if number > self._number]:
            raise incomplete(needed)
        for number, key, path, data in later:
            self._check_later(number, key, path, data, deadline)

    def _start_from_copy(self, later):
        for number, key, path in self.files.newest_copies():
            if data := self.files.read_copy(number, key, path):
                change = self.files.read(number)
                if change and change["id"] == key:
                    try:
                        self._replace(data)
                    except (sqlite3.Error, MemoryError):
                        self.files.ignore_copy(path)
                        continue
                    self._number, self.last, self._copied = number, key, (number, len(data))
                    self._replay = 0
                    self._check_version()
                    return True
                later.append((number, key, path, data))
        return False

    def _check_later(self, number, key, path, data, deadline):
        """A sound copy of this study proves that there was such a change. Without it, we would go on with too little."""
        while not (change := self.files.read(number)) and time.monotonic() < deadline:
            self.files.look_again(number)
            time.sleep(0.02)
        if change and change["id"] == key:
            return
        with closing(sqlite3.connect(":memory:")) as copy:
            copy.deserialize(data)
            ours, theirs = (db.execute("SELECT id FROM study").fetchone()[0] for db in (self.db, copy))
        if ours == theirs:
            raise Error(f"{path} shows that this study had another change {number} than "
                        f"{'the one that is there now' if change else 'we can see'}. Either this is an incomplete copy, "
                        "or two copies of the study were changed separately and then merged as files. Restore what is "
                        f"missing. Only if you want to go on without it, delete {path.parent}")

    def _start_from_base(self):
        if (base := self.files.base()) is None:
            return False
        data, key = base
        try:
            self._replace(data)
            self.db.execute("SELECT id FROM study").fetchone()[0]
        except (sqlite3.Error, TypeError, MemoryError):
            raise Error(f"{self.files.path(0)} is damaged. Restore this file from a backup") from None
        self._number, self.last, self._copied = 0, key, (0, len(data))
        self._replay = 0
        self._check_version()
        return True

    def _replace(self, data):
        """Read a database from bytes. SQLite must not open files that others may delete."""
        source = sqlite3.connect(":memory:")
        try:
            source.deserialize(data)
            source.backup(self.db)
        finally:
            source.close()

    def _column(self, table, column):
        return any(row["name"] == column for row in self.db.execute(f"PRAGMA table_info({table})"))

    def _check_version(self, version=None):
        if version is None and self.version < SINCE and self.has("study"):
            raise Error(f"This study uses the separate shared study prototype's format {self.version}. "
                        "Open it with the version that created it")
        version = version or self.version
        if version not in (*OLDER, *range(SINCE, VERSION + 1)):
            raise Error(f"This study uses format {version}, but Praxic reads {OLDER[0]} to {VERSION}. "
                        f"Activate a Praxic environment that supports format {version}")

    def _catch_up(self):
        """Apply what others changed. Afterwards this is a state that the study really had."""
        if self._number is None:
            if not self.files.exists(0) and self._old == self.files.old_stamp():
                return
            self._open()
        while self._number is not None and (change := self.files.read(self._number + 1)):
            self._apply(change)
        if self._number is not None and not self.files.still(self._number, self.last):
            raise Error(f"Change {self._number} at {self.files.path(self._number)} has a different id. "
                        "Someone replaced the study or restored an older copy, or the filesystem does not keep hard "
                        "links exclusive. Open it again and check that your last changes are there")

    def _look_again(self):
        if self._number is not None:
            self.files.look_again(self._number + 1)

    def _apply(self, change):
        # Checked before anything else, so this process cannot go on in a study it no longer understands.
        self._check_version(change["format"])
        if change["after"] != self.last:
            raise Error(f"Change {self._number + 1} of this study does not follow change {self._number} as this "
                        f"machine knows it. Either {self.files.path(self._number)} is damaged, or two copies of the "
                        "study were changed separately and then merged as files, or two machines saved the same change number because the filesystem does not "
                        "keep hard links exclusive. Stop changing the study and compare what each machine wrote")
        self.db.execute("BEGIN")
        try:
            with self.db.writable() as db:
                before = self.db.total_changes
                for sql, args in change["sql"]:
                    db.execute(sql, args)
                if self.db.total_changes - before != change["rows"]:
                    raise Error(f"Change {self._number + 1} has another effect here than where it was made")
            self.db.execute("COMMIT")
        except BaseException as exc:
            self.db.execute("ROLLBACK")
            if isinstance(exc, sqlite3.Error):
                raise Error(f"Cannot apply change {self._number + 1} of this study: {exc}") from None
            raise
        if change["graph"]:
            self._loaded = False
        self.removals += any(_REMOVES.match(sql) for sql, _ in change["sql"])
        self._number, self.last = self._number + 1, change["id"]
        self._replay += len(change["sql"])

    def _load(self):
        """Read everything from the database."""
        self._loaded = False  # if this is interrupted, the next look starts again
        self.loads += 1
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
        self._loaded = True

    def refresh(self, *, now=False):
        """Take in what another process wrote. Not during a look, unless it asks for it with ``now``."""
        if (now or not self._depth) and not self.db.in_transaction:
            with self._interruptible():
                if self._unsure:
                    self._open()
                    self._unsure = False
                self._look_again()
                self._catch_up()
                if not self._loaded:
                    self._load()

    def overtaken(self):
        """Whether someone changed the study since the state that we look at."""
        self._look_again()
        return self._number is not None and self.files.exists(self._number + 1)

    @block
    def looking(self):
        """See one state of the graph in the whole block. Only ``edit`` can move on to a newer one."""
        self.refresh()
        with self._interruptible():
            depth = self._depth
            try:
                self._depth = depth + 1
                yield
            finally:
                self._depth = min(self._depth, depth)

    # Change -----------------------------------------------------------------

    @block
    def edit(self, *, pretend=False, ask=False, claiming=False, unclaimed=False):
        """Keep all changes in the block, or none. Blocks can nest. ``pretend`` always undoes them.

        If another machine is faster, this raises ``Conflict`` and nothing was written.
        ``ask`` others to wait, for a block that is hard to repeat. ``claiming`` changes the claim
        itself. An ``unclaimed`` change is right without a claim, also from a process that only looks.
        """
        db = self.db
        if db.in_transaction:
            if not pretend:
                yield
                return
            with self._interruptible():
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
        if self.only_look and self._number is None and not pretend:
            raise NeedsClaim  # This change makes the study current, and nobody does that by looking.
        with self._interruptible(), self._outermost(ask, claiming, pretend, unclaimed):
            yield

    @block
    def _interruptible(self):
        """An interrupt can come between any two steps, so what is in memory proves nothing after it."""
        depth, calls, attempt = self._depth, self._calls, self._attempt
        nested = self.db.in_transaction
        try:
            yield
        except BaseException as exc:
            if not isinstance(exc, Exception):
                self._depth, self._calls, self._attempt = depth, calls, attempt
                self._unsure = True
                # Only the outer edit owns the transaction, its savepoints and its lock.
                if not nested:
                    self.only_look = False
                    self.db.leave()
                    self.files.let_go()
            raise

    @block
    def _outermost(self, ask, claiming, pretend, unclaimed):
        db = self.db
        with ExitStack() as turn:
            self._begin(turn, ask=self._attempt > 1 if self._attempt else ask, claiming=claiming, pretend=pretend)
            saved, problem = None, None
            db.written.clear()
            db.execute("BEGIN")
            try:
                steps = self._step()
                try:
                    yield
                except Error as exc:
                    if isinstance(exc, Conflict) or not self.overtaken():
                        raise
                    # The reason may be gone, for example a copy that others have replaced and deleted.
                    raise Conflict(f"Another machine changed this study in the meantime. Nothing of this change "
                                   f"was saved. Try again. On the older state it failed because: {exc}") from exc
                if self._unsure:
                    raise Error("This edit was interrupted. Nothing was saved. Repeat the whole edit")
                if len(db.written) > steps and not pretend:
                    if self.only_look and not unclaimed:
                        raise NeedsClaim
                    # Whoever loses power loses its claims anyway.
                    saved, problem = self.files.add(self._number + 1, self._as_change(), flush=not claiming)
                    if not saved:
                        raise Conflict("Another machine changed this study in the meantime. Nothing of this change "
                                       "was saved. Try again")
                    db.execute("COMMIT")
                    self._number, self.last = self._number + 1, saved
                    self._replay += len(db.written)
                    if not all(_QUIET.match(sql) or _KNOWN.match(sql) for sql, _, _ in db.written):
                        self._loaded = False
            finally:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                if db.written and (not saved or pretend) or not self._loaded:
                    self._loaded = False
                    with suppress(Error, OSError):  # Then the next look tries again.
                        self.refresh(now=True)
            if saved:
                self._tidy()
            if problem:
                raise Unclear(f"This change was saved, but the disk did not confirm it ({problem}). A power failure "
                              "could still undo it. Check the disk before you continue")

    def _step(self):
        """Bring the format up to date, if this block changes anything. Returns how many statements that took."""
        if self._number is not None:
            for version in range(self.version + 1, VERSION + 1):
                # A numbered study can still have workers using the previous batch format.
                self.before_upgrade()
                _run_all(self.db, STEPS[version])
                self.db.execute(f"PRAGMA user_version = {version}")
        return len(self.db.written)

    def _begin(self, turn, *, ask, claiming, pretend):
        """Wait until this process may change the study, and take in the latest state.

        A study in an older format becomes current here, before the block does anything. So whatever
        the block decides, it decides on what others may have changed since.
        """
        deadline = time.monotonic() + CLAIM_WAIT
        while True:
            with ExitStack() as trial:
                trial.enter_context(self.files.turn(ask=ask))
                self.refresh(now=True)
                if not pretend:
                    if self._gaps and (gaps := self.files.missing()):
                        raise incomplete(gaps)
                    self._gaps = []
                    self._upgrade()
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
        if self.only_look:
            raise NeedsClaim
        self.refresh(now=True)
        self._in_the_way()

    def repeat(self, work, edit):
        """Do this inside an ``edit``. If another machine is faster, do it again on the new state."""
        if self.db.in_transaction:
            with edit():
                return work()
        if self._number is None:
            # A call that is refused or changes nothing leaves a study in its older format.
            wrote = None
            with suppress(sqlite3.OperationalError), edit(pretend=True):
                result, wrote = work(), len(self.db.written)
            if self._loaded and wrote == 0:
                return result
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

    def _as_change(self):
        """What was written since the block began."""
        written = self.db.written
        return {"after": self.last, "format": self.version,
                "graph": not all(_QUIET.match(sql) for sql, _, _ in written),
                "rows": sum(rows for _, _, rows in written), "sql": [[sql, args] for sql, args, _ in written]}

    def _tidy(self):
        """Save a full copy once reading the changes since the last one gets slow. Failing is harmless."""
        def due():
            number, size = self._copied
            return self._number - number + self._replay // 25 >= COPY_AFTER + size // 65536

        if not due():
            return
        with suppress(Error, OSError, sqlite3.Error, MemoryError):
            for number, _, path in self.files.newest_copies()[:1]:  # Perhaps another process just did it.
                if number > self._copied[0]:
                    self._copied, self._replay = (number, path.stat().st_size), 0
            if due():
                data = self.db.serialize()
                self._copied, self._replay = (self._number, len(data)), 0
                self.files.save_copy(self._number, self.last, data)

    def _create(self):
        """A new study. If two are created at once, the second one is ignored."""
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            for schema in (SCHEMA, POOLS, TAGS, IMPORTED):
                _run_all(db, schema)
            _, problem = self.files.add_base(_current(db, 11))
        if problem:
            raise Unclear(f"The study was created, but the disk did not confirm it ({problem}). Check the disk "
                          "before you continue")

    def _upgrade(self):
        """Continue a study in an older format in ``changes``, and keep the old file under another name.

        It can end at any moment. Until ``changes/0`` is there, everybody goes on with the older study.
        After that, the next change tells older versions that the study is no longer in their file.
        """
        while self._number is None:
            with self.files.without_older_versions():
                if not self.files.exists(0) and self._old == self.files.old_stamp():
                    # The earlier check could precede an old client's last submission.
                    # Here the snapshot is current and the old writer cannot start.
                    self.before_upgrade()
                    # Checking the pools can itself read another machine's completed upgrade.
                    if not self.in_changes:
                        self._save_base()
            self.refresh(now=True)
        if self._finished:
            return
        late = None
        try:
            older = self.files.old_version()
            if older is None:
                self.files.retire(_marker())
            elif older < SINCE:
                with self.files.without_older_versions() as file:
                    if data := self.files.written_since(file):
                        late = self.files.keep_old(older, data, f"-changed-later-{secrets.token_hex(3)}")
                    self.files.retire(_marker(), file)
        except OSError as exc:
            raise Error(f"Cannot replace {self.files.old}, which older versions of Praxic would still use: "
                        f"{exc}. Nothing was changed") from None
        self._finished = True
        if late:
            raise Error(f"An older version of Praxic went on changing this study after it had moved to format {SINCE}. "
                        f"Those changes are not in the study. They are kept in {late}. Make them again where you "
                        "need them. Your change was not made, so try it again too")

    def _save_base(self):
        data = self.db.serialize()
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            db.deserialize(data)
            try:
                self.files.keep_old(self.version, data)
                if self.version < 11:
                    _run_all(db, POOLS)
                else:
                    if self.version < 14:
                        db.execute("ALTER TABLE pool ADD COLUMN machine TEXT")
                    if self.version < 15:
                        db.execute("ALTER TABLE pool ADD COLUMN follower TEXT")
                if self.version < WITH_TAGS:
                    _run_all(db, TAGS)
                if self.version < WITH_IMPORTS:
                    _run_all(db, IMPORTED)
                if self.version < 15:
                    db.execute("ALTER TABLE data ADD COLUMN followed TEXT")
                    db.execute("ALTER TABLE operation ADD COLUMN chosen TEXT")
                _, problem = self.files.add_base(_current(db, self.version))
            except Unclear as exc:
                raise Unclear(f"Cannot tell whether this study is in the current format now: {exc.__cause__ or exc}. "
                              "Your change was not made, so try it again") from None
            except OSError as exc:
                raise Error(f"Cannot bring this study to the current format: {exc}. Nothing was changed") from None
        if problem:
            raise Error(f"This study is in the current format now, but the disk did not confirm it ({problem}). Your "
                        "change was not made. Check the disk, then try it again")

    def require_current(self):
        """Bring the study to the current format before any older client can see new work."""
        if self._number is None:
            with self.edit():
                pass

    # Claims -------------------------------------------------------------------

    @property
    def claim(self):
        """The process that changes pools or stored copies now, or None."""
        row = self.has("claim") and self.db.execute("SELECT holder FROM claim").fetchone()
        return json.loads(row["holder"]) if row else None

    @block
    def attempt(self):
        """A part of an ``edit`` that is undone completely if it fails, while the rest stays."""
        start = len(self.db.written)
        self.db.execute("SAVEPOINT attempt")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK TO attempt")
            self.db.execute("RELEASE attempt")
            del self.db.written[start:]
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


def _run_all(db, schema):
    for statement in filter(str.strip, schema.split(";\n")):
        db.execute(statement)


def _current(db, version):
    """The bytes of this study in the current format, with a new id."""
    for number, schema in {SINCE: CLAIM, **STEPS}.items():
        version = SINCE if version < SINCE else version + 1
        if number != version:
            raise AssertionError(f"There is no step to format {version}")
        _run_all(db, schema)
    db.execute("INSERT INTO study VALUES (?)", (secrets.token_hex(16),))
    db.execute(f"PRAGMA user_version = {version}")
    return db.serialize()


def _marker():
    """What earlier versions find in ``study.db``. They refuse its format, and it has none of their tables."""
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.execute("CREATE TABLE this_study_continues_in_the_folder_changes (x)")
    db.execute(f"PRAGMA user_version = {SINCE}")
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
    """Mark a method that only looks. If it fails on a state that others have replaced since, it looks again."""
    method.on_latest = True
    return method


def _again(value):
    """An argument that can be read once, such as a generator, as a list. A call may have to read it again."""
    if type(value) is dict:
        return {k: _again(v) for k, v in value.items()}
    if type(value) is list or isinstance(value, Iterator):
        return [_again(v) for v in value]
    if type(value) is tuple:
        return tuple(_again(v) for v in value)
    return value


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
                try:
                    records._calls = 1
                    args, options = [_again(v) for v in args], {k: _again(v) for k, v in options.items()}
                    while True:
                        try:
                            return _copy(method(self, *args, **options))
                        except Error:
                            # A caller that asked for one state gets the answer for that state.
                            if (not hasattr(method, "on_latest") or records.db.in_transaction
                                    or records._depth > 1 or not records.overtaken()):
                                raise
                            records.refresh(now=True)
                finally:
                    records._calls = 0
        return look

    for name, method in list(vars(cls).items()):
        if not name.startswith("_") and name not in ("close", "edit", "verify") and inspect.isfunction(method):
            setattr(cls, name, wrap(method))
    return cls
