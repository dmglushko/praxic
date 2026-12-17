# Run a plan with Snakemake

From a trusted Praxic checkout on Linux, create a dedicated environment once.
The field trial used Python 3.14.4 and Snakemake 9.27.2. Building dependencies
from source can require a C compiler and Python development headers.

```sh
venv="$HOME/.cache/praxic/fieldtrial/snakemake/venv"
python3 -m venv "$venv"
"$venv/bin/python" -m pip install 'snakemake==9.27.2'
"$venv/bin/python" -m pip check
```

Give each submission a fresh, existing, dedicated `run_dir`. Use the
[version 1 plan format](../../praxic_evidence/engines/__init__.py) with absolute
executable paths. Run the adapter or its optional integration tests from the
repository root.

```sh
PYTHONPATH="$PWD" "$venv/bin/python" -B -m praxic_evidence.engines.snakemake /absolute/path/to/plan.json
PRAXIC_SNAKEMAKE_PYTHON="$venv/bin/python" python3 -B -m unittest discover -s tests -p test_engine_snakemake.py
```

## What runs

The generated `Snakefile` contains one `praxic_<id>` rule per node and a
default `all` rule targeting the leaves. Each rule consumes its parents'
receipts. Snakemake's local greedy scheduler admits up to `jobs` one-core
rules. Its executor uses threads to launch separate worker processes with
the original environment and argument vectors. Commands stay in memory and
never pass through a shell. The limit applies to concurrent commands. Workers
control their own CPU use and placement.

The adapter forces every rule, enables no output cache and sets retries to
zero. The worker decides scientific reuse. A failed worker produces no receipt,
blocks its descendants and causes a nonzero adapter exit. Other running
branches may finish. Keep the plan and all worker output private.

## Check a submission

On success, `run_dir/engine.json` maps each node to its native rule, job ID,
relative receipt path and SHA-256 of the receipt bytes. Compare these with
`sha256sum` and the native job records named in the manifest's `logs` list.
All listed paths are relative to `run_dir`. The native files in
`.snakemake/metadata/` record the rule inputs and their checksums.

Each `receipts/<id>.json` records the successful exit status, native identifiers,
parent receipt hashes and `argv_sha256`. Recompute the latter in Python with
`hashlib.sha256(json.dumps(argv, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()`.
The adapter checks these links against the plan before publishing the manifest.
This checks internal consistency. It cannot authenticate a rewritten directory
or establish that a worker's scientific assumptions hold.

This mode uses one host and a static graph. Native profiles, remote executors
and between-workflow caching are outside the adapter. In a separate local
`--cache` probe, a rule invoking `solver.py` by path reused 64 after an imported
helper changed to return 32. Declaring both files as inputs produced 32.
Changing synthetic CPU and BLAS labels triggered new runs when those labels
were declared as rule parameters. These labels simulated configuration
changes on the same host.
