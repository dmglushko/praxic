# Praxic

Praxic is experimental. Interfaces, evidence formats and support rules may change without backwards compatibility.

Praxic records computational experiments and checks what their results support.
An external agent chooses what to run. Another agent can ask which assumptions a
finding depends on, which conclusions a correction affects, and which of them
still have independent support. Read [the vision](vision.md) for what we are
building and why.

Start with the [project client and review guide](docs/core.md). Given a copy
and independently supplied IDs, run `praxic --root copy verify ID --snapshot PIN`.
For a trusted local project, `review` uses saved indexes for faster inspection.
Add `--require supported` to gate a decision. Add `--include paths,legend` to
trace accepted and blocked arguments to individual readings. The same operations
are available in Python through `from praxic_evidence import client as px` and `px.open("copy")`.

To [transfer files and selected measurements](docs/core.md#transfer-selected-files),
preview the size and disclosure, then choose a lightweight export for use
with the project or a self-contained bundle for offline checks.

For a Lean proof and a withdrawal end to end, see the [local walkthrough](docs/handoff.md).
An [**Experiment**](docs/experiments.md) saves a runnable plan or records
how data were produced. A **Result** names a file or selects a
specific observation. A **Hypothesis** becomes a **Conclusion** when Lean
checks a proof under its stated premises. An **Assumption** remains unchecked.
A **Note** preserves context. A conclusion can support the next proof, and a
withdrawn premise can cut off one line of support while another survives.

You can also [write ordinary Lean files](docs/lean-projects.md). Export
observations and hypotheses as importable modules, or start with your own
Lean project. Praxic follows the proofs back to individual assumptions,
definitions and experiments. An unfamiliar axiom starts unresolved.

Praxic runs [independent stages in parallel on one Linux host](docs/engines.md).
New plans use up to four slots by default. Set `jobs=1` for serial execution.
For adaptive branches, per-task resource requests or Slurm allocations,
use a [native worker pool](docs/pools.md). The workers share a queue while
the evidence database stays on its local host.
Placement, recording, reuse and comparison have separate policies.
Runs from the [Poisson manager comparison](docs/evaluation.md) stay in their
stores. Praxic revision d50d0d5 still checks them. See the [comparison guide](docs/evaluation.md#reopen-a-comparison-implementation)
for the source revision of the original launchers and Slurm fixtures.

## Try it

Use Linux with Python 3.11 or newer. From a trusted checkout, the CLI and
example run without installation or network access.

```bash
work=$(mktemp -d)
python3 -B -m examples.workflow.adaptive "$work/project" > "$work/ids.json"
field() { python3 -c "import json, sys; print(json.load(sys.stdin)$1)" < "$work/ids.json"; }
evidence() { python3 -B -m praxic_evidence --root "$work/project" --json "$@"; }

statement=$(field '["statement"]')
evidence science status "$statement"
evidence science trace "$statement" --files
evidence science what-if "$(field '["levels"][1]["result"]')"
```

The example simulates cooling in four steps. Each step reads the previous
file, and the controller records why it chose the next interval. The final
statement says the last file reports 2 mK. It stays a Hypothesis until Lean
checks it. The trace follows it back through every result, execution and
code file. The preview shows which objects would be lost if the second
reading were withdrawn, without changing any record. To find all the studies
that used that version of the simulation code, take its digest from the
trace and run `evidence science impact DIGEST --digest`. The
[workflow example](examples/workflow/README.md) continues with the proof.

For a separate installation use `python3 -m venv /path/to/venv` and
`/path/to/venv/bin/python -m pip install .`. The console command is
`/path/to/venv/bin/praxic`. The core needs only the Python standard library.
Install Lean separately for proofs.

New projects need Python's standard `sqlite3` module. Projects with separate
JSON record files stay untouched. Open them with revision `8b3fae0`.
See [graph storage changes and trade-offs](docs/storage.md) and
[recovery after an interrupted write](docs/architecture.md#storage-and-identity).

## Read the record

- [Find a result, replay a proof and preview a change](docs/handoff.md)
- [Save a reusable experiment](docs/experiments.md) and [configure its policies](docs/policies.md)
- [Propose statements, cite papers, check deductions and replay saved proofs](docs/science.md)
- [Trace an ordinary Lean project to its experimental results](docs/lean-projects.md)
- [Run a file graph, set CPU masks, track libraries and inspect recorded evidence](docs/engines.md)
- [Reproduce the screened-slab experiments](examples/engines/README.md)
- [Plan, run, cache and resume a workflow](docs/workflows.md)
- [Compare repeated runs under an explicit policy](docs/comparison-table.md)
- [Agent commands and examples](docs/agents.md)
- [Data model, checks and trust assumptions](docs/architecture.md)
- [Milestones](docs/roadmap.md) and [design decisions](docs/decisions.md)
- [What a new agent recovered from the records alone](docs/verification.md)
- [Test and contribution guide](CONTRIBUTING.md)

A result marked `supported` is conditional on the stated evidence and
assumptions. Local records alone cannot prove a complete history or establish
physical truth. Only run programs you trust. Project records may contain
private inputs, paths, command arguments and output.
