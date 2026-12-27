"""The map of an operation: which output depends on which input, and why not.

People only write statements, on a template or on one operation. Everything here
is worked out from them on request, so there is no copy that can be wrong.
"""

import json
from typing import NamedTuple


class Edge(NamedTuple):
    port: str
    input: int  # the data that the operation really gets
    follows: int  # where tracing goes: a claim that speaks for the input, or the input
    ignored: bool  # True if this output does not depend on the input
    source: str  # who says so: "operation", "template", or "" for the default
    given: tuple  # the inputs that the claim was made for
    unused: tuple  # (claim, reason) for each claim that does not count here


class Links:
    """One look at the graph. Make a new one after a change, also of a file."""

    def __init__(self, graph, *, shallow=False):
        self.graph = graph
        self.shallow = shallow  # take what lies further up as it is
        self.known = {}  # {data: its state}, filled by Graph.states
        self._memo = {}

    def _once(self, kind, key, work):
        if (kind, key) not in self._memo:
            self._memo[kind, key] = work(key)
        return self._memo[kind, key]

    def maker(self, data):
        return self._once("maker", data, self.graph.producer)

    def inputs(self, op):
        return self._once("inputs", op, lambda key: {r["port"]: r["data"] for r in self.graph._all(
            "SELECT port, data FROM input WHERE operation = ? ORDER BY rowid", key)})

    def row(self, data):
        return self._once("row", data, lambda key: self.graph._one("SELECT * FROM data WHERE id = ?", key))

    def digest(self, data):
        return self._once("digest", data, lambda key: self.graph.digest_of(self.row(key)))

    def recipe(self, op):
        return self._once("recipe", op["template"] or op["kind"], lambda _: self.graph.recipe(op))

    # What people said ------------------------------------------------------------

    def said(self, op, output, port):
        """Who speaks about one square of the map, and their statements.

        What an operation says replaces what its template says, also when its
        claim no longer counts. So losing a claim never makes a map looser.
        """
        folder = port.partition("/")[0] + "/" if "/" in port else None
        for source, key in (("operation", op["id"]), ("template", op["template"])):
            if key is None:
                continue
            found = self._once(source, key, lambda k, column=source: self._statements(column, k))
            for name in filter(None, (port, folder)):
                if rows := found.get((output, name)):
                    return source, rows
        return "", ()

    def _statements(self, column, key):
        found = {}
        for row in self.graph._all(f"SELECT * FROM statement WHERE {column} = ? ORDER BY id", key):
            found.setdefault((row["output"], row["input"]), []).append(
                {**dict(row), "given": json.loads(row["given"])})
        return found

    def claims(self, data):
        """Every claim that someone wrote into the map of this output, whether it counts or not."""
        if op := self.maker(data):
            for port in self.inputs(op["id"]):
                for row in self.said(op, op["port"], port)[1]:
                    if row["claim"]:
                        yield row["claim"]

    def evidence(self, claim):
        """Everything a claim could rest on, whichever other claims count.

        No claim speaks for these results. Otherwise it would support itself,
        or two claims each other. Any circle has to pass through a claim, so
        without these links the graph has none.
        """
        return self._once("evidence", claim, self._evidence)

    def _evidence(self, claim):
        found, todo = {claim}, [claim]
        while todo:
            key = todo.pop()
            op = self.maker(key)
            for other in {*(self.inputs(op["id"]).values() if op else ()), *self.claims(key)} - found:
                found.add(other)
                todo.append(other)
        return found

    def above(self, data):
        """All that must be known before this data: real inputs, and claims that may count."""
        op = self.maker(data)
        if op is None:
            return set()
        return {*self.inputs(op["id"]).values(),
                *(c for c in self.claims(data) if data not in self.evidence(c))}

    # The map ---------------------------------------------------------------------

    def edges(self, data):
        """What one output depends on, input by input."""
        return self._once("edges", data, self._edges)

    def _edges(self, data):
        op, found = self.maker(data), []
        for port, source in self.inputs(op["id"]).items() if op else ():
            who, rows = self.said(op, op["port"], port)
            good, unused = [], []
            for row in rows:
                if row["claim"]:
                    why = self._objection(data, op, row)
                    unused.append((row["claim"], why)) if why else good.append(row)
            edge = Edge(port, source, source, False, who, (), tuple(unused))
            if good:
                best = min(good, key=self._rank)
                edge = edge._replace(follows=best["claim"], ignored=not best["depends"],
                                     given=tuple(best["given"]))
            found.append(edge)
        # A claim made for one program says nothing if the program may differ too.
        ignored = {e.port for e in found if e.ignored}
        for i, edge in enumerate(found):
            if edge.ignored and (both := ignored & set(edge.given)):
                why = f"it was made for one {min(both)}, which is ignored here too"
                found[i] = edge._replace(follows=edge.input, ignored=False, given=(),
                                         unused=(*edge.unused, (edge.follows, why)))
        return found

    def _rank(self, row):
        """Show the best supported claim. This never decides whether one counts."""
        claim = self.row(row["claim"])
        return claim["withdrawn"] is not None, self.maker(row["claim"]) is None, row["id"]

    def _objection(self, data, op, row):
        """Why a claim does not count for this output, or None."""
        if data in self.evidence(row["claim"]):
            return "this result is evidence for it"
        if row["recipe"] != self.recipe(op):
            return "the command changed since"
        inputs = self.inputs(op["id"])
        for port, (_, digest) in row["given"].items():
            now = self.digest(inputs[port])
            if now is None:
                return f"{port} has no contents yet"
            if now != digest:
                return f"it was made for another {port}"
        if row["depends"]:
            return None  # the claim is a reason to trust the input. Its state shows in the result
        if self.row(row["claim"])["withdrawn"] is not None:
            return "it is withdrawn"
        state = self.state(row["claim"])
        return None if state in self.graph.FINE else f"it is {state}"

    def state(self, data):
        if data not in self.known:
            if self.shallow:
                return "current"
            self.graph.states([data], links=self)
        return self.known[data]["state"]

    # Forward ---------------------------------------------------------------------

    def users(self, data):
        """[(output, edge)] for every output that gets this data or follows it."""
        rows = self.graph._all(
            "SELECT o.data FROM output o WHERE o.operation IN ("
            "SELECT operation FROM input WHERE data = ?1 "
            "UNION SELECT operation FROM statement WHERE claim = ?1 AND operation IS NOT NULL "
            "UNION SELECT p.id FROM statement s JOIN operation p ON p.template = s.template "
            "WHERE s.claim = ?1) ORDER BY o.data", data)
        return [(r["data"], e) for r in rows for e in self.edges(r["data"]) if data in (e.input, e.follows)]
