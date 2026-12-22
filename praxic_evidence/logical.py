"""A persistent logical dependency graph in one SQLite file.

Data and operations are the only nodes. An operation is one concrete Execute,
and the code it runs is an ordinary input. The graph records what depends on
what. It never runs anything and knows nothing about attempts, caches or file
locations. See docs/graph.md.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections import defaultdict, deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from enum import Enum, StrEnum
from pathlib import Path
from typing import Self

__all__ = [
    "KEEP",
    "Datum",
    "Edge",
    "EdgeKind",
    "GraphError",
    "Impact",
    "Input",
    "LogicalGraph",
    "Operation",
    "Output",
    "StillUsed",
    "UnknownName",
]

_APPLICATION_ID = 0x50784C47  # "PxLG"
_VERSION = 1
_DIGEST = re.compile(r"[0-9a-f]{64}")

# Data and operations share one ID and name space. The separate tables let
# foreign keys enforce the direction of every edge, and UNIQUE(output.datum)
# gives each datum at most one producer.
_SCHEMA = (
    """CREATE TABLE node(
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE CHECK(name <> ''),
        description TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE datum(
        id INTEGER PRIMARY KEY REFERENCES node(id) ON DELETE CASCADE,
        version TEXT,
        content TEXT CHECK(length(content) = 64 AND content NOT GLOB '*[^0-9a-f]*'),
        pending INTEGER NOT NULL CHECK(pending IN (0, 1))
    ) STRICT""",
    """CREATE TABLE operation(
        id INTEGER PRIMARY KEY REFERENCES node(id) ON DELETE CASCADE
    ) STRICT""",
    """CREATE TABLE input(
        operation INTEGER NOT NULL REFERENCES operation(id) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK(position >= 0),
        datum INTEGER NOT NULL REFERENCES datum(id),
        role TEXT NOT NULL,
        assumption TEXT CHECK(assumption <> ''),
        PRIMARY KEY(operation, position)
    ) STRICT, WITHOUT ROWID""",
    """CREATE TABLE output(
        operation INTEGER NOT NULL REFERENCES operation(id) ON DELETE CASCADE,
        position INTEGER NOT NULL CHECK(position >= 0),
        datum INTEGER NOT NULL UNIQUE REFERENCES datum(id),
        role TEXT NOT NULL,
        PRIMARY KEY(operation, position)
    ) STRICT, WITHOUT ROWID""",
    "CREATE INDEX input_datum ON input(datum)",
    "CREATE INDEX datum_content ON datum(content) WHERE content IS NOT NULL",
    "CREATE INDEX datum_pending ON datum(id) WHERE pending",
    f"PRAGMA application_id={_APPLICATION_ID}",
    f"PRAGMA user_version={_VERSION}",
)

# Edge rows: source, target, position, role, assumption, is_output.
_INPUTS = "SELECT i.datum, i.operation, i.position, i.role, i.assumption, 0 FROM "
_OUTPUTS = "SELECT o.operation, o.datum, o.position, o.role, NULL, 1 FROM "


class GraphError(ValueError):
    """A rejected request. ``names`` lists the nodes responsible, if any."""

    def __init__(self, message: str, names: Iterable[str] = ()):
        super().__init__(message)
        self.names = tuple(names)


class UnknownName(GraphError):
    """No node of the requested kind has this name."""


class StillUsed(GraphError):
    """A removal would break other nodes. ``names`` lists what must go too."""


class _Keep(Enum):
    KEEP = "keep"


KEEP = _Keep.KEEP


class EdgeKind(StrEnum):
    DEPENDS = "depends"  # datum -> operation, changes propagate
    IGNORES = "ignores"  # datum -> operation, changes assumed irrelevant
    PRODUCES = "produces"  # operation -> datum


def _name(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("names must be strings")
    if not value.isprintable() or not value or value != value.strip():
        raise GraphError("names must be nonempty printable text without outer spaces")
    return value


def _text(value: object, what: str, *, blank: bool = True) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a string")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise GraphError(f"{what} is not valid Unicode text") from None
    if "\0" in value or not (blank or value.strip()):
        raise GraphError(f"{what} must be {'text' if blank else 'nonempty text'}")
    return value


def _content(value: object) -> str | None:
    if value is not None:
        if not isinstance(value, str):
            raise TypeError("content must be a SHA-256 hex digest or None")
        if not _DIGEST.fullmatch(value):
            raise GraphError("content must be 64 lowercase hexadecimal digits")
    return value


def _flags(**values: object) -> None:
    """Refuse truthy stand-ins such as the string "false"."""
    for what, value in values.items():
        if not isinstance(value, bool):
            raise TypeError(f"{what} must be True or False")


def _integer(value: object, what: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{what} must be an integer")
    return value


def _version(value: object) -> str | None:
    return None if value is None else _text(value, "version", blank=False)


@dataclass(frozen=True)
class Input:
    """One use of a datum. ``assumption`` says why its changes can be ignored.

    Without an assumption, changes to the datum propagate through this use.
    """

    data: str
    role: str = ""
    assumption: str | None = None

    def __post_init__(self) -> None:
        _name(self.data)
        _text(self.role, "role")
        if self.assumption is not None:
            _text(self.assumption, "assumption", blank=False)

    @property
    def propagates(self) -> bool:
        return self.assumption is None


@dataclass(frozen=True)
class Output:
    data: str
    role: str = ""

    def __post_init__(self) -> None:
        _name(self.data)
        _text(self.role, "role")


@dataclass(frozen=True)
class Datum:
    """``pending`` means something it depends on was changed or questioned."""

    name: str
    description: str
    version: str | None
    content: str | None
    pending: bool
    producer: str | None


@dataclass(frozen=True)
class Operation:
    """One concrete Execute. By convention input 0 is the program it executes."""

    name: str
    description: str
    inputs: tuple[Input, ...]
    outputs: tuple[Output, ...]

    @property
    def program(self) -> Input:
        """Input 0, as declared. Nothing checks that it can be executed."""
        return self.inputs[0]


@dataclass(frozen=True)
class Edge:
    """A directed edge between a datum and an operation."""

    source: str
    target: str
    kind: EdgeKind
    position: int
    role: str
    assumption: str | None


@dataclass(frozen=True)
class Impact:
    """``spared`` is downstream only because of the listed ``assumptions``."""

    affected: tuple[str, ...]
    spared: tuple[str, ...]
    assumptions: tuple[Edge, ...]


def _uses(values: Iterable, kind: type) -> list:
    if isinstance(values, (str, bytes)):
        raise TypeError("expected a collection, not a single name")
    return [value if isinstance(value, kind) else kind(value) for value in values]


def _dependency_order(rows: Iterable[tuple], extra: Iterable[int] = ()) -> list[int]:
    """Order the nodes of these edges with every source before its targets."""
    waiting = dict.fromkeys(extra, 0)
    following = defaultdict(list)
    for source, target, *_ in rows:
        waiting.setdefault(source, 0)
        waiting[target] = waiting.get(target, 0) + 1
        following[source].append(target)
    ready = deque(sorted(node for node, count in waiting.items() if not count))
    order = []
    while ready:
        node = ready.popleft()
        order.append(node)
        for target in following[node]:
            waiting[target] -= 1
            if not waiting[target]:
                ready.append(target)
    if len(order) != len(waiting):
        raise GraphError("the stored graph is damaged: it contains a cycle")
    return order


class LogicalGraph:
    """A graph in the file at ``path``, or in memory when no path is given.

    Each change is one transaction. Use ``transaction()`` to group several.
    Results that list data put dependencies before the data that need them.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        create: bool = False,
        readonly: bool = False,
        timeout: float = 5.0,
    ):
        _flags(create=create, readonly=readonly)
        if readonly and (create or path is None):
            raise ValueError("a read-only graph needs an existing file")
        self._depth = 0
        self._readonly = readonly
        if path is None:
            target, create = ":memory:", True
        else:
            path = Path(path).absolute()
            if not create and not path.is_file():
                raise GraphError(f"no graph at {path}, pass create=True to start one")
            mode = "ro" if readonly else "rwc" if create else "rw"
            target = f"{path.as_uri()}?mode={mode}"
        self._db = sqlite3.connect(target, uri=True, isolation_level=None, timeout=timeout)
        try:
            self._db.execute("PRAGMA trusted_schema=OFF")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA synchronous=EXTRA")
            if create and self._is_empty():
                with self.transaction():
                    if self._is_empty():  # another process may have won the race
                        for statement in _SCHEMA:
                            self._db.execute(statement)
            if self._scalar("PRAGMA application_id") != _APPLICATION_ID:
                raise GraphError(f"not a Praxic logical graph: {path}")
            if (found := self._scalar("PRAGMA user_version")) != _VERSION:
                raise GraphError(f"unsupported graph format {found}, expected {_VERSION}")
        except sqlite3.DatabaseError as error:
            self._db.close()
            if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_NOTADB:
                raise GraphError(f"not a Praxic logical graph: {path}") from None
            raise
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- Transactions -------------------------------------------------------

    @contextlib.contextmanager
    def transaction(self) -> Iterator[LogicalGraph]:
        """Commit everything in the block together, or nothing if it raises.

        Blocks nest. A caught failure undoes only the block that raised.
        """
        if self._readonly:
            raise GraphError("the graph was opened read-only")
        outer = self._depth == 0
        if not outer and not self._db.in_transaction:
            # SQLite can abandon a transaction itself, for example on a full disk.
            raise GraphError("the enclosing transaction was already rolled back")
        self._db.execute("BEGIN IMMEDIATE" if outer else "SAVEPOINT step")
        self._depth += 1
        try:
            yield self
            if not self._db.in_transaction:
                raise GraphError("the transaction was already rolled back")
            self._db.execute("COMMIT" if outer else "RELEASE step")
        except BaseException:
            if self._db.in_transaction:
                if outer:
                    self._db.execute("ROLLBACK")
                else:
                    self._db.execute("ROLLBACK TO step")
                    self._db.execute("RELEASE step")
            raise
        finally:
            self._depth -= 1

    @contextlib.contextmanager
    def _reading(self) -> Iterator[None]:
        """Give several queries the same view of the file."""
        if self._db.in_transaction:
            yield
            return
        self._db.execute("BEGIN")
        try:
            yield
        finally:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")

    # --- Declaring ----------------------------------------------------------

    def add(
        self,
        name: str,
        *,
        content: str | None = None,
        version: str | None = None,
        description: str = "",
    ) -> Datum:
        """Declare a datum with no producer."""
        content, version = _content(content), _version(version)
        with self.transaction():
            self._insert_datum(name, description, version, content, pending=False)
            return self.datum(name)

    def execute(
        self,
        name: str,
        inputs: Iterable[str | Input],
        outputs: Iterable[str | Output],
        *,
        description: str = "",
        adopt: bool = False,
    ) -> Operation:
        """Declare one Execute. Its inputs must exist and its outputs are new.

        Input 0 is the program by convention, whatever its role says. It is an
        ordinary input otherwise, and nothing checks that it can be executed.
        With ``adopt=True`` an output may name existing data that has no
        producer yet. Adopted data and everything they affect become pending.
        """
        _flags(adopt=adopt)
        inputs, outputs = _uses(inputs, Input), _uses(outputs, Output)
        if not inputs:
            raise GraphError("an operation needs at least its program as input 0")
        if not outputs or len({use.data for use in outputs}) != len(outputs):
            raise GraphError("an operation needs one or more distinct outputs")
        with self.transaction():
            operation = self._insert_node(name, description)
            self._db.execute("INSERT INTO operation VALUES(?)", (operation,))
            self._insert_inputs(operation, inputs)
            pending = bool(self._pending_inputs(operation))
            adopted = []
            for position, use in enumerate(outputs):
                if adopt and use.data in self:
                    datum = self._id(use.data, "datum")
                    if producer := self.datum(use.data).producer:
                        raise GraphError(
                            f"{use.data} is already produced by {producer}", [producer]
                        )
                    adopted.append(datum)
                else:
                    datum = self._insert_datum(use.data, "", None, None, pending=pending)
                self._db.execute(
                    "INSERT INTO output VALUES(?, ?, ?, ?)", (operation, position, datum, use.role)
                )
            if adopted:
                self._reject_cycle(operation, name)
                self._mark(adopted, also=adopted)
            return self.operation(name)

    # --- Editing ------------------------------------------------------------

    def describe(self, name: str, description: str) -> None:
        """Replace the free text of a datum or operation. Nothing propagates."""
        _text(description, "description")
        with self.transaction():
            self._db.execute(
                "UPDATE node SET description = ? WHERE id = ?", (description, self._id(name))
            )

    def update(
        self,
        name: str,
        *,
        content: str | None | _Keep = KEEP,
        version: str | None | _Keep = KEEP,
    ) -> tuple[str, ...]:
        """Edit a datum in place and return the data this makes pending.

        Changing or forgetting a recorded value propagates. Recording a value
        that was unknown does not, because nothing is known to have changed.
        """
        with self.transaction():
            old = self.datum(name)
            new = (
                old.version if version is KEEP else _version(version),
                old.content if content is KEEP else _content(content),
            )
            datum = self._id(name, "datum")
            self._db.execute(
                "UPDATE datum SET version = ?, content = ? WHERE id = ?", (*new, datum)
            )
            known = zip((old.version, old.content), new, strict=True)
            if any(before is not None and before != after for before, after in known):
                return self._mark([datum])
            return ()

    def reconsider(self, *names: str) -> tuple[str, ...]:
        """Question data or operations. Mark and return all data in doubt."""
        with self.transaction():
            nodes = [self._id(name) for name in names]
            return self._mark(nodes, also=[node for node in nodes if self._is_datum(node)])

    def settle(
        self,
        name: str,
        *,
        content: str | None | _Keep = KEEP,
        version: str | None | _Keep = KEEP,
    ) -> tuple[str, ...]:
        """Declare a datum reconsidered, optionally with its new value.

        Inputs that propagate must be settled first. Downstream data stay
        pending until settled themselves. Returns the same as ``update``.
        """
        with self.transaction():
            datum = self._id(name, "datum")
            producer = self._producer(datum)
            if producer and (blocking := self._pending_inputs(producer)):
                raise GraphError(f"settle first: {', '.join(blocking)}", blocking)
            affected = self.update(name, content=content, version=version)
            self._db.execute("UPDATE datum SET pending = 0 WHERE id = ?", (datum,))
            return affected

    def rewire(self, operation: str, inputs: Iterable[str | Input]) -> tuple[str, ...]:
        """Replace all inputs of an operation and return the data made pending.

        This is the complete new list in order, not a patch: inputs left out
        are dropped, and whatever comes first becomes the program.

        A different datum, role or order is a different computation, so its
        outputs become pending. So does making an ignored input propagate.
        Adding or rewording an assumption marks nothing and clears nothing.
        """
        inputs = _uses(inputs, Input)
        if not inputs:
            raise GraphError("an operation needs at least its program as input 0")
        with self.transaction():
            node = self._id(operation, "operation")
            old = self.operation(operation).inputs
            self._db.execute("DELETE FROM input WHERE operation = ?", (node,))
            self._insert_inputs(node, inputs)
            if [(use.data, use.role) for use in old] != [(use.data, use.role) for use in inputs]:
                self._reject_cycle(node, operation)
                return self._mark([node])
            if any(new.propagates > was.propagates for was, new in zip(old, inputs, strict=True)):
                return self._mark([node])
            return ()

    def ignore_changes(self, operation: str, position: int, assumption: str) -> None:
        """Assume that changes to the input at this position do not matter."""
        self._set_assumption(operation, position, _text(assumption, "assumption", blank=False))

    def follow_changes(self, operation: str, position: int) -> tuple[str, ...]:
        """Drop the assumption at this position and return the data made pending."""
        return self._set_assumption(operation, position, None)

    def detach(self, operation: str) -> tuple[str, ...]:
        """Remove an operation but keep its outputs, now without a producer.

        The outputs and everything they affect become pending.
        """
        with self.transaction():
            node = self._id(operation, "operation")
            outputs = [
                row[0]
                for row in self._db.execute("SELECT datum FROM output WHERE operation = ?", (node,))
            ]
            marked = self._mark(outputs, also=outputs)
            self._db.execute("DELETE FROM node WHERE id = ?", (node,))
            return marked

    def removal(self, *names: str) -> tuple[str, ...]:
        """Everything that must be removed together with these nodes."""
        with self._reading():
            closure = self._removal([self._id(name) for name in names])
            known = self._names(closure)
            return tuple(known[node] for node in closure)

    def remove(self, *names: str, cascade: bool = False) -> tuple[str, ...]:
        """Remove nodes and return their names, or raise ``StillUsed``.

        An operation goes together with all its outputs, and a datum with
        every operation that uses it. List them all or pass ``cascade=True``.
        """
        _flags(cascade=cascade)
        with self.transaction():
            doomed = self.removal(*names)
            missing = [name for name in doomed if name not in names]
            if missing and not cascade:
                raise StillUsed(f"also needs removing: {', '.join(missing)}", missing)
            nodes = [(self._id(name),) for name in doomed]
            self._db.executemany("DELETE FROM operation WHERE id = ?", nodes)
            self._db.executemany("DELETE FROM node WHERE id = ?", nodes)
            return doomed

    # --- Inspecting ---------------------------------------------------------

    def __contains__(self, name: object) -> bool:
        return (
            isinstance(name, str)
            and self._scalar("SELECT 1 FROM node WHERE name = ?", name) is not None
        )

    def data(self, *, content: str | None = None) -> tuple[str, ...]:
        """All data in the order they were added, or those with this content."""
        where = "" if content is None else "WHERE content = ?"
        rows = self._db.execute(
            f"SELECT name FROM node JOIN datum USING(id) {where} ORDER BY id",
            () if content is None else (_content(content),),
        )
        return tuple(row[0] for row in rows)

    def operations(self) -> tuple[str, ...]:
        rows = self._db.execute("SELECT name FROM node JOIN operation USING(id) ORDER BY id")
        return tuple(row[0] for row in rows)

    def datum(self, name: str) -> Datum:
        with self._reading():
            row = self._db.execute(
                """SELECT n.name, n.description, d.version, d.content, d.pending, p.name
                FROM datum d JOIN node n USING(id)
                LEFT JOIN output o ON o.datum = d.id LEFT JOIN node p ON p.id = o.operation
                WHERE d.id = ?""",
                (self._id(name, "datum"),),
            ).fetchone()
        return Datum(*row[:4], bool(row[4]), row[5])

    def operation(self, name: str) -> Operation:
        with self._reading():
            node = self._id(name, "operation")
            description = self._scalar("SELECT description FROM node WHERE id = ?", node)
            inputs = self._db.execute(
                """SELECT n.name, i.role, i.assumption FROM input i JOIN node n ON n.id = i.datum
                WHERE i.operation = ? ORDER BY i.position""",
                (node,),
            ).fetchall()
            outputs = self._db.execute(
                """SELECT n.name, o.role FROM output o JOIN node n ON n.id = o.datum
                WHERE o.operation = ? ORDER BY o.position""",
                (node,),
            ).fetchall()
        return Operation(
            name,
            description,
            tuple(Input(*row) for row in inputs),
            tuple(Output(*row) for row in outputs),
        )

    def pending(self) -> tuple[str, ...]:
        """Data to reconsider. Settling them in this order always works."""
        with self._reading():
            nodes = {row[0] for row in self._db.execute("SELECT id FROM datum WHERE pending")}
            rows = self._walk(nodes, down=True, propagating=True)
            return self._in_order(rows, nodes)

    def edges(self) -> tuple[Edge, ...]:
        """Every edge, grouped by operation."""
        with self._reading():
            return self._named(self._db.execute(f"{_INPUTS} input i UNION ALL {_OUTPUTS} output o"))

    def incoming(self, name: str) -> tuple[Edge, ...]:
        """An operation's ordered inputs, or the edge from a datum's producer."""
        return self._neighbors(name, "i.operation", "o.datum")

    def outgoing(self, name: str) -> tuple[Edge, ...]:
        """Every use of a datum, or an operation's ordered outputs."""
        return self._neighbors(name, "i.datum", "o.operation")

    # --- Tracing ------------------------------------------------------------

    def upstream(self, name: str, *, propagating: bool = False) -> tuple[str, ...]:
        """All data this node depends on, through both kinds of input.

        With ``propagating=True``, only the data whose changes would reach it.
        """
        _flags(propagating=propagating)
        with self._reading():
            rows = self._walk([self._id(name)], down=False, propagating=propagating)
            return self._in_order(rows, {row[0] for row in rows if not row[5]})

    def downstream(self, *names: str) -> tuple[str, ...]:
        """All data that depend on these nodes, through both kinds of input."""
        return self._reached(names, propagating=False)

    def affected(self, *names: str) -> tuple[str, ...]:
        """The downstream data that a change to these nodes would reach."""
        return self._reached(names, propagating=True)

    def impact(self, *names: str) -> Impact:
        """Preview a change and show which assumptions limit its reach."""
        with self._reading():
            starts = [self._id(name) for name in names]
            hit = self._walk(starts, down=True, propagating=True)
            every = self._walk(starts, down=True, propagating=False)
            affected = {row[1] for row in hit if row[5]}
            spared = {row[1] for row in every if row[5]} - affected
            changed = affected.union(starts)
            reached = {row[1] for row in hit if not row[5]}.union(starts)
            stops = [
                row
                for row in every
                if row[4] is not None and row[0] in changed and row[1] not in reached
            ]
            return Impact(
                self._in_order(hit, affected),
                self._in_order(every, spared),
                self._named(stops),
            )

    def path(
        self, source: str, target: str, *, propagating: bool = False
    ) -> tuple[Edge, ...] | None:
        """A shortest route of edges, empty from a node to itself, else None."""
        _flags(propagating=propagating)
        with self._reading():
            start, end, following = self._routes(source, target, propagating)
            arrived = {start: None}
            pending = deque([start])
            while pending and end not in arrived:
                for row in following[pending.popleft()]:
                    if row[1] not in arrived:
                        arrived[row[1]] = row
                        pending.append(row[1])
            if end not in arrived:
                return None
            route = []
            while (row := arrived[end]) is not None:
                route.append(row)
                end = row[0]
            return self._named(route[::-1], in_order=True)

    def paths(
        self, source: str, target: str, *, limit: int, propagating: bool = False
    ) -> tuple[tuple[Edge, ...], ...]:
        """Up to ``limit`` distinct routes. Repeated uses are separate routes.

        Their number can grow exponentially, so exactly ``limit`` results
        means there may be more.
        """
        _flags(propagating=propagating)
        if _integer(limit, "limit") < 1:
            raise ValueError("limit must be positive")
        with self._reading():
            start, end, following = self._routes(source, target, propagating)
            if start == end:
                return ((),)
            found, route, branches = [], [], [iter(following[start])]
            while branches and len(found) < limit:
                row = next(branches[-1], None)
                if row is None:
                    branches.pop()
                    if route:
                        route.pop()
                elif row[1] == end:
                    found.append(self._named([*route, row], in_order=True))
                else:
                    route.append(row)
                    branches.append(iter(following[row[1]]))
            return tuple(found)

    def check(self) -> tuple[str, ...]:
        """Scan the whole file and describe every integrity problem found."""
        with self._reading():
            damage = [row[0] for row in self._db.execute("PRAGMA integrity_check")]
            if damage != ["ok"]:
                return tuple(damage)
            problems = [
                f"broken reference in {row[0]}"
                for row in self._db.execute("PRAGMA foreign_key_check")
            ]
            for message, query in _CHECKS:
                problems += [f"{message}: {row[0]}" for row in self._db.execute(query)]
            try:
                _dependency_order(
                    self._db.execute(f"{_INPUTS} input i UNION ALL {_OUTPUTS} output o")
                )
            except GraphError as error:
                problems.append(str(error))
            return tuple(problems)

    # --- Internals ----------------------------------------------------------

    def _scalar(self, query: str, *values: object) -> object:
        row = self._db.execute(query, values).fetchone()
        return None if row is None else row[0]

    def _is_empty(self) -> bool:
        return (
            self._scalar("PRAGMA application_id") == 0
            and self._scalar("PRAGMA user_version") == 0
            and self._scalar("SELECT count(*) FROM sqlite_schema") == 0
        )

    def _id(self, name: str, kind: str = "node") -> int:
        if not isinstance(name, str):
            raise TypeError("names must be strings")
        node = self._scalar("SELECT id FROM node WHERE name = ?", name)
        if node is None:
            raise UnknownName(f"unknown name: {name}", [name])
        if kind != "node" and self._is_datum(node) != (kind == "datum"):
            wanted = "a datum" if kind == "datum" else "an operation"
            raise UnknownName(f"not {wanted}: {name}", [name])
        return node

    def _is_datum(self, node: int) -> bool:
        return self._scalar("SELECT 1 FROM datum WHERE id = ?", node) is not None

    def _producer(self, datum: int) -> int | None:
        return self._scalar("SELECT operation FROM output WHERE datum = ?", datum)

    def _names(self, nodes: Iterable[int]) -> dict[int, str]:
        return dict(
            self._db.execute(
                "SELECT n.id, n.name FROM json_each(?) j CROSS JOIN node n ON n.id = j.value",
                (json.dumps(list(nodes)),),
            )
        )

    def _insert_node(self, name: str, description: str) -> int:
        _name(name)
        _text(description, "description")
        if name in self:
            raise GraphError(f"already defined: {name}", [name])
        return self._db.execute(
            "INSERT INTO node(name, description) VALUES(?, ?)", (name, description)
        ).lastrowid

    def _insert_datum(
        self, name: str, description: str, version: str | None, content: str | None, pending: bool
    ) -> int:
        node = self._insert_node(name, description)
        self._db.execute(
            "INSERT INTO datum VALUES(?, ?, ?, ?)", (node, version, content, int(pending))
        )
        return node

    def _insert_inputs(self, operation: int, inputs: list[Input]) -> None:
        self._db.executemany(
            "INSERT INTO input VALUES(?, ?, ?, ?, ?)",
            [
                (operation, position, self._id(use.data, "datum"), use.role, use.assumption)
                for position, use in enumerate(inputs)
            ],
        )

    def _pending_inputs(self, operation: int) -> list[str]:
        rows = self._db.execute(
            """SELECT n.name FROM input i JOIN datum d ON d.id = i.datum
            JOIN node n ON n.id = d.id
            WHERE i.operation = ? AND i.assumption IS NULL AND d.pending ORDER BY i.position""",
            (operation,),
        )
        return list(dict.fromkeys(row[0] for row in rows))

    def _set_assumption(
        self, operation: str, position: int, assumption: str | None
    ) -> tuple[str, ...]:
        _integer(position, "position")
        with self.transaction():
            inputs = list(self.operation(operation).inputs)
            if position not in range(len(inputs)):
                raise GraphError(f"{operation} has no input at position {position}", [operation])
            inputs[position] = replace(inputs[position], assumption=assumption)
            return self.rewire(operation, inputs)

    def _reject_cycle(self, operation: int, name: str) -> None:
        # Assumptions change what propagates, not what depends on what.
        rows = self._walk([operation], down=False, propagating=False)
        if any(row[0] == operation for row in rows):
            raise GraphError(f"{name} would depend on its own output", [name])

    def _mark(self, starts: Iterable[int], also: Iterable[int] = ()) -> tuple[str, ...]:
        rows = self._walk(starts, down=True, propagating=True)
        nodes = {row[1] for row in rows if row[5]}.union(also)
        self._db.executemany(
            "UPDATE datum SET pending = 1 WHERE id = ?", [(node,) for node in nodes]
        )
        return self._in_order(rows, nodes)

    def _removal(self, starts: Iterable[int]) -> list[int]:
        rows = self._db.execute(
            """WITH RECURSIVE doomed(id) AS (
                SELECT value FROM json_each(?)
                UNION SELECT i.operation FROM doomed CROSS JOIN input i ON i.datum = doomed.id
                UNION SELECT o.datum FROM doomed CROSS JOIN output o ON o.operation = doomed.id
                UNION SELECT o.operation FROM doomed CROSS JOIN output o ON o.datum = doomed.id
            ) SELECT id FROM doomed ORDER BY id""",
            (json.dumps(list(starts)),),
        )
        return [row[0] for row in rows]

    def _walk(self, starts: Iterable[int], *, down: bool, propagating: bool) -> list[tuple]:
        """Every edge reachable from these nodes in one direction."""
        near, far = ("source", "target") if down else ("target", "source")
        columns = {"i": ("datum", "operation"), "o": ("operation", "datum")}
        joins, steps = {}, {}
        for alias, table in (("i", "input"), ("o", "output")):
            ends = dict(zip(("source", "target"), columns[alias], strict=True))
            joins[alias] = f"reach CROSS JOIN {table} {alias} ON {alias}.{ends[near]} = reach.id"
            steps[alias] = f"{alias}.{ends[far]}"
        if propagating:
            joins["i"] += " AND i.assumption IS NULL"
        return self._db.execute(
            f"""WITH RECURSIVE reach(id) AS (
                SELECT value FROM json_each(?)
                UNION SELECT {steps["i"]} FROM {joins["i"]}
                UNION SELECT {steps["o"]} FROM {joins["o"]}
            ) {_INPUTS} {joins["i"]} UNION ALL {_OUTPUTS} {joins["o"]}""",
            (json.dumps(list(starts)),),
        ).fetchall()

    def _in_order(self, rows: list[tuple], wanted: set[int]) -> tuple[str, ...]:
        names = self._names(wanted)
        return tuple(names[node] for node in _dependency_order(rows, wanted) if node in wanted)

    def _reached(self, names: Iterable[str], *, propagating: bool) -> tuple[str, ...]:
        with self._reading():
            starts = [self._id(name) for name in names]
            rows = self._walk(starts, down=True, propagating=propagating)
            return self._in_order(rows, {row[1] for row in rows if row[5]})

    def _routes(
        self, source: str, target: str, propagating: bool
    ) -> tuple[int, int, dict[int, list[tuple]]]:
        """Edges on some route between the two, by source node."""
        start, end = self._id(source), self._id(target)
        useful = {row[0] for row in self._walk([end], down=False, propagating=propagating)} | {end}
        following = defaultdict(list)
        for row in self._walk([start], down=True, propagating=propagating):
            if row[1] in useful:
                following[row[0]].append(row)
        # Only a damaged file has a cycle, but following one would never end.
        _dependency_order(row for rows in following.values() for row in rows)
        for rows in following.values():
            rows.sort(key=lambda row: (row[1], row[2]))
        return start, end, following

    def _named(self, rows: Iterable[tuple], *, in_order: bool = False) -> tuple[Edge, ...]:
        """Turn rows into edges, sorted by operation, inputs first, unless ordered."""
        if not in_order:
            rows = sorted(rows, key=lambda row: (row[0] if row[5] else row[1], row[5], row[2]))
        names = self._names({node for row in rows for node in row[:2]})
        return tuple(
            Edge(
                names[source],
                names[target],
                EdgeKind.PRODUCES
                if is_output
                else EdgeKind.DEPENDS
                if assumption is None
                else EdgeKind.IGNORES,
                position,
                role,
                assumption,
            )
            for source, target, position, role, assumption, is_output in rows
        )

    def _neighbors(self, name: str, of_input: str, of_output: str) -> tuple[Edge, ...]:
        with self._reading():
            node = self._id(name)
            return self._named(
                self._db.execute(
                    f"""{_INPUTS} input i WHERE {of_input} = ?1
                    UNION ALL {_OUTPUTS} output o WHERE {of_output} = ?1""",
                    (node,),
                )
            )


_CHECKS = (
    (
        "node is not exactly one of datum and operation",
        """SELECT name FROM node WHERE
        (id IN (SELECT id FROM datum)) + (id IN (SELECT id FROM operation)) <> 1""",
    ),
    (
        "operation without inputs",
        """SELECT name FROM node JOIN operation USING(id)
        WHERE id NOT IN (SELECT operation FROM input)""",
    ),
    (
        "operation without outputs",
        """SELECT name FROM node JOIN operation USING(id)
        WHERE id NOT IN (SELECT operation FROM output)""",
    ),
    (
        "gap in input positions",
        """SELECT name FROM input JOIN node ON id = operation
        GROUP BY operation HAVING max(position) <> count(*) - 1""",
    ),
    (
        "gap in output positions",
        """SELECT name FROM output JOIN node ON id = operation
        GROUP BY operation HAVING max(position) <> count(*) - 1""",
    ),
    (
        "not pending although an input is",
        """SELECT DISTINCT n.name FROM datum d JOIN input i ON i.datum = d.id
        JOIN output o ON o.operation = i.operation JOIN datum t ON t.id = o.datum
        JOIN node n ON n.id = t.id
        WHERE d.pending AND i.assumption IS NULL AND NOT t.pending""",
    ),
)
