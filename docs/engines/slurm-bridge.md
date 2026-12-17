# One Slurm batch job per ready command

The [bridge](../../praxic_evidence/engines/slurm_bridge.py) is a fixture-only
adapter for [redun](redun.md), the [original Poisson runner](poisson.md) and
the serial local control. The manager decides when each node is ready.
The bridge submits its exact argument vector once and waits for Slurm before
returning. Redun still uses local threads. Poisson uses a small custom
callback through its serial executor interface. Neither manager gains a
built-in Slurm scheduler.

## Run the dispatcher diamond

Use the [private Slurm 25.11.4 installation](slurm.md) and the existing
manager environments. From the Praxic checkout, run these as an ordinary
user. Each invocation gets its own loopback network, controller and worker.

```bash
base="$HOME/.cache/praxic/fieldtrial"
export PRAXIC_SLURM_ROOT="$base/slurm/root-25.11.4"
export PRAXIC_REDUN_PYTHON="$base/redun/venv/bin/python"
export PRAXIC_POISSON_PYTHON="$base/poisson/reference/python"
export POISSON_BLAKE3_LIB="$HOME/praxic-lab/poisson/build/libpoisson_blake3.so"
export PYTHONPATH="$PWD"
mkdir -p "$base/slurm-bridge"
work=$(mktemp -d "$base/slurm-bridge/run.XXXXXXXX")
fixture="$PWD/examples/engines/slurm/local.py"
demo="$PWD/examples/engines/slurm/bridge.py"

taskset -c 0 python3 -B "$fixture" --session "$work/redun" -- \
  /usr/bin/python3 -B "$demo" redun --python "$PRAXIC_REDUN_PYTHON"
taskset -c 0 python3 -B "$fixture" --session "$work/poisson" -- \
  /usr/bin/env PRAXIC_POISSON_PYTHON="$PRAXIC_POISSON_PYTHON" \
  POISSON_BLAKE3_LIB="$POISSON_BLAKE3_LIB" /usr/bin/python3 -B "$demo" \
  poisson --python "$base/poisson/venv/bin/python"
taskset -c 0 python3 -B "$fixture" --session "$work/local" -- \
  /usr/bin/python3 -B "$demo" local

TMPDIR="$work" taskset -c 0 python3 -B -m unittest discover -s tests \
  -p test_engine_slurm_bridge.py -v
```

The [example](../../examples/engines/slurm/bridge.py) runs a four-stage
diamond twice. Both runs produce 42 and check all four edges. The second
gets four new batch jobs and four Praxic cache hits. Redun disables its
task cache and Poisson forces refresh. To exercise failure, use a fresh
output directory and append `--fail` to the demo command. The source exits
17, the dispatcher process fails with exit 1 and no descendants start.

## Use another trusted plan

Inside `local.py --session`, pass
`env={"PRAXIC_SLURM_BRIDGE": "loopback-v1"}` to `Submission.run` along with
the manager interpreter and any manager-specific settings. For a CLI
manager, put `/usr/bin/env PRAXIC_SLURM_BRIDGE=loopback-v1` immediately
before its absolute interpreter **inside** the session. Use `--writable`
before the output directory for each additional private scratch directory.
The launcher clears outside environment settings except `PYTHONPATH`.

The plan has no submission switch. Without opt-in the adapters run locally.
An invalid opt-in, a nested batch allocation or a missing loopback fixture
fails before submission. Only the fixture's absolute Slurm clients are used.
The cluster admits one CPU and disables requeue. A fresh task directory
guards against resubmission. If a submission outcome is uncertain, inspect
the session logs. Closing the session destroys the controller and all jobs.

## Evidence and limits

Each successful `engine.json` includes `slurm_bridge` and a `slurm` record
under each node. The same record is a redun `praxic_slurm` job tag or a
Poisson stage's `execution.environment.slurm_bridge`. The original manager
IDs, edges and cache evidence remain available. The local control keeps
its elapsed time. The Poisson wall time includes queueing and waiting.
No solver performance inference follows from these timings.

Under `engine/slurm/<node>/`, keep `submission.json`, `worker.json`,
`scontrol.json` and both job streams. The bridge checks the job ID and
unique name, Slurm unique ID, zero restarts, completion, exit and signal,
single-CPU allocation, affinity and command digest. The batch process
checks the compact JSON argv SHA-256, records its placement and replaces
itself with the command via `execv`. The command here is the dispatcher
worker. Praxic separately records the scientific process and its outputs.
On a hit its original producer can differ from this worker.

For a raw recheck call `slurm_bridge.validate(plan, native, folder=engine_dir)`.
Pass `allocations={name: row["allocation"] for name, row in report["nodes"].items()}`
to compare current observations. Omit `folder` for portable checks using
the saved plan and native report alone. `slurm_bridge.sources(native)` lists
the additional relative paths to hash. These checks require no live
scheduler, manager packages or access to the original worker executable.
