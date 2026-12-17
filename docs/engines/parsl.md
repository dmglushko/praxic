# Parsl

Run trusted version 1 command graphs on one Linux host. From the Praxic checkout,
create the optional environment once (tested with Python 3.14.4).

```sh
parsl_home="$HOME/.cache/praxic/fieldtrial/parsl"
python3 -m venv "$parsl_home/venv"
PIP_CACHE_DIR="$parsl_home/pip-cache" "$parsl_home/venv/bin/python" -m pip install parsl==2026.12.14
```

Give each submission a fresh absolute `run_dir` for engine files. The plan may
list nodes in any order. For example, run a small graph and the integration tests
from the same shell.

```sh
work=$(mktemp -d)
mkdir "$work/engine"
cat > "$work/plan.json" <<EOF
{"version":1,"jobs":2,"run_dir":"$work/engine","nodes":[
  {"id":"finish","argv":["/usr/bin/true"],"deps":["start"]},
  {"id":"start","argv":["/usr/bin/echo","hello world"],"deps":[]}
]}
EOF
PYTHONPATH="$PWD" "$parsl_home/venv/bin/python" -B -m praxic_evidence.engines.parsl "$work/plan.json"
PRAXIC_PARSL_PYTHON="$parsl_home/venv/bin/python" \
  python3 -B -m unittest discover -s tests -p test_engine_parsl.py
```

Parsl's dataflow kernel submits one Python app per node. Direct parent
`AppFuture` arguments express the edges. Its local thread pool runs at most
`jobs` worker commands at once. Each worker runs in a separate process with
the original argument vector, inherited environment and standard streams.
Use absolute paths. The limit covers worker commands, so set any solver
thread limits separately.

On success, `engine.json` maps node names to native task IDs and states.
Use its run ID and relative `log` path to inspect dependency edges and launches.
A failed worker or launch makes the CLI exit nonzero without a success receipt.
Parsl marks descendants `dep_fail` and allows independent branches to finish.
Its numbered run directory retains the log on failure.

This adapter disables Parsl memoization, retries and usage tracking. Only the
worker decides scientific reuse. In a separate Parsl 2026.12.14 test with
`cache=True`, reading a file by the same string path after an edit returned
the old value (`memo_done`). Adding its content digest as an argument caused
a new execution. Parsl also supports other executors and checkpointing.
This local setup assumes shared paths and provides no remote staging or
restart service.

## Allocate a Parsl worker through the loopback Slurm fixture

Use the [private Slurm 25.11.4 fixture](slurm.md) and the Parsl environment above.
The dispatcher and Parsl coordinator stay outside the batch job. Parsl's
`SlurmProvider` submits one block to the `local` partition. Its
`HighThroughputExecutor` (HTEX) runs one worker in that allocation for all
ready tasks, with native futures for the graph edges. This tests delegation
on shared paths with one CPU and a ten-minute block limit.

From the checkout, choose an allowed CPU (6 here). The [diamond example](../../examples/engines/slurm/parsl_diamond.py)
sends two submissions to the same disposable controller. Both should produce
35, with different job IDs, four Parsl launches each and zero then four
scientific cache hits.

```bash
trial="$HOME/.cache/praxic/fieldtrial"
export PRAXIC_PARSL_PYTHON="$trial/parsl/venv/bin/python"
export PRAXIC_SLURM_ROOT="$trial/slurm/root-25.11.4"
mkdir -p "$trial/parsl-slurm"
work=$(mktemp -d "$trial/parsl-slurm/run.XXXXXXXX")
fixture="$PWD/examples/engines/slurm/local.py"
demo="$PWD/examples/engines/slurm/parsl_diamond.py"
PYTHONPATH="$PWD" taskset -c 6 python3 -B "$fixture" --session "$work/session" -- \
  /usr/bin/python3 -B "$demo" "$PRAXIC_PARSL_PYTHON"
TMPDIR="$work" taskset -c 6 python3 -B -m unittest discover -s tests -p 'test_engine_parsl*.py' -v
```

For another graph, run the dispatcher inside `local.py --session`, prepare
with `engine="parsl", jobs=1`, and opt in **at launch**. Pass the absolute
Parsl interpreter into the session as an argument. The fixture clears the
outer shell environment except for `PYTHONPATH` and sets its own paths.
Use `--writable` for any private project directory outside the session output.

```python
report = submission.run(python=parsl_python, env={"PRAXIC_PARSL_SLURM": "fixture"})
```

For an existing driver that inherits its environment, put
`/usr/bin/env PRAXIC_PARSL_SLURM=fixture` between the fixture's `--` and
the driver command. That opts in every Parsl CLI launch in that driver.

The plan contains no scheduler switch. Without this setting the CLI uses
local threads, even inside the fixture. The Python `run(plan)` API stays
local. The adapter rejects other values, nested jobs, host clients and
non-fixture environments before constructing the provider. There is no
site submission mode.

The attempt's `engine/engine.json` records the Slurm job ID and unique ID,
Parsl block, per-node dataflow and HTEX task IDs, worker pool, rank, host and
affinity. Check `engine/slurm.json` for the controller response and the
numbered run directory for `parsl.log`, `htex/block-0/*/worker_0.log` and
the provider's batch script and streams under `submit_scripts/`. The worker
logs a digest of each command before executing it. The receipt checks use
Parsl 2026.12.14's log format and layout. Keep raw attempts private.

Parsl releases the worker block with `scancel` after draining the futures.
The fixture reports **CANCELLED** with signal 15 for this release, including
after successful graphs. Task success comes from `exec_done` and the checked
worker results. To exercise failure, use a fresh session output and append
`--fail` to the demo command. The left branch exits 17, the right finishes,
and the join becomes `dep_fail`. The client exits nonzero and leaves the
controller record and logs without a success receipt.
