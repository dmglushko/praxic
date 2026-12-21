# Praxic

Praxic lets AI agents do computational research whose results can be checked. An
agent runs experiments, traces every number to the run that produced it and
builds arguments on those numbers that [Lean](https://lean-lang.org) verifies.

**experiment → data → conclusion**

When an input or assumption turns out to be wrong, Praxic shows which
conclusions depended on it and which still stand. Read [the vision](vision.md)
for what we are building and why.

Praxic is experimental. Interfaces and record formats may change without
backwards compatibility.

## Try it

Use Linux with Python 3.11 or newer. From a trusted checkout, this runs without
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
