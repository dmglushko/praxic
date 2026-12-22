# Praxic

Praxic helps AI agents run experiments, trace results to their inputs and
build arguments that [Lean](https://lean-lang.org) can check.

The [redesign](vision.md) puts computations and arguments in one logical
graph. Each `Execute` takes the actual program as data. Follow the links
backwards to inspect a result or forwards to see what a change affects.
Run history and cached values live outside the graph.

Praxic is experimental. Interfaces and record formats may change without
backwards compatibility.

## Try the logical graph

From a Linux checkout with Python 3.11 or newer, run the
[heat equation example](examples/logical_graph/heat.py).

```bash
python3 -m examples.logical_graph.heat
```

The example builds and reopens a temporary graph. It shows why a change to
one binary affects both solutions and a proof check, then changes a library
assumption for just one mesh. It declares the computations without running
the solver or checker. See the [graph guide](docs/graph.md) to create and
edit a persistent graph.

## Try the evidence CLI

The existing evidence CLI and workflow manager still use their own records.
From a trusted Linux checkout with Python 3.11 or newer, this runs without
installation or network access.

```bash
work=$(mktemp -d)
python3 -B -m examples.workflow.adaptive "$work/project" > "$work/ids.json"
field() { python3 -c "import json, sys; print(json.load(sys.stdin)$1)" < "$work/ids.json"; }
evidence() { python3 -B -m praxic_evidence --root "$work/project" "$@"; }

evidence review "$(field '["statement"]')"
evidence trace "$(field '["statement"]')" --files
evidence what-if "$(field '["levels"][1]["result"]')"
```

The example simulates cooling in four steps, choosing each step from the last
result. Its final statement says that the last file reports 2 mK. The review
says `Proposed` because Lean has not checked a proof yet. The trace follows it back
to every run and code file, and the last command previews what would be lost
without the second reading. The
[workflow example](examples/workflow/README.md) continues with the proof.

To install the `praxic` command, run `python3 -m venv VENV` and
`VENV/bin/python -m pip install .`. Praxic needs only the Python standard
library. Proofs also need [Lean 4.37.0](docs/lean.md#lean-release-and-sandbox).

## Documentation

- **[Guide](docs/agents.md)**: use Praxic, from the first run to sharing a result
- **[Lean proofs](docs/lean.md)**: write and check arguments
- **[Architecture](docs/architecture.md)**: how it works inside
- **[Design decisions](docs/decisions.md)** and [contributing](CONTRIBUTING.md)

The guide links to the detailed pages on workflows, worker pools and data
selection.

A `supported` result is conditional on its evidence and assumptions. It does not
establish physical truth or show that a record is complete. Run only programs
you trust. Project records may contain private inputs, paths and output.
