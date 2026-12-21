# Develop Praxic

Praxic is experimental. Backwards compatibility is not required. Prefer the
best current design, even when it breaks an earlier API, CLI, record format
or behavior. Do not add compatibility shims solely to preserve old behavior.
Document intentional breaks and test the new contract. Keep existing research
data intact unless the user asks for migration or removal.

Use a trusted checkout and Python 3.11+ on Linux. Run from the repository root.

```sh
python3 -m unittest discover -s tests
python3 -B -m praxic_evidence --help
```

The offline suite uses temporary directories and local commands. It needs no
network access, services or external datasets. Let Python cache bytecode so
new workers can reuse it. For a focused check, run
`python3 -m unittest tests.test_workflow`.

CI runs the same tests on Python 3.11 and 3.14. For a faster local run,
install the optional test tools in a virtual environment and use the CI
command. It uses up to eight workers and keeps each file on one worker
so shared class fixtures run once.

```sh
python3 -m pip install 'pytest>=9' pytest-xdist
python3 -m pytest -q -n logical --maxprocesses=8 --dist=loadfile tests
```

Keep tests compatible with standard-library `unittest`. For text commands,
[run_cli](tests/cli.py) calls the CLI in process. Use `cli_process` when
the test depends on startup, stdin or isolation across calls. To lint,
run `ruff check praxic_evidence tests examples`. Packaging uses setuptools.

Run optional real Lean checks on a [supported host](docs/lean-projects.md#lean-release-and-sandbox) with
`PRAXIC_LEAN_TOOLCHAIN=/path/to/lean-4.37.0-linux python3 -m unittest discover -s tests`.
Without this setting the toolchain-dependent tests skip. Optional evidence and
instrument tests have separate switches. The [field trial guide](examples/engines/README.md)
describes their environments and [test driver](examples/engines/check.sh).

Before changing scheduling or recovery, run the [workflow evaluation](examples/workflow_evaluation/README.md).
It compares payload launches and outputs independently of manager reports.

For a staged research usability study, see the [field study guide](examples/field_studies/README.md).
It uses a separate local data library and runs outside the automated test suite.

Keep scientific examples under `examples/`. For a new checker, name the
exact statement, evidence and assumptions. Version the rule, test an accepted
case, a plausible false positive and an incomplete record. Exercise the
installed CLI from a clean directory as well as the Python interface.
Use `praxic api --describe verify` and `from praxic_evidence import client as px`.
The separate runtime used by the Poisson examples owns the `praxic` Python package. Reads
must never launch a process or write to the inspected store. Explicit
`science replay` runs the trusted Lean verifier in a scratch directory
and leaves the inspected store unchanged.

For a new fixed limit, document what it protects, the evidence for its
value, how failure is reported and when to revisit it. Identify whether
it governs evidence validity, resource use or display. Test both sides of
the boundary. Evidence checks must agree across supported readers and
writers. See [D43](docs/decisions.md#d43-separate-evidence-validity-from-execution-resources).

Update the relevant [guide](docs/agents.md) and [decision log](docs/decisions.md)
for changes to observable behavior. Keep examples synthetic and redistributable.
Do not check in a generated project, credentials or private inputs.
