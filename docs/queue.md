# Run several local experiments

For a desktop walkthrough, see [Queue controls in Studio](queue-studio.md).
Use [QueueDraft](queue-authoring.md) to create and confirm plans from Python.
To coordinate several foreground queues on one machine, see
[Share resources between local queues](queue-resources.md).

Use a queue to share a Linux machine between [declarative workflows](workflows.md)
and Python experiments. Each script should call `raise SystemExit(experiment_main(experiment))` under a
`__main__` guard. The usual Praxic engine still schedules stages inside each run.

From the repository root, with Praxic installed and Linux `taskset` on PATH, try

```sh
praxic queue plan examples/queue-workflows.json --json
praxic queue run examples/queue-workflows.json --out results/first
praxic queue status results/first --json
```

The example runs a synthetic signal workflow, then a Python quadrature experiment.
Planning validates the workflow graph and hashes files without importing or
executing job code. Only run trusted plans, modules and scripts.

The foreground runner uses Linux `taskset` and the current Python interpreter.
It runs scripts directly and workflows via `python -m praxic workflow run PATH`.
Both receive `--cores N --out DIR --json` and inherit the caller's working
directory and cache settings. Nothing runs automatically. Every invocation of
`queue run` requires a new output directory.

## Version 1 plans

```json
{
  "version": 1,
  "limits": {"cores": 4, "memory_mb": 2048, "gpu_ids": ["0", "1"]},
  "jobs": [
    {"id": "prepare", "workflow": "modules/workflow.json", "priority": 2,
     "cores": 2, "memory_mb": 1024},
    {"id": "fit", "script": "fit.py", "inputs": ["data/train.csv"], "depends_on": ["prepare"],
     "cores": 2, "memory_mb": 1024, "gpus": 1, "timeout_s": 600, "retries": 1,
     "retry_backoff_s": 10}
  ]
}
```

Each job needs a unique `id` and exactly one of the following targets.

* `workflow` names a JSON file or a directory containing `workflow.json`.
  Declare input files in the workflow itself, relative to its directory.
* `script` names a `.py` file. Its optional `inputs` list names existing files
  to track for resume. The script still opens those files itself. The queue
  passes no additional arguments and does not change stage cache keys.

Job targets and script input paths are relative to the queue plan.

IDs use letters, digits, underscores, hyphens and non-leading dots.
Dependencies are job IDs. They control order only. The queue checks all IDs,
cycles and resource requests before creating the output directory.

The scheduler considers ready jobs by descending integer priority (default 0),
breaking ties in plan order. If a job cannot fit, a smaller one can start.
Jobs reserve one core, zero MiB and zero GPUs by default. Supply integer
requests for all resources you want counted. Shared `limits` are optional.
Size each job for its concurrent stages. Module resource declarations do
not automatically increase the queue reservation.

* CPUs come from the current affinity mask, capped by `SLURM_CPUS_PER_TASK`
  when set. Each concurrent job gets a disjoint mask.
* Memory uses the engine's cgroup or system memory limit and Slurm memory
  settings when available. Specify a budget if detection is unavailable.
  `memory_mb` is a reservation in MiB. It neither measures usage nor enforces
  a hard limit. Leave room for other processes.
* GPUs follow the engine's visibility order (`CUDA_VISIBLE_DEVICES`, Slurm
  step or job IDs, then Slurm's device count). Explicit IDs must fit that
  allocation. Outside a scheduler with no visibility setting, list the local
  IDs explicitly. The queue does not probe hardware. Concurrent jobs receive
  distinct IDs in `CUDA_VISIBLE_DEVICES`. CPU-only jobs receive an empty list.

## Control a running queue

Keep the foreground runner open. From another terminal, pass its output
directory to a control command. The directory can have a different mount
path on another machine. Use a trusted shared filesystem that supports
cross-host `flock` locks, coherent reads and atomic rename. Leave the hidden
control and lock files in place. Only the runner manages processes on its
own machine. Controllers never signal PIDs from a snapshot.

```sh
praxic queue pause results/first --json
praxic queue status results/first --json
praxic queue continue results/first --json
praxic queue cancel results/first --json
```

* `pause` holds new attempts, including retries. Running jobs can finish,
  and their timeouts still apply. The runner stays alive with pending work
  even if all active jobs finish. If no work remains, the queue closes.
* `continue` allows admissions again. For concurrent pause and continue
  requests the last accepted action wins.
* `cancel` is final. The runner marks pending jobs `cancelled`, stops active
  attempts without retrying and preserves earlier successes. The queue
  passes through `cancelling` during cleanup and finishes `cancelled`.
  Use `--resume-from` to start another run after cancellation.

A successful command exits 0 and acknowledges the request immediately.
For example, `{"action":"pause","accepted":true,"state":"running"}` reports
the last observed state. Check `queue status` for the resulting `paused`,
`running` or `cancelled` state. Repeating an action is safe while the queue
is open. Missing, inactive and closed queues reject requests, as do pause
and continue after cancellation. With `--json`, these errors return
`{"error":"..."}` and exit 2.

## Failures and recovery

Jobs must exit zero. Workflows require a complete saved report. Scripts
that write a Praxic saved run must also produce a complete report. Scripts
without a Praxic report still use the exit code alone. A partial run, for
example from a configured branch limit, fails the job and cannot release
dependents or be reused on resume. A positive `timeout_s` applies per attempt
and defaults to unlimited. On timeout or cancellation the runner sends
SIGTERM to the attempt's process group and allows up to one second before
forcing termination. Ctrl+C or SIGTERM also triggers cleanup. Each attempt
uses a Linux child subreaper and requires `/proc/thread-self/children`.
When the job exits, the supervisor kills and reaps leftover descendants,
including parallel stages in separate sessions. Finish any background work
before returning from a script.

`retries` counts extra attempts (default zero). `retry_backoff_s` is a fixed,
finite, nonnegative delay in seconds before each retry (default zero).
The job stays pending without reserving resources. During the delay,
`retry_at` gives the approximate earliest start as Unix time in seconds.
The delay runs on a monotonic clock and continues during a pause.

After final failure, dependent jobs become blocked and independent work
continues. The run command exits 0 on success, 1 for failure or cancellation and 2 for
usage or input errors.

Inspect `status.json` during or after execution. Each atomic snapshot includes
job states, reasons, assignments and timestamped events. Each attempt keeps
`stdout.log`, `stderr.log` and its saved `run/` under `jobs/ID/ATTEMPT/`.

Once the previous scheduler has stopped, resume into another new directory.

```sh
praxic queue run examples/queue-workflows.json --resume-from results/first --out results/second
```

Resume requires the same plan, effective Praxic settings and tracked files.
The queue hashes file contents with SHA-256, including each script and its
declared inputs, each workflow JSON, all external workflow inputs and each
referenced module's manifest, entry point and declared code files. Changing
one tracked file invalidates resume for the entire plan. The runner rechecks
job files and settings before each launch and after a zero exit.

A workflow child also checks the confirmed settings and [impact
snapshot](impact.md) before execution. Its saved run includes
`workflow-snapshot.json` alongside the report. Compare it with the current
workflow later to see which calculations a change could affect. A missing,
damaged or mismatched snapshot prevents reuse. Workflow jobs from older
queues without this evidence run once again when resumed.

Successful jobs retain their original output paths when their output directory
exists, their report digest still matches and all prerequisites can be reused.
Keep those directories intact. Other jobs start fresh with their full retry
allowance. The queue does not verify each bundled artifact.

These checks do not lock files. Keep them stable throughout the run. Changes
between checks can go unnoticed. Undeclared imports or data, installed packages,
the interpreter and environment outside Praxic settings are also outside the
fingerprint. Start without `--resume-from` if these could affect results.

## Python

```python
from praxic.queue import plan_queue, run_queue, queue_status

limits = dict(cores=2, memory_mb=512, gpu_ids=[])
preview = plan_queue("examples/queue-workflows.json", **limits)
result = run_queue("examples/queue-workflows.json", "results/python", **limits)
snapshot = queue_status("results/python")
```

All three return JSON-compatible dictionaries. The optional machine limits
further restrict detected and plan resources. `run_queue` also accepts
`resume_from=` with a previous output directory.

From a separate process, use the same actions and acknowledgement as the CLI.

```python
from praxic.queue import request_queue_control

ack = request_queue_control("results/python", "pause")
```

Handle `ValueError` for a rejected request and `OSError` for filesystem
errors such as a missing run directory.
