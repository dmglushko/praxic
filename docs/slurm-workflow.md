# Typed workflow sweeps on Slurm

Use `praxic cluster` for one complete Cartesian sweep of trusted modules.
Each array task runs one point. The separate [Slurm pool](slurm.md) distributes
stage requests from a Python experiment.

Only the worker runs modules. None of these commands contact a scheduler.
Keep the array directory private and use trusted storage. Checksums detect
changes but cannot authenticate a writer who can replace files and checksums.
The workflow snapshot covers declared files. Pin the interpreter, runtime
and any undeclared dependencies separately.

## Render and review

Run from the project directory on a shared filesystem. Compute nodes need
the same paths, Praxic installation, interpreter, configuration and inputs.
Choose a new directory.

```bash
praxic cluster render examples/modules --out smoothing-array \
  --cpus 1 --mem 2G --time 00:20:00 --gpus 0 \
  --max-concurrent 2 --max-new-stage-executions 2
```

[Settings](settings.md) can supply defaults. Command arguments take
precedence within the machine limits.

| Render option | Setting |
| --- | --- |
| `--cpus`, `--mem`, `--time`, `--gpus` | `slurm.cpus`, `slurm.mem`, `slurm.time`, `slurm.gpus` |
| `--max-concurrent` | `slurm.workers` |
| `--max-new-stage-executions` | `launch.max_new_stage_executions` |
| `--partition`, `--account` | `machine.partition`, `machine.account` |

GPUs default to zero. Account and partition are optional. Supply the other
values through flags or settings. Remove any `execution.max_branches` limit
before rendering. The stage budget applies per attempt at one point. Each
new stage request counts once across warmups and repeats. A fresh private
cache means a zero budget blocks new work.

Review `manifest.json`, `manifest.sha256` and `array.sh`. The manifest pins
ordered axes, labels, typed values, workflow and input hashes, effective
settings, paths, allocation and budget. Indices start at zero and the last
axis varies fastest. The example has six points. Task 3 selects window 5
and method `median`. The script passes the reviewed checksum to the worker
and reads the index from `SLURM_ARRAY_TASK_ID`.

Rendering checks individual node requests against the allocation and
enforces `machine.max_cores`, `machine.memory_mb` and the configured GPU
count. Workers check CPU affinity, Slurm CPU and memory limits when set,
and visible GPUs against `machine.gpu_ids`. Check the site's array limits,
memory for concurrent stages and time for the whole point. The scheduler
enforces the allocation. A local simulation imposes no wall-time or memory
quota.

## Simulate and retry

To exercise the example locally, run each point once from the same directory.

```bash
for index in 0 1 2 3 4 5; do
  praxic cluster worker smoothing-array --index "$index" || break
done
```

For a scheduled run, review the script and submit it yourself using a
separate, fresh array directory. Each worker claims `tasks/INDEX`
exclusively and runs the workflow with every axis selected. Its saved run
remains partial. A receipt binds its verified report bytes and index to the
manifest. A second worker cannot overwrite an existing task.

After a worker error, look under `failed/INDEX-*/task` for diagnostics.
The index becomes missing again. Retry the same worker command with that
index and unchanged inputs. A hard interruption can leave an unreceipted
task. Once all workers have stopped, move that directory outside `tasks`
before retrying. Render a fresh array if the plan or inputs need to change.

## Inspect and collect

```bash
praxic cluster status smoothing-array --json
praxic cluster collect smoothing-array --out smoothing-run
```

Run `status`, `worker` and `collect` from the directory where you rendered
the array. Keep the workflow and its declared files at the same paths
until collection finishes. The generated script changes to this directory
automatically. If the working directory, inputs, settings or workflow no
longer match, status includes a `reason` and refuses to mark tasks complete.
The collected run can move independently of the array.

Status lists present tasks and counts missing indices. A task without a
valid receipt, including one still running, is invalid for collection.
Changed inputs, settings or report bytes and unexpected entries under
`tasks` block completion. Status exits 0 for complete coverage, 1 for
incomplete or changed coverage and 2 for an error. All commands support
`--json`.

Collect after the workers stop. Collection requires exactly one verified
result per original index. It checks choices, decisions, workflow evidence,
stage inputs and settings, metrics and bundled artifact hashes. It publishes
a new run directory with the original branches in index order, both CSV
layouts, the snapshot and a task inventory. Total wall time sums the worker
run times. It can exceed elapsed array time.

Final artifacts travel with the run. Set `cache.bundle` to `stages` before
rendering to include intermediate artifacts too. Otherwise keep task caches
if you need those intermediates. Original execution metadata can contain
machine paths.
