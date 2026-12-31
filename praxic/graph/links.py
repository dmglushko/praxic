"""The map of an operation: which output depends on which input, and why not.

People only declare rules, on a template or on one operation. Everything here
is worked out from them on request, so there is no copy that can be wrong.
"""

from typing import NamedTuple


class Edge(NamedTuple):
    port: str
    input: str  # the data that the operation really gets
    follows: str  # where tracing goes: a claim that speaks for the input, or the input
    ignored: bool  # True if this output does not depend on the input
    source: str  # who says so: "operation", "template", or "" for the default
    given: tuple  # the inputs that the claim was made for
    unused: tuple  # (claim, reason) for each claim that does not count here

    @property
    def needs(self):
        """The data whose state decides whether this output is up to date."""
        return {self.follows} if self.ignored else {self.input, self.follows}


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

    def digest(self, data):
        return self._once("digest", data, self._digest)

    def _digest(self, data):
        row = self.graph.records.data[data]
        return self.graph.digest_of(row, self.text(row) if row["kind"] == "claim" and row["lean"] else None)

    def text(self, row):
        """The text of a claim. Each one is read once, because shared storage can be slow."""
        return self._once("text", row["content"], lambda _: self.graph.contents(row))

    # What people said ------------------------------------------------------------

    def said(self, op, output, port):
        """Who speaks about one square of the map, and the rules.

        What an operation says replaces what its template says, also when its
        claim no longer counts. So losing a claim never makes a map looser.
        """
        folder = port.partition("/")[0] + "/" if "/" in port else None
        for source, key in (("operation", op["name"]), ("template", op["does"])):
            found = self.rules(key)
            for name in filter(None, (port, folder)) if found else ():
                if rows := found.get((output, name)):
                    return source, rows
        return "", ()

    def rules(self, of):
        """{(output, input): [rule]}"""
        return self._once("rules", of, self._rules)

    def _rules(self, of):
        found = {}
        for row in self.graph.records.rules_of(of):
            found.setdefault((row["output"], row["input"]), []).append(row)
        return found

    def claims(self, data):
        """Every claim that someone wrote into the map of this output, whether it counts or not."""
        if op := self.maker(data):
            for port in op["inputs"]:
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
            for other in {*self.declared(key), *self.claims(key)} - found:
                found.add(other)
                todo.append(other)
        return found

    def above(self, data):
        """All that must be known before this data: real inputs, and claims that may count."""
        return {*self.declared(data), *(c for c in self.claims(data) if data not in self.evidence(c))}

    def declared(self, data):
        return self._once("declared", data, self.graph.needs)

    # Choices -----------------------------------------------------------------------

    def step(self, data):
        """The chosen operation that makes this data, or that this value was written for."""
        return self._once("step", data, self.graph.step)

    def steps(self, decision):
        """({operation: its declaration} that this decision stands for now, why it stands for none).

        Its contents are read once, by ``choices.follow``. Here we only compare
        whether that still is what the decision says and what is declared.
        """
        return self._once("steps", decision, self._steps)

    def _steps(self, decision):
        records, said = self.graph.records, self.graph.records.data[decision]["followed"]
        if not self.graph.is_decision(decision):
            return {}, None
        if not said or said["digest"] != self.digest(decision):
            return {}, "its steps are not declared yet"
        if "error" in said:
            return {}, said["error"]
        for name, step in said["steps"].items():
            if name not in records.ops:
                return {}, f"its step {name} was removed"
            if self.graph.declaration(records.ops[name]) != step:
                return {}, f"its step {name} was changed"
            if (by := records.ops[name].get("chosen")) not in (None, decision):
                return {}, f"its step {name} belongs to {by} now"
        return said["steps"], None

    def needs(self, data):
        """What its freshness depends on. An input that a claim excuses is not part of it."""
        needs = set().union(*(edge.needs for edge in self.edges(data)))
        if step := self.step(data):
            needs.add(step["chosen"])
        return needs

    # The map ---------------------------------------------------------------------

    def edges(self, data):
        """What one output depends on, input by input."""
        return self._once("edges", data, self._edges)

    def _edges(self, data):
        op, found = self.maker(data), []
        for port, source in op["inputs"].items() if op else ():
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
        withdrawn = self.graph.records.data[row["claim"]]["withdrawn"] is not None
        return withdrawn, self.maker(row["claim"]) is None

    def _objection(self, data, op, row):
        """Why a claim does not count for this output, or None.

        A rule is made for exact contents, and speaks for this operation if
        the operation has the same ones.
        """
        claim, then = row["claim"], row["pinned"]
        if data in self.evidence(claim):
            return "this result is evidence for it"
        if then[""] != self.graph.recipe(op):
            return "the command changed since"
        for port in row["given"]:
            now = self.digest(op["inputs"][port])
            if now is None:
                return f"{port} has no contents yet"
            if now != then[port]:
                return f"it was made for another {port}"
        if row["depends"]:
            return None  # the claim is a reason to trust the input. Its state shows in the result
        if self.graph.records.data[claim]["withdrawn"] is not None:
            return "it is withdrawn"
        state = self.state(claim)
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
        records = self.graph.records
        ops = {name: records.ops[name] for name in records.users.get(data, ())}
        if owners := {one["owner"] for one in records.rules.values() if one["claim"] == data}:
            ops |= {op["name"]: op for op in records.ops.values() if {op["name"], op["does"]} & owners}
        made = {d: None for op in ops.values() for d in op["outputs"].values()}
        return [(o, e) for o in made for e in self.edges(o) if data in (e.input, e.follows)]

    def chosen(self, decision):
        """What the operations that this decision chose, now or earlier, make and were given as values."""
        ops = [self.graph.records.ops[name] for name in self.graph.records.chosen.get(decision, ())]
        return [d for op in ops for d in (*op["outputs"].values(), *(op["inputs"][p] for p in op.get("inline", ())))]
