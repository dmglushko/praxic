# Nextflow adapter

The adapter turns a trusted version 1 command plan into a DSL2 workflow. Each
node gets its own process. Each dependency supplies a value channel that emits
once on success. By default Nextflow schedules ready tasks locally, allowing
at most `jobs` at a time. This limit counts commands, so set any worker thread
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

## Run locally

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

## Run one Slurm job per process

The [loopback fixture](slurm.md) can host Nextflow's native Slurm executor.
Run the manager as a client of `local.py --session`. Nextflow submits each
ready process via `sbatch` and releases its output channel on success. A join
waits for all its inputs. Nextflow owns these edges, so Slurm sees individual
ready jobs without `--dependency`. The plan's `jobs` limits the Nextflow
queue. The fixture allocates one CPU, so two ready branches can queue together
and still run one at a time.

Use the prepared Slurm 25.11.4 extraction, `awk` and the standalone distribution
above. From the checkout, run the [dispatcher example](../../examples/engines/slurm/nextflow.py)
in a private directory. These commands use CPU 2.

```bash
set -eu
cache="$HOME/.cache/praxic/fieldtrial"
export PRAXIC_SLURM_ROOT="$cache/slurm/root-25.11.4"
scratch="$cache/nextflow-slurm"
mkdir -p "$scratch"
if [ ! -e "$scratch/venv" ]; then
    python3 -m venv --without-pip "$scratch/venv"
    cp "$cache/nextflow/venv/bin/nextflow" "$scratch/venv/bin/"
fi
py="$scratch/venv/bin/python"
trial=$(mktemp -d "$scratch/run.XXXXXXXX")
fixture="$PWD/examples/engines/slurm/local.py"
demo="$PWD/examples/engines/slurm/nextflow.py"
PYTHONPATH="$PWD" taskset -c 2 python3 -B "$fixture" --session "$trial/success" -- \
    "$py" -B "$demo"
PRAXIC_TEST_NEXTFLOW_SLURM=1 TMPDIR="$trial" taskset -c 2 "$py" -B -m unittest \
    discover -s tests -p test_engine_nextflow_slurm.py -v
```

The example runs a four-node diamond twice. Expect 42 and four checked
edges both times. The second graph gets four new job IDs, while Praxic
reuses all four original results. To see a failed branch, repeat the
fixture invocation with a new output directory and append `--fail` after
`"$demo"`. Expect a nonzero exit, a failed `px_right`, and no `px_join` job.
Depending on submission order, `px_left` may finish first or be cancelled.

For an existing dispatcher submission, use this call **inside the session**.
Pass the absolute path to the Python interpreter beside Nextflow as `py`.

```python
report = submission.run(python=py, env={"PRAXIC_NEXTFLOW_SLURM": "fixture"})
```

The launcher clears inherited settings, so set the opt-in on this call or
with `/usr/bin/env PRAXIC_NEXTFLOW_SLURM=fixture` after the launcher's `--`.
Neither a saved plan nor the presence of Slurm clients selects the executor.
The adapter checks the loopback namespace, fixture configuration and version
before enabling the `praxicFixture` profile. The saved profile also requires
the fixture's `SLURM_CONF` and the adapter's temporary argument directory
to select Slurm. Use a fresh, empty run directory.

The session output and explicit `--writable` mounts are the persistent write
locations. Keep the installation, source and shared inputs outside `/tmp`
and `/run`, which are private to the session.

In `engine.json`, use `nodes[ID].native_id` to look up `slurm.jobs[native_id]`.
`task_id` belongs to the Nextflow session and can repeat across runs.
Keep the Slurm unique ID (`sluid`) as a new controller can reuse job numbers.
`queue` names the Slurm partition, which the fixture calls `local`.
The adapter saves selected `scontrol --json show jobs` fields in `slurm.json`
before the controller exits. On the tested release, `submit_line` is
`sbatch .command.run` and `dependency` is empty. The adapter checks each
allocation against the process name, work directory, exit status and the batch
shell's `.praxic-slurm` record of job ID, cluster, node, partition and CPU
affinity. A failed workflow retains the snapshot and partial trace without
a successful `engine.json`. Check the dispatcher's worker observations and
original execution to distinguish current placement from a reused producer.

This mode assumes one trusted user, one host and shared paths. It has no
remote-site configuration, accounting database or restart recovery.
The controller must still have every job when Nextflow exits. The fixture
retains completed jobs for at least one hour during a live session.
