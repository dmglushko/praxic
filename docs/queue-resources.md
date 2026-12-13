# Share resources between local queues

Run trusted [queue plans](queue.md) in separate terminals on the same Linux
host. Give each run a new output directory and use the same dedicated private
pool directory for every participating queue.

```sh
praxic queue plan first.json --resource-pool pools/local --json
praxic queue run first.json --out results/first --resource-pool pools/local
praxic queue run second.json --out results/second --resource-pool pools/local
praxic queue resources pools/local --json
```

In Python, pass `resource_pool="pools/local"` to `plan_queue`, `run_queue` or
`QueueDraft.validate`. Use `praxic.pool_status("pools/local")` for the
same snapshot as the inspection command.

For a machine default, set an absolute path or a path starting with `~/`.

```sh
praxic config set machine.resource_pool "$HOME/.local/share/praxic/pools/local" --scope machine
```

A command argument overrides the default. Without either, queues schedule
independently. Portable project settings and queue files cannot select a pool.

Planning shows the pool's absolute path, CPU IDs, memory and GPU limits
without opening or creating a pool. Use the same pool for `queue plan` and
`queue run --expect-plan`. Changing it invalidates confirmation but preserves
the resume fingerprint. When resuming with an explicit override, pass it
again. The queue status records the path used for that run.

## Choose a directory

Use an absent or empty directory separate from the cache, output and
resume directories. Keep pools separate from one another. Relative paths
start at the caller's working directory. Avoid `..` and symlinks in the path.
Use a local Linux filesystem that supports directory and file `flock`,
`O_TMPFILE` and linking through `/proc/self/fd`. For example, use the Linux
home directory on WSL. Keep all participating processes under one user.

Praxic creates directories with mode `0700` and pool files with mode `0600`.
An existing pool directory must belong to you and exclude write access by
others. Ancestors must belong to you or root and deny writes by others
unless protected by the sticky bit, as on `/tmp`. Praxic rejects unrelated
contents, links and mismatched pool records. Leave the directory and its
files in place. Copying, replacing or editing them can invalidate a pool
or break coordination.

## Set one budget

The first runner creates the pool and records its effective limits after
machine, configuration, caller and plan caps. Subsequent runs must match
the exact CPU IDs (the first allowed CPUs in numeric order up to the core
limit), ordered GPU ID strings and memory budget in MiB, even when idle.
A mismatch fails before the new output directory is created. For example,
both plans could use this limits object if the machine allows it.

```json
{"cores": 2, "memory_mb": 4096, "gpu_ids": ["0", "1"]}
```

Use job requests to vary each attempt's share. Jobs reserve disjoint CPU
masks and GPU IDs and their combined declared `memory_mb` cannot exceed
the budget. Memory defaults to zero per job. Set realistic reservations
for all concurrent stages and leave headroom for the OS and other work.
Praxic does not measure or enforce memory consumption. Use a consistent
device namespace without aliases for the same GPU. The usual `taskset`
and `CUDA_VISIBLE_DEVICES` settings apply.

A job waiting for capacity stays pending with a reason such as
`waiting for resource pool: memory_mb`. Smaller jobs can still start.
Priority and dependencies apply within each queue. There is no global
ordering or fairness guarantee. Pause, continue and cancel still target
one output directory. Retry delays and reused successes hold no resources.
A changing shortage updates the current reason without adding another wait
event. Status updates for these changes are batched for up to half a second.

A damaged pool prevents a queue from starting. If the pool becomes invalid
during a run, a job that cannot reserve resources fails before launch.
Already running jobs keep their reservations and can finish. Fix the pool
without altering live leases, then use `--resume-from` with a new output
directory to reuse successful jobs.

## Inspect reservations

`praxic queue resources DIR` reads an existing pool without creating or
updating files. Add `--json` for a version 1 snapshot like this one.

```json
{
  "version": 1,
  "resource_pool": "/home/me/pools/local",
  "capacity": {"cpu_ids": [2, 3], "gpu_ids": ["0", "1"], "memory_mb": 4096},
  "available": {"cpu_ids": [3], "gpu_ids": ["1"], "memory_mb": 3072},
  "allocations": [
    {"out": "/home/me/results/first", "id": "fit", "attempt": 1,
     "cpu_ids": [2], "gpu_ids": ["0"], "memory_mb": 1024}
  ]
}
```

Each allocation identifies a queue by absolute output directory, job ID
and one-based attempt. A reservation can appear during input rechecks
before launch and disappear before the runner publishes the result. A
crashed runner's last queue snapshot can remain stale.

## Lifetime and failure boundaries

The runner serializes admission with a short exclusive directory lock.
It publishes `capacity.json` and each new lease only after writing the
complete file. An attempt locks one lease named for its first CPU and
records the entire allocation there. Readers take a shared directory
lock and probe the leases with nonblocking shared locks. Only exclusively
locked records count. An unlocked record can remain until a new attempt
needs that slot.

The controller passes the locked descriptor to the attempt supervisor and
closes its own copy. The supervisor passes a copy to the direct script or
workflow process and holds its own through descendant cleanup, including
timeout and cancellation. If the controller dies, the supervisor can still
enforce the attempt timeout. If the supervisor dies, the direct job retains
its lease, even if the controller also dies. The kernel releases the lock
when the last copy closes. A failed launch releases its reservation too.

After supervisor failure, the job may continue without a timeout or cancel
handler. The queue can report failure while the job still runs. Keep the
inherited descriptor open for the life of the job. A descendant that closes
inherited descriptors can outlive both the direct job and the supervisor
without holding the lease. Conversely, an inherited copy can extend the
reservation. Check for remaining work after a crash before starting a new
pool or running outside the pool.

This is cooperative coordination within one trusted host. Other pools,
independent runs and programs that override their assigned resources can
overlap. The pool does not isolate untrusted processes or coordinate a
cluster. To change capacity, drain all participating queues and jobs first,
then choose a fresh pool directory.
