# Brokerless AiiDA adapter

Run a trusted plan on Linux with a fresh AiiDA profile per submission. This
adapter uses one command slot for any positive `jobs` limit. By default it
executes locally. It needs no AiiDA broker, daemon, database server or
preconfigured profile.

## Try it locally

From the Praxic checkout, use a dedicated environment. The trial used Python
3.11.18 and `aiida-core` 2.9.4. Skip the first two Python commands if the
environment already exists with that version installed.

```bash
venv="$HOME/.cache/praxic/fieldtrial/aiida/venv"
python3.11 -m venv "$venv"
"$venv/bin/python" -m pip install aiida-core==2.9.4

run=$(mktemp -d)
cat > "$run/plan.json" <<EOF
{"version":1,"jobs":4,"run_dir":"$run","nodes":[
  {"id":"join","argv":["/usr/bin/true"],"deps":["right","left"]},
  {"id":"left","argv":["/usr/bin/true"],"deps":["seed"]},
  {"id":"right","argv":["/usr/bin/true"],"deps":["seed"]},
  {"id":"seed","argv":["/usr/bin/true"],"deps":[]}
]}
EOF
PYTHONPATH="$PWD" "$venv/bin/python" -B -m praxic_evidence.engines.aiida "$run/plan.json"
```

Create a fresh absolute `run_dir` before each submission. The adapter passes the
exact argument list and inherited environment to each worker. Keep secrets
out of arguments. The profile and archive contain the arguments and adapter
source. The adapter leaves standard output and error attached to the caller.

## Inspect the evidence

On success, `engine.json` maps each plan ID to its calculation UUID and local
primary key, command UUID and receipt UUID. Use UUIDs across exports.
Inspect the workflow call tree and the two parent receipts consumed by the
join in a subshell so the profile selection stays local.

```bash
(
  cd "$run" || exit 1
  export AIIDA_PATH=.
  root=$("$venv/bin/python" -c 'import json; print(json.load(open("engine.json"))["workflow"]["uuid"])')
  join=$("$venv/bin/python" -c 'import json; print(json.load(open("engine.json"))["nodes"]["join"]["uuid"])')
  "$venv/bin/verdi" process status --call-link-label "$root"
  "$venv/bin/verdi" process show "$join"
  "$venv/bin/verdi" archive info provenance.aiida
)
```

The [AiiDA workflow](https://aiida.readthedocs.io/projects/aiida-core/en/stable/topics/processes/functions.html)
takes one `Dict` per command and calls one calculation function per step.
Each function consumes its command and its parents' successful receipts.
It creates a receipt with the plan node ID and return code. The workflow returns
all receipts. The diamond therefore has 13 nodes and 24 links, including
four `CALL_CALC` links and four receipt-to-child `INPUT_CALC` links.
The worker owns scientific files, recording and reuse decisions. A successful
receipt alone cannot establish that the solver ran fresh or justify a claim.

A failed launch or nonzero worker exit fails the calculation and workflow,
stops further calls and returns a nonzero adapter status. Inspect the failed
processes with `AIIDA_PATH=. "$venv/bin/verdi" process list --all` from the run directory.
Normal worker failures also produce `provenance.aiida`. This [portable archive](https://aiida.readthedocs.io/projects/aiida-core/en/stable/howto/archive_profile.html)
can be opened independently of the original profile. The live `.aiida` profile
uses absolute paths and `core.sqlite_dos`. When SQLite URL parsing would change
the path (e.g. `?`), execution uses `core.sqlite_temp` and the saved profile opens
the archive read-only. In that case an interruption before export loses the
graph. The manifest reports the backend used during execution.

## One Slurm allocation per calculation

Prepare the [isolated Slurm 25.11.4 fixture](slurm.md) and the AiiDA environment
above. Run this from the checkout on a host with CPU 1 available. The fixture
uses the lowest CPU in the launcher's affinity mask.

```bash
cache="$HOME/.cache/praxic/fieldtrial"
export PRAXIC_SLURM_ROOT="$cache/slurm/root-25.11.4"
venv="$cache/aiida/venv"
work=$(mktemp -d "$cache/aiida-session.XXXXXXXX")
PYTHONPATH="$PWD" taskset -c 1 /usr/bin/python3 -B examples/engines/slurm/local.py \
  --session "$work/run" -- /usr/bin/python3 -B \
  "$PWD/examples/engines/slurm/aiida_diamond.py" "$venv/bin/python"
```

The [example](../../examples/engines/slurm/aiida_diamond.py) uses the shared
dispatcher. It squares 3 on one branch, multiplies 3 by 11 on the other and
adds the results. Both runs print 42 and four checked edges. The second run
allocates four more jobs and reuses the four original scientific executions.
For a failure case use a fresh output directory and append `--fail`. The right
branch fails, AiiDA archives the failure, and the join never submits.

To run your own graph, launch the coordinator with `local.py --session` and
select the adapter at submission time inside the session.

```python
report = submission.run(python=aiida_python, env={"PRAXIC_AIIDA_SLURM": "fixture"})
```

Use an absolute interpreter path and `engine="aiida"` in `prepare`. The
opt-in lives outside the saved plan. A session alone keeps local execution.
The launcher clears inherited settings, so set the opt-in inside the
session with the Python argument above or `-- /usr/bin/env PRAXIC_AIIDA_SLURM=fixture ...`.
The adapter rejects other settings, host clients and nested batch jobs.
The coordinator and workers must share a filesystem. Use the fixture output
directory or pass `--writable` for each additional private project directory.

Each calculation calls AiiDA's `SlurmScheduler` over `LocalTransport` to
generate a one-CPU batch script, submit it once and poll the queue. AiiDA
enforces dependencies through parent receipts. The adapter checks the
matching terminal `scontrol --json` record because the fixture has no
accounting database and AiiDA's `DONE` state includes failures. Only
`COMPLETED` with zero exit code, no signal, no restart and a matching
worker observation releases the next calculation.

On success, `engine.json` includes `nodes.<id>.slurm`. This also lives in
each archived calculation's `slurm` extra, including on normal job failure.
Check the job ID, Slurm unique ID (`sluid`), batch host, partition, state,
exit code and signal. The nested `worker` records the job ID, name, hostname,
CPU affinity and command digest immediately before executing the worker.
This describes the current allocation even on a scientific cache hit.
The dispatcher separately records the producer of the reused artifacts.

The fixture keeps the batch script, command, `worker.json`, raw
`controller.json`, stdout and stderr under
`$work/run/slurm/aiida-<calculation-uuid>/`. The job inherits the fixture's
Slurm environment with `PATH=/usr/bin:/bin`, `LD_LIBRARY_PATH` unset and
the adapter opt-in removed. The dispatcher still starts the scientific
program with Praxic's fixed environment. The ten-minute limit applies to each job.
The dispatcher's `submission.run(timeout=...)` covers the entire graph and
defaults to 600 seconds. Allow enough time for all sequential allocations.
Ending the session tears down Slurm. There is no daemon-based recovery,
external cluster support or automatic retry.

```bash
PRAXIC_TEST_AIIDA=1 taskset -c 1 "$venv/bin/python" -B -m unittest discover \
  -s tests -p test_engine_aiida_slurm.py -v
```

## Local cost and scope

Three fresh launches per case on shared WSL storage under the Linux home
directory took a median 5.18 seconds for one `/usr/bin/true` command and 8.13
seconds for the diamond. These wall times include Python startup, profile
creation, execution and export. The diamond profile occupied about 228 KiB
of file contents and its archive about 12 KiB. Filesystem and competing load
matter for small jobs. These are local observations, separate from solver timings.

The adapter disables [AiiDA caching](https://aiida.readthedocs.io/projects/aiida-core/en/stable/topics/provenance/caching.html)
and never retries a worker. The integration tests demonstrate a native cache
hit with caching enabled, then verify the adapter executes the same command.
They also reopen the profile and archive and check native links after exit.
A deployment with checkpointed [WorkChains and scheduled CalcJobs](https://aiida.readthedocs.io/projects/aiida-core/en/stable/topics/provenance/implementation.html)
would require a different execution path. This trial measures synchronous
process functions on one host.

```bash
PRAXIC_TEST_AIIDA=1 "$venv/bin/python" -B -m unittest discover -s tests -p test_engine_aiida.py
```
