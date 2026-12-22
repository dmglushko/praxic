# Keep a logical dependency graph

`praxic_evidence.logical` stores one dependency graph in one SQLite file. It
answers what a datum depends on and what to reconsider when something
changes. It is experimental and separate from the evidence store in
`.praxic`. It never runs, schedules or fetches anything.

- A **datum** is a logical value with a unique name. It exists whether or not
  anyone has its bytes. Code, binaries, flags, runtimes, specifications and
  proofs are data like any other.
- An **operation** is one concrete Execute. It has ordered inputs and one or
  more ordered outputs. Input 0 is the program it executes.
- Every datum has at most one producer, and nothing can depend on itself.

```python
from praxic_evidence.logical import Input, LogicalGraph

g = LogicalGraph("study.db", create=True)
for name in ("compiler", "source", "mesh", "checker", "proof"):
    g.add(name)
g.add("libm", version="2.41")

g.execute("compile", ["compiler", "source"], ["solver"])
g.execute(
    "solve",
    [Input("solver", "program"), "mesh", Input("libm", assumption="rounding is negligible")],
    ["solution"],
)
g.execute("verify", ["checker", "solver", "proof"], ["verdict"])

assert set(g.affected("solver")) == {"solution", "verdict"}
assert "proof" not in g.upstream("solution")
```

Inputs must already exist. They can repeat and carry an optional role.
Put the program first. `g.operation("solve").program` returns input 0
regardless of its role. The program is an ordinary input, and the graph
does not check that it can be executed.
Outputs are new data. `LogicalGraph()` without a path stays in memory.
Run [a complete example](../examples/logical_graph/heat.py) with
`python3 -m examples.logical_graph.heat`.

## Choose what propagates, per use

An input propagates changes unless it carries an `assumption`, the reason its
changes can be ignored. The assumption belongs to that one use. The same
datum can propagate elsewhere, even in another position of one operation.

```python
assert g.downstream("libm") == ("solution",)  # still a dependency
assert g.affected("libm") == ()  # but changes stop here
assert g.impact("libm").assumptions[0].assumption == "rounding is negligible"
assert g.update("libm", version="2.42") == ()
```

A datum is affected if any route of propagating inputs reaches it. Ignored
inputs still count for tracing, cycles and removal. The graph records the
assumption and cannot tell whether it is true.

`ignore_changes(operation, position, assumption)` adds or rewords an assumption.
It does not settle anything already in doubt. `follow_changes(operation,
position)` drops one and marks the outputs, since changes may have been missed.

## Edit dependencies and review changes

A name is an identity. `version` and `content` (a SHA-256 digest) describe
its current value. Two data can have equal content and stay unrelated. Keep
one datum and update its version when consumers should see "the library, at
whatever version". Add a second datum when both versions matter, then
`rewire` the operations that should use it.

`rewire(operation, inputs)` replaces the entire input list. Repeat
the inputs you want to keep, with their roles and assumptions, and keep the
program first. Changing which data are used, their roles or their order
always marks the outputs, even for an ignored input, because an assumption
about one datum does not cover its replacement.

Edits mark affected data as **pending**. This means the declaration needs
another look. It says nothing about caches or runs.

| Call | Marks |
| --- | --- |
| `update(name, content=, version=)` | everything affected, if a recorded value changed or was cleared |
| `reconsider(*names)` | the named data and everything affected |
| `rewire(operation, inputs)` | outputs and everything affected, unless only assumptions were added or reworded |
| `detach(operation)` | its outputs, which stay without a producer, and everything affected |
| `execute(..., adopt=True)` | existing data that gain a producer, and everything affected |
| `describe(name, text)` | nothing |

Recording a value that was unknown marks nothing. If the datum did change
before you recorded it, call `reconsider`.

After redoing or reviewing the work elsewhere, call `settle(name)`, optionally
with the new `content` or `version`. Inputs that propagate must be settled
first. `pending()` lists data in an order that works. Downstream data stay
pending even if the new content is the same, so settle each one.

```python
g.reconsider("solver")
for name in g.pending():
    g.settle(name)
assert g.pending() == ()
```

## Delete nodes

Preview a deletion with `removal(name)`. Removing a datum also requires
removing every operation that uses it. A producer and all its outputs
go together, so deleting just one output can affect its siblings and
their consumers. Use `detach(operation)` to keep the outputs as roots.

`remove(*names)` raises `StillUsed` if you leave out any required nodes.
The exception's `names` lists them. Passing `cascade=True` deletes the
whole set as it stands at the time of the call. For a reviewed deletion,
pass the previewed names explicitly so any new dependents block removal.
There is no history or undo. Copy the closed file first if you may want
it back.

## Look around

- `data()`, `data(content=digest)`, `operations()`, `datum(name)` and
  `operation(name)` list and describe nodes.
- `incoming(name)`, `outgoing(name)` and `edges()` return directed edges of
  kind `depends`, `ignores` or `produces`, with position, role and assumption.
- `upstream(name)` and `downstream(name)` return all data reachable through
  any input. `upstream(name, propagating=True)` and `affected(name)` skip
  ignored inputs. Results put dependencies first. All accept operations too.
- `impact(name)` separates affected data from data spared by assumptions.
- `path(a, b)` gives a shortest route. `paths(a, b, limit=n)` lists several.

## Storage

Each edit is one transaction. Group several with `with g.transaction():`.
If the block raises, none of it is kept. Bulk loading in one transaction is
also much faster. Invalid graph edits raise `GraphError`. Invalid arguments
can raise `TypeError` or `ValueError`. Locking and disk failures raise
`sqlite3.Error`.

SQLite 3.38 or newer is needed, for `STRICT` tables and built-in `json_each`.
Use a local filesystem. One process writes at a time and others wait up to
`timeout` seconds. Open with `readonly=True` to inspect. Opening refuses files
that are not logical graphs. `check()` scans the file and lists damage.
It cannot tell whether the declared dependencies are complete or correct.
