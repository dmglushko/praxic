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

## Local execution (default)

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

This mode uses one host and a static graph. Native profiles and
between-workflow caching are outside the adapter. In a separate local
`--cache` probe, a rule invoking `solver.py` by path reused 64 after an imported
helper changed to return 32. Declaring both files as inputs produced 32.
Changing synthetic CPU and BLAS labels triggered new runs when those labels
were declared as rule parameters. These labels simulated configuration
changes on the same host.

## Submit each rule to the offline Slurm fixture

Use the [private Slurm 25.11.4 installation](slurm.md) and a separate Python
environment with the [official Slurm executor](https://snakemake.github.io/snakemake-plugin-catalog/plugins/executor/slurm.html).
The following commands run from the checkout. The example uses CPU 3.

```bash
trial="$HOME/.cache/praxic/fieldtrial"
export PRAXIC_SLURM_ROOT="$trial/slurm/root-25.11.4"
work="$trial/snakemake-slurm"
mkdir -p "$work/tmp"
export TMPDIR="$work/tmp" PIP_CACHE_DIR="$work/pip-cache"
python3 -m venv "$work/venv"
py="$work/venv/bin/python"
"$py" -m pip install snakemake==9.27.2 snakemake-executor-plugin-slurm==2.8.0 \
  snakemake-executor-plugin-slurm-jobstep==0.6.2
"$py" -m pip check
out=$(mktemp -d "$work/diamond.XXXXXXXX")
fixture="$PWD/examples/engines/slurm"
PYTHONPATH="$PWD" taskset -c 3 python3 -B "$fixture/local.py" --session "$out/success" -- \
  /usr/bin/python3 -B "$fixture/snakemake_diamond.py" "$py"
PRAXIC_SNAKEMAKE_SLURM_PYTHON="$py" taskset -c 3 python3 -B -m unittest discover \
  -s tests -p test_engine_snakemake_slurm.py -v
```

The [example](../../examples/engines/slurm/snakemake_diamond.py) computes
$2 \times 7 + (7 + 1) = 22$ twice. Expect four distinct Slurm jobs per run,
zero scientific cache hits on the first run and four on the second. To test
failure, repeat the fixture command with a new directory such as
`"$out/failure"` and append `--fail`. The right branch exits 23. The adapter
fails, preserves the job logs and skips the join.

For your own dispatcher call, pass the absolute interpreter as `python` and
`env={"PRAXIC_SNAKEMAKE_SLURM": "fixture"}` to `submission.run` inside
`local.py --session`. For an existing trusted plan, use the same setting
**inside** the session. The fixture clears the host environment on entry.
Set `plan` to the absolute plan path and `project` to your private writable
project directory. Repeat `--writable` for any other output directories the
workers need. Keep paths outside the fixture's private `/tmp` and avoid
Slurm log substitutions such as `%j` in directory names.

```bash
PYTHONPATH="$PWD" taskset -c 3 python3 -B "$fixture/local.py" --session \
  --writable "$project" "$out/session" -- /usr/bin/env PRAXIC_SNAKEMAKE_SLURM=fixture \
  "$py" -B -m praxic_evidence.engines.snakemake "$plan"
```

Plans contain no executor switch. Omitting the setting selects local execution,
even inside the fixture. The adapter refuses delegation outside the isolated
loopback session. Snakemake admits up to `jobs` batch submissions and waits
for parents to complete before submitting a child. Each job requests one CPU,
1,024 MB and ten minutes on the `local` partition. The fixture runs one
job at a time and disables cgroup enforcement. Only the empty `all` target
stays on the coordinator.
Each rule runs through `sbatch` and `srun`, reads the shared plan, verifies
its command hash and launches the original argv without shell expansion.
Retries, requeue and Snakemake output caching stay off.

The fixture has no accounting database. The plugin can print an account
lookup warning from `sacct` and continue. It polls `squeue`. Before shutdown,
the adapter saves this attempt's `scontrol --json show jobs` records in
`engine/slurm.json`, including failures. On success it checks those jobs
against the coordinator log, `jobids.json` and each rule's receipt.
`engine.json` keeps the coordinator's `jobid` and adds `nodes.<id>.slurm`
with the actual job ID, step ID, SLUID, host, CPU affinity, terminal state,
exit code and controller times. The nested one-rule Snakemake process has
its own `inner_jobid`, normally zero. On a cache hit, the Slurm ID identifies
the current reuse check. Praxic retains the original scientific execution
and its worker as the producer. Per-job logs stay under
`.snakemake/slurm_logs/`. This tests native delegation on a shared filesystem
with a disposable controller. It does not test multi-host placement or
production accounting.
