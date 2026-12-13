# Run several local experiments

Use a queue when independent Python experiments share a Linux machine. Each
script should call `raise SystemExit(experiment_main(experiment))` under a
`__main__` guard. The usual Praxic engine still schedules stages inside each run.

From the repository root, with Praxic installed and Linux `taskset` on PATH, try

```sh
praxic queue plan examples/queue.json --json
praxic queue run examples/queue.json --out results/first
praxic queue status results/first --json
```

Planning reads and hashes the scripts without importing or executing them.
Only run trusted plans and scripts. The foreground runner starts Python directly
through `taskset`, without a shell, and passes `--cores N --out DIR --json`.
Scripts inherit the caller's working directory and cache settings. There is no
daemon or cluster submission. Every run requires a new output directory.

## Version 1 plans

```json
{
  "version": 1,
  "limits": {"cores": 4, "memory_mb": 2048, "gpu_ids": ["0", "1"]},
  "jobs": [
    {"id": "prepare", "script": "prepare.py", "priority": 2, "cores": 2},
    {"id": "fit", "script": "fit.py", "depends_on": ["prepare"],
     "cores": 2, "memory_mb": 1024, "gpus": 1, "timeout_s": 600, "retries": 1}
  ]
}
```

Each job needs a unique `id` and a `.py` script relative to the plan file.
IDs use letters, digits, underscores, hyphens and non-leading dots.
Dependencies are job IDs. They control order only. The queue checks all IDs,
cycles and resource requests before creating the output directory.

The scheduler considers ready jobs by descending integer priority (default 0),
breaking ties in plan order. If a job cannot fit, a smaller one can start.
Jobs reserve one core, zero MiB and zero GPUs by default. Supply integer
requests for all resources you want counted. Shared `limits` are optional.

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

## Failures and recovery

A zero script exit means success. A positive `timeout_s` applies per attempt
and defaults to unlimited. On timeout the runner sends SIGTERM to the process
group and allows up to one second before SIGKILL. Ctrl+C or SIGTERM also
triggers cleanup. Scripts that detach children into separate sessions must
clean them up themselves. `retries` counts extra attempts (default zero).
After final failure, dependent jobs become blocked and independent work
continues. The run command exits 0 on success, 1 for failed work and 2 for
usage or input errors.

Inspect `status.json` during or after execution. Each atomic snapshot includes
job states, reasons, assignments and timestamped events. Each attempt keeps
`stdout.log`, `stderr.log` and its saved `run/` under `jobs/ID/ATTEMPT/`.

Once the previous scheduler has stopped, resume into another new directory.

```sh
praxic queue run examples/queue.json --resume-from results/first --out results/second
```

The plan, effective configuration, resolved script paths and script
contents must match. The queue rechecks settings and script bytes before
launch and after successful exit. It compares a recorded report digest
before reusing a job that wrote `report.json`. Successful
jobs with existing output directories and reusable prerequisites keep their
original output paths. Keep those directories intact. Other jobs start fresh
with their full retry allowance. Imported modules, input data and environment
changes are outside the fingerprint. Start without `--resume-from` if they
could invalidate previous results.

## Python

```python
from praxic.queue import plan_queue, run_queue, queue_status

limits = dict(cores=2, memory_mb=512, gpu_ids=[])
preview = plan_queue("examples/queue.json", **limits)
result = run_queue("examples/queue.json", "results/python", **limits)
snapshot = queue_status("results/python")
```

All three return JSON-compatible dictionaries. The optional machine limits
further restrict detected and plan resources. `run_queue` also accepts
`resume_from=` with a previous output directory.
