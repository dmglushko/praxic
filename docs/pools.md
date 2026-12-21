# Worker pools

Use a pool when tasks can appear during a run, need different resources, or must
survive the end of a Slurm job. For fixed steps on one machine use a
[saved plan](running.md).

A pool is a **queue directory** that workers share. Each worker is one
long-lived process, locally or in a Slurm job, that takes tasks until none are
left. Your project database stays on one host, the evidence host. Workers never
open it. When the run is done, you publish the queue into the project.

## Try it locally

The [cooling example](../examples/workflow/README.md) starts with one task. After
it finishes, a [decision program](../examples/workflow/branches.py) adds two
branches, and each stops by its own rule. Run this from a checkout.

```python
from pathlib import Path
from praxic_evidence import client as px

source = Path("examples/workflow").resolve()
p = px.open("my-study", study="temperature")
seed = px.Task("seed", {
    "name": "cool",
    "argv": ["/usr/bin/python3", "-B", "cool.py", "1"],
    "code": ["cool.py"],
    "files": ["state.json"],
    "outputs": ["next.json"],
    "conditions": {"stop_at": 8},
}, px.Resources(cores=1, memory=64, seconds=1), repeatable=True, expand=True)
plan = p.pool_plan(
    "Find the first reading at or below 8", scope="Cooling from 128 mK",
    cwd=source, tasks=[seed], expand=source / "branches.py",
    classes=[px.WorkerClass("cpu", cores=1, memory=256)],
    allocation_limit=2, max_tasks=8,
    policy=px.Policy(reuse={"cool": {"mode": "content"}}),
)
run = plan.run("local-1")
print(run.report().counts)
print(run.file("seed", "next.json").read_bytes())
```

`plan.run` starts local workers, waits and publishes. Its queue is under
`my-study/pools/`. The default timeout is 600 seconds.

### Try a branching calculation locally

The same run on the command line shows each step separately:

```bash
project=$(mktemp -d)
queue=$(mktemp -d)
praxic_demo() { python3 -B -m praxic_evidence --root "$project" --study example --json "$@"; }
praxic_demo init
praxic_demo pool prepare examples/workflow/pool.json "$queue"
praxic_demo pool plan "$queue"
praxic_demo pool local "$queue"
praxic_demo pool collect "$queue" --expected examples/workflow/expected.json
praxic_demo pool publish "$queue"
```

`pool save PLAN.json --text TEXT --scope SCOPE` saves a JSON plan in the project.
`pool prepare-saved PLAN_ID DIRECTORY --run-id NAME` stages a saved plan in a new
queue without starting anything.

## Describe the work

### Tasks

A task has a unique `id`, a `step` with the
[same fields as a stage](running.md#stage-fields), and:

| Field | Meaning |
| --- | --- |
| `resources` | See below |
| `repeatable` | Safe to run again automatically after an uncertain interruption. Set it only if the task has no effect outside its private directory. |
| `expand` | Call the decision program after this task |
| `expand_timeout`, `expand_memory` | Limits for that decision, 30 seconds and up to 64 MiB by default |
| `probes` | Paths of [libraries or Spack files](running.md#placement-observations-and-reuse) to record |

List parents before children. The decision program defines
`expand(task, outputs)` and returns more tasks, or nothing to stop. Read a small
output with `outputs[name]` and copy a large one with
`outputs.copy_to(name, file)`. It must be deterministic and safe to repeat. If it
can introduce new source files or executables, list them in the plan's `sources`
and `runtimes`.

### Resources and classes

A **worker class** describes one allocation. A task runs only where it fits.

| Task `Resources` | Meaning |
| --- | --- |
| `cores`, `memory`, `gpu` | Logical CPUs, MiB and whole devices |
| `seconds` | Estimated runtime. The command deadline is `timeout` in the step. |
| `exclusive` | No other pool task in the allocation at the same time |
| `numa` | All CPUs on one NUMA node. The class must promise `numa_cores`. |
| `worker_class` | Only this class, for example for a license or node feature |
| `local_to` | Same allocation as an upstream task, for node-local files |
| `host` | Only this hostname. Slurm planning cannot target it. |
| `nodes` | [Several nodes](#multi-node-commands) |

`WorkerClass` takes `name`, `cores`, `memory`, `gpu` and `walltime` in seconds
(default 120), plus `numa_cores`, `nodes`, `max_concurrent` and
[Slurm options](#slurm). Leave spare memory for the worker itself, and leave room
between `seconds` and `walltime` for startup.

- Memory is a reservation, not a hard limit. When Praxic can attribute a kill to
  memory, the next attempt reserves at least twice as much, up to the largest
  class that fits.
- Thread counts for OpenMP and BLAS are set to the task's `cores`.
- Set `CUDA_VISIBLE_DEVICES` before starting workers. CPU tasks see no GPU.
  Record `cuda` to get stable device IDs.
- A `local_to` task fails if its allocation ends first, and cannot be retried.
  Rerun the pair under a new run ID, with the producer set to `fresh`.

### Limits

| Setting | Limits |
| --- | --- |
| `allocation_limit` | Workers at once, including queued jobs |
| `max_allocations` | Workers over the whole run, by default three times that |
| `max_tasks` | All tasks, including discovered ones (default 10,000) |
| `max_attempts` | Tries per command and per decision (default 2) |
| `max_compute_seconds` | Core-seconds reserved by commands and decisions |
| `max_storage_bytes` | Bytes captured from outputs and logs |

`failure_mode` is `fail_fast` by default. `continue_on_error` keeps independent
branches running. When compute time runs short, commands get shorter deadlines
and extensions as time is returned. `grant_timeout` means that an extension came
too late. The compute limit does not include idle workers, so it does not predict
your cluster bill. Only `max_allocations` can be raised after preparation.

`plan.configure(pool={...})` or `science configure PLAN --settings pool.json`
derives a plan with other classes, limits or Slurm settings. Tasks and code stay
frozen, so save a new plan to change those.

## Reuse results

`fresh`, `content` and `read_only` work [as in saved plans](running.md#placement-observations-and-reuse).
Within a pool, identical requests share one execution. Reuse creates no new
timing. Preparation copies earlier results that may match into the queue. Limit
this with `cache_slots`, a list of content keys or `name:LABEL`. An empty list
imports none.

### Named results

Use a name when the question refers to a particular result, such as a fixed
calibration.

```json
{"reuse": {
  "calibrate": {"mode": "named", "cache_name": "reference-v1"},
  "analyse": {"mode": "content"}
}}
```

| Rule | Behavior |
| --- | --- |
| `named` | Use the named result, or run and store it under the name |
| `read_only` with `cache_name` | Use it or fail |
| `refresh` with `refresh_reason` | Run again and replace the binding, by name if `cache_name` is given |

**A name can return a result made with different inputs, code or hardware.** The
published node lists the differences in `drift`. Names belong to one study.

If two submissions replace the same binding, the first to publish wins. The other
keeps its result for its own tasks, and its node shows `binding_scope: pool`.

### Share running work between submissions

Give concurrent submissions of the same study the same `sharing` directory.
Identical `content` tasks then run once, and the other pools wait for the result.
All workers need write access to every participating queue. Keep each queue until
its own run is published, and use a new sharing directory for the next group.

If the producer is lost, a follower repeats the work only when it is
`repeatable`. Otherwise it reports `shared_unknown_outcome`.

## Slurm

The queue directory must be on a filesystem that the submitting host and all
compute nodes see at the same path, with working atomic hard links, renames and
locks. Keep it private, since it holds code, inputs and logs. The project must
stay on the evidence host's local disk.

```bash
praxic --root "$project" pool prepare-saved PLAN_ID "$queue" --run-id batch-1
praxic pool plan "$queue"
praxic pool submit "$queue" --follow
praxic pool collect "$queue" --expected expected.json
praxic --root "$project" pool publish "$queue"
```

`submit --follow` requests workers with `sbatch` as they are needed. Stopping it
leaves jobs running, and the same command resumes. Inside an existing allocation,
`praxic pool worker "$queue" --class NAME` starts a worker by hand.

**Use one host** for `submit`, `local`, `sync`, `reconcile` and `cancel`. The
first one claims the queue in `.controller-host`, and another host gets
`pool_busy`. To move, stop everything on the old host for good, then delete only
that file.

### Options

At plan level, `partitions` maps class names to partitions, `slurm_memory` is
`per_node` (default) or `per_cpu` for sites that require it, and `slurm_mpi` sets
the `srun --mpi` type. The rest is per class:

| `WorkerClass` field | Slurm request |
| --- | --- |
| `account`, `qos`, `constraint` | The option of the same name |
| `gpu_type` | `--gpus=TYPE:COUNT` |
| `gpus_per_task` | Uses `--gpus-per-task` instead |
| `exclusive_node` | `--exclusive` |
| `max_concurrent` | Not sent. Limits jobs of this class, including queued ones. |
| `queue_delay` | Not sent. Expected wait in seconds. |
| `python` | Interpreter on the compute nodes. Not a shell wrapper. |
| `installed` | Use the Praxic installed in that Python |

Without `installed=True`, compute nodes must see the submitter's Praxic directory
at the same path. Choose a Python build that runs on every node type.

### Check and stop jobs

- `pool sync` refreshes job states without submitting anything. A job keeps its
  place until Slurm confirms that it ended.
- If the job ID was lost, check Slurm yourself, then use
  `pool reconcile QUEUE NAME --job-id N --reason TEXT`, or `--not-submitted` if
  Slurm never accepted the job.
- `pool extend QUEUE --max-allocations N --reason TEXT` raises the total worker
  budget. Then submit again.
- `pool cancel QUEUE --reason TEXT` ends the run permanently. Running commands
  finish unless you add `--force`, which can leave unknown outcomes. Run
  `pool sync` until the jobs have ended, then publish.

Use a separate queue per cluster if job numbers could collide. On a new site, try
a small plan first. It should cover a normal run, `pool cancel` and `pool sync`.
The [cluster trials](../examples/workflow_evaluation/README.md#native-results)
show what has been tested.

## Multi-node commands

Give the class and the task the same `nodes`. `cores` and `memory` are per node,
and the command runs with one rank per node through `srun`. This needs Slurm and
supports CPUs only. `numa` and `host` do not apply.

```json
{
  "run_id": "nodes-1",
  "allocation_limit": 1,
  "classes": [{"name": "pair", "nodes": 2, "cores": 1, "memory": 1000, "walltime": 600}],
  "tasks": [{
    "id": "hosts",
    "resources": {"nodes": 2, "cores": 1, "memory": 500, "seconds": 30},
    "step": {
      "name": "hosts",
      "argv": ["/bin/sh", "-c", "uname -n > host.$SLURM_PROCID"],
      "outputs": ["host.0", "host.1"],
      "timeout": 120
    }
  }]
}
```

This plan checks a cluster without MPI. The two outputs should name different
hosts.

- Ranks share one staging directory inside the queue.
- Ranks get only the declared environment plus Slurm and MPI variables. Put site
  settings in `argv`, for example `/usr/bin/env LD_LIBRARY_PATH=... solver`.
- Slurm must bind tasks to CPUs, with `task/affinity` or `task/cgroup`. Otherwise
  every attempt fails with `output_error`.
- Node count, CPUs per rank and MPI type are part of the reuse key.
- Libraries, Spack and hwloc are observed on every rank. A rank that differs in a
  matched fact fails the attempt.
- Peak memory describes only the `srun` process. Use Slurm accounting for ranks.

## When something goes wrong

`pool status` shows workers, tasks and attempts, and `pool collect` also checks
the output bytes. Neither starts or changes anything. Compare the task list with
the one you expected, because a job that exits 0 may have computed nothing.

| You see | Do this |
| --- | --- |
| A worker died | Nothing if others are running. Otherwise `pool recover`, then `local` or `submit`. |
| `unknown_outcome` | Find out whether the work happened. Then `pool retry QUEUE TASK --reason TEXT` and start workers. |
| `oom`, `grant_timeout`, `walltime`, `lost` | A `repeatable` task retries automatically up to `max_attempts`, then fails. Any other task becomes `unknown_outcome`. |
| `failed`, `timeout` | Never retried automatically. Fix the cause and use a new run ID. |
| `output_error` | Read the log. An output is missing, changed during capture, or a rank check failed. |
| Allocation budget used up | `pool extend` |
| `pool_busy` | Use the named host, or wait for the other launcher |

A retry needs all workers stopped. With `fail_fast`, every failed task must be
eligible before you can retry any. Never retry paid or external work until you
have checked the outside service.

## Publish and check

`pool publish` needs a finished run without live workers or open jobs. If
publishing fails, repeat it, and keep the queue until it succeeds. Add
`--partial` for a snapshot of finished branches while the rest runs.

The published run works like any other: `run.file(task, output)`, `run.report()`
and `verify RUN --snapshot PIN`. `pool inspect RUN` replays the whole history
offline and checks resources, ownership, timings and files. It cannot know which
tasks you meant to include, so compare with your own list.

### Reproduce on Slurm

[Reproduction](running.md#reproduce-a-run) of a pool uses local workers unless
you pass `slurm`. The run must be a final publication, not a partial one.

```python
p.reproduce(run, "scratch", snapshot=p.snapshot(), name="repeat",
            slurm={"directory": queue, "pool": {"partitions": {"cpu": "compute"}}})
```

`directory` must be new and shared with the compute nodes, while the copy stays
on a local disk. `timeout` limits the wait. If it expires, submitted jobs are left
running, so inspect or cancel them.
