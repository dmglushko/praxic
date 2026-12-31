# Develop Praxic

Praxic needs Linux, Python 3.11 or newer and nothing else. From a checkout:

```sh
python3 -m tests
python3 -m praxic --help
```

`python3 -m tests` runs the test suite in parallel (up to 4 workers by default,
so several agents can test at the same time) using only the standard library.
Pass a directory, file or dotted test name to run a smaller slice while
iterating, `-k PATTERN` to filter by name, `-j N` to set worker count, or
`--durations N` to list the slowest tests. Plain
`python3 -m unittest discover -t . -s tests` and `python3 -m pytest -q tests`
also work.

All suites that you run with `python3 -m tests` on one machine share 12 slots, also from
other worktrees. A suite that says it is waiting continues when a slot is free.

Tests work in temporary directories, without a network. Those that need Lean are
skipped unless you set `PRAXIC_LEAN` to an unpacked Lean 4.37.0 release. Slurm
tests use small stand-ins for `sbatch`, `squeue` and `scancel`.

Two checks are not part of the suite. After a change to how studies are saved, run
`python3 -m tests.random_machines`, which lets simulated machines disturb each other and
interrupts runs and submissions at random lines. Run it for a few
minutes with several seeds, because it finds rare races only sometimes.
`tests/two_nodes.py` checks a shared filesystem between real machines. Both explain
themselves with `--help`.

Keep tests fast and safe to run in parallel: use per-test temporary directories,
never assume fixed ports or global process names, and synchronize with files or
events instead of long sleeps. Run the smallest test target that covers your
change while iterating, and run the full suite once before finishing.

`tests/scenarios` checks the [promises](docs/promises.md) of the project, and
`tests/*/promises` those of a module. Each test class names the promise it checks.
These change only with approval. Everything else is a unit test.

To lint, run `ruff check praxic tests examples`.

Backwards compatibility is not required. Prefer the best current design, and do
not add shims for old behavior. Keep examples synthetic, and do not check in
studies, credentials or private inputs.
