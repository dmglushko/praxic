# Local Nextflow adapter

The adapter turns a trusted version 1 command plan into a DSL2 workflow. Each
node gets its own process. Each dependency supplies a value channel that emits
once on success. Nextflow's local executor schedules ready tasks, allowing at
most `jobs` at a time. This limit counts commands, so set any worker thread
limits separately. Workers read inputs and save results using absolute paths.

## Install once

Use Linux, Python 3.11+, Bash 4.4+ with `mapfile -d`, and a
[compatible Java runtime](https://docs.seqera.io/nextflow/install) on `PATH`.
Tested with Python 3.14.4, Bash 5.3 and OpenJDK 25.0.5.1. Install the
[Nextflow 26.10.8 standalone distribution](https://github.com/nextflow-io/nextflow/releases/tag/v26.10.8)
beside the virtual environment's Python. No Python packages are needed.

```bash
set -eu
venv="$HOME/.cache/praxic/fieldtrial/nextflow/venv"
python3 -m venv --without-pip "$venv"
curl -fL https://github.com/nextflow-io/nextflow/releases/download/v26.10.8/nextflow-26.10.8-dist \
    -o "$venv/bin/nextflow"
sha=12c725c78cc4b2c30a7b9c8694af18f0bb3bb969cc54d4cf5c24b7130bc4462c
printf '%s  %s\n' "$sha" "$venv/bin/nextflow" | sha256sum --check
chmod u+x "$venv/bin/nextflow"
```

## Run offline

From the Praxic checkout, use an existing, dedicated, fresh `run_dir` for each
submission. The JSON array may list children before their parents.

```bash
venv="$HOME/.cache/praxic/fieldtrial/nextflow/venv"
trial=$(mktemp -d)
mkdir "$trial/run"
cat > "$trial/plan.json" <<EOF
{"version":1,"run_dir":"$trial/run","jobs":2,"nodes":[
  {"id":"finish","deps":["start"],"argv":["/usr/bin/printf","done"]},
  {"id":"start","deps":[],"argv":["/usr/bin/true"]}
]}
EOF
PYTHONPATH="$PWD" "$venv/bin/python" -B -m praxic_evidence.engines.nextflow "$trial/plan.json"
cat "$trial/run/engine.json"
PRAXIC_TEST_NEXTFLOW=1 "$venv/bin/python" -B -m unittest discover -s tests -p test_engine_nextflow.py
```

The adapter sets `NXF_OFFLINE=true`, disables default plugins, ignores inherited
`NXF_*` overrides and loads only its generated configuration. The JVM uses a
384 MiB heap limit and two visible processors. The local executor's queue and
thread pool are sized separately for the plan. Workers inherit ordinary
environment variables. Their argument vectors travel in private, temporary
NUL-delimited files and Bash executes the resulting arrays literally. This
doesn't sandbox workers or restrict their network access.

## Inspect a run

On success, `engine.json` records the Nextflow version, session ID, run name and
one [trace row](https://docs.seqera.io/nextflow/reference/config/trace) per node.
Values are strings. Durations use milliseconds, peak RSS uses bytes, and `-`
indicates an unavailable metric. Use the relative `workdir` to find
`.command.out`, `.command.err` and `.exitcode`. The original `trace.tsv` may
show a temporary path alias for directories containing shell metacharacters.
Keep the run directory private because logs can contain worker output.
On failure the adapter exits nonzero and leaves Nextflow's logs and any partial
trace for diagnosis. Failed nodes have no retries and cannot release dependents.

The worker alone decides scientific reuse. Nextflow sees the wrapper and
dependency tokens, so its task hash cannot identify all scientific inputs.
Nextflow keeps session metadata under `.nextflow/` even though the adapter disables
process caching and never requests [native resume](https://docs.seqera.io/nextflow/cache-and-resume).
In a separate one-task check with caching enabled, `-resume` reported `CACHED`
with the original timing and the worker ran only once. Even a fresh Nextflow
task measures the entire worker, which may itself reuse a result. Use the
worker record for solver timings. Each submission also starts a JVM, so small
graphs can spend most of their wall time in the manager.

Native Nextflow supports [cluster and cloud executors](https://docs.seqera.io/nextflow/executor).
This adapter assumes one host with local paths, private argument files and an
installed worker. Remote execution would require staging those dependencies.
