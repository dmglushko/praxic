# Praxic

Praxic records computational experiments and checks what their results support.
An external agent chooses what to run. Another agent can ask which assumptions a
finding depends on, which conclusions a correction affects, and which of them
still have independent support.

Run a local workflow from an ordered JSON plan or choose each step in Python.
Each step can run fresh, reuse verified files or look up a named result.
Praxic connects each output to its producer and flags changes behind a
reused name on dependent claims. See the [two-step and adaptive examples](examples/workflow/README.md).

The previous Studio and workflow implementation is preserved on the local
branch `dm/pre-ai-first` at [dc6cbc8](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9).
The two data formats are separate.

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
`/path/to/venv/bin/praxic`. No third-party Python packages are needed at
runtime. Use a separate environment from the legacy CLI, which has the same
command name.

## Read the record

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
