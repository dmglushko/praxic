# Develop Praxic

Use a trusted checkout and Python 3.11+ on Linux. Run from the repository root.
[Install Snakemake](docs/engines/snakemake.md) first. The suite runs real graphs.

```sh
export PRAXIC_MANAGER_PYTHON="$HOME/.cache/praxic/fieldtrial/snakemake/venv/bin/python"
python3 -B -m unittest discover -s tests
python3 -B -m praxic_evidence --help
```

The default suite uses temporary directories and local commands. It needs no
network access, services or external datasets. To lint, run
`ruff check praxic_evidence tests examples`. Packaging uses setuptools.

Run optional real [Lean checks](docs/formal.md) on a supported host with
`PRAXIC_LEAN_TOOLCHAIN=/path/to/lean-4.37.0-linux python3 -B -m unittest discover -s tests`.
Without this setting the toolchain-dependent tests skip. Optional evidence and
instrument tests have separate switches. The [field trial guide](examples/engines/README.md)
describes their environments and [test driver](examples/engines/check.sh).

Keep scientific examples under `examples/`. For a new checker, name the
exact statement, evidence and assumptions. Version the rule, test an accepted
case, a plausible false positive and an incomplete record. Exercise the
installed CLI from a clean directory as well as the Python interface. Reads
must never launch a process or write to the inspected store. Explicit
`science replay` runs the trusted Lean verifier in a scratch directory
and leaves the inspected store unchanged.

Update the relevant [guide](docs/agents.md) and [decision log](docs/decisions.md)
for changes to observable behavior. Keep examples synthetic and redistributable.
Do not check in a generated project, credentials or private inputs.
