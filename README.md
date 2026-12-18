# Praxic

This branch uses [redun](docs/engines/redun.md) for new file graphs.
Follow the setup guide, then point Praxic at the manager environment.

```bash
export PRAXIC_MANAGER_PYTHON="$HOME/.cache/praxic/fieldtrial/redun/venv/bin/python"
```

[Run a graph](docs/engines.md) or [connect it to Lean](docs/lean-projects.md).
You can inspect saved runs from any manager without installing it. Plans
from Praxic’s native scheduler are read-only on this branch.
Use `engine="poisson"` with the [original Poisson runner](docs/engines/poisson.md) for a second comparison.

Praxic records computational experiments and checks what their results support.
An external agent chooses what to run. Another agent can ask which assumptions a
finding depends on, which conclusions a correction affects, and which of them
still have independent support.

Start with the [local workflow, Lean proof and withdrawal walkthrough](docs/handoff.md).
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

redun schedules the stages. Praxic records each worker and its outputs.
Placement, recording, reuse and comparison have separate policies.
You can still inspect results from the [Poisson manager comparison](docs/evaluation.md)
without installing the original schedulers. See the [comparison guide](docs/evaluation.md#reopen-a-comparison-implementation)
for the source revision of the original launchers and Slurm fixtures.

This variant also includes the [shared Slurm bridge](docs/engines/slurm-bridge.md) for redun and the original Poisson runner.

## Try it

Use Linux with Python 3.11 or newer. From a trusted checkout, the CLI and
example run without installation or network access.

```bash
work=$(mktemp -d)
python3 examples/calibration/demo.py "$work/project" > "$work/ids.json"
key() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$work/ids.json" "$1"; }
evidence() { python3 -m praxic_evidence --root "$work/project" "$@"; }

evidence use "$(key A)" --at "$(key intermediate)"
evidence use "$(key A)"
evidence impact "$(key correction)" --since "$(key original)"
evidence trace "$(key decision)" --files
```

The example runs a generator, captures its output and imports two simulated
references. The error limit is 3 units. A correction raises the first bound for
case A from 3 to 4, so that argument can no longer establish the claim. A
second reference gives a bound of 2. The downstream decision regains support
without repeating the experiment. Case B stays supported throughout.
To find all the studies that used that version of the generator, take its
code digest from the trace and run `evidence impact --digest DIGEST`.

For a separate installation use `python3 -m venv /path/to/venv` and
`/path/to/venv/bin/python -m pip install .`. The console command is
`/path/to/venv/bin/praxic`. The core needs only the Python standard library.
Install Lean separately for proofs.

## Read the record

- [Find a result, replay a proof and preview a change](docs/handoff.md)
- [Save a reusable experiment](docs/experiments.md) and [configure its policies](docs/policies.md)
- [Propose statements, cite papers, check deductions and replay saved proofs](docs/science.md)
- [Trace an ordinary Lean project to its experimental results](docs/lean-projects.md)
- [Run a file graph, set CPU masks, track libraries and inspect recorded evidence](docs/engines.md)
- [Reproduce the screened-slab experiments](examples/engines/README.md)
- [Plan, run, cache and resume a workflow](docs/workflows.md)
- [Compare repeated solver runs and audit timing reuse](docs/comparisons.md)
- [Agent commands and examples](docs/agents.md)
- [Verify a calibrated bound with optional Lean](docs/formal.md)
- [Data model, checks and trust assumptions](docs/architecture.md)
- [Milestones](docs/roadmap.md) and [design decisions](docs/decisions.md)
- [What a new agent recovered from the records alone](docs/verification.md)
- [Test and contribution guide](CONTRIBUTING.md)

A result marked `supported` is conditional on the stated evidence and
assumptions. Local records alone cannot prove a complete history or establish
physical truth. Only run programs you trust. Project records may contain
private inputs, paths, command arguments and output.
