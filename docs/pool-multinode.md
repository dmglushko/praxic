# Run multi-node commands in a pool

A pool task can span several Slurm nodes, for example an MPI solver. Give
its worker class and the task the same `nodes` count. Each such worker is
one Slurm job. Its worker process runs on the first node, the batch host,
and starts every multi-node command as an exclusive `srun` job step with
one rank per node. Read [the pool guide](pools.md) first. Everything there
still applies, including preparation, submission, collection and
publication.

Only CPU work is supported across nodes. A multi-node class cannot have
GPUs, and a multi-node task cannot request GPUs, a `host` or `numa`.

## Declare the shape

```json
{
  "run_id": "mpi-check",
  "allocation_limit": 1,
  "slurm_memory": "per_node",
  "slurm_mpi": "pmix",
  "partitions": {"pair": "compute"},
  "classes": [
    {"name": "pair", "nodes": 2, "cores": 4, "memory": 8000, "walltime": 1800}
  ],
  "tasks": [
    {
      "id": "solve",
      "resources": {"nodes": 2, "cores": 4, "memory": 4000, "seconds": 120},
      "step": {
        "name": "solve",
        "argv": ["/home/me/bin/solver", "--steps", "100"],
        "files": ["input.dat"],
        "outputs": ["result.dat"],
        "timeout": 600
      }
    }
  ]
}
```

`cores` and `memory` are per node, so per rank. A task fits a class only
when the node counts are equal and the class can hold the task's cores,
memory and estimate on each node. Two-node tasks never run on single-node
workers and single-node tasks never take a two-node worker. A class can
have more cores per node than one task. Several smaller steps can then
share its nodes, because `srun --exclusive` gives each step dedicated CPUs.
Set `"exclusive": true` on a task that must have the whole allocation.

`slurm_mpi` is optional. It becomes `srun --mpi=NAME`. Leave it out to use
the cluster's `MpiDefault`. The task's walltime estimate, timeout, retries
and failure mode behave as for one node.

## What Slurm receives

`pool submit` asks for the whole shape in one job:

```text
sbatch --nodes=2 --ntasks=2 --ntasks-per-node=1 --cpus-per-task=4 --mem=8000M ...
```

With `"slurm_memory": "per_cpu"` the job uses `--mem-per-cpu`, rounded up
per CPU, as for single-node classes. The batch script starts the worker on
the first node. On joining, the worker checks that the job has exactly the
class's node count and one task per node, then pins the `srun` it found on
its `PATH` by path and SHA-256.

For each attempt the worker's payload process stages code and inputs into
a new private directory, `steps/TOKEN/`, inside the shared pool directory.
It then runs:

```text
srun --nodes=2 --ntasks=2 --ntasks-per-node=1 --cpus-per-task=4 --mem=4000M \
     --exclusive --kill-on-bad-exit=1 --export=NONE --input=none \
     --chdir=POOL/steps/TOKEN [--mpi=pmix] PYTHON -I -B -c ... POOL/steps/TOKEN
```

The step memory is the claim's reservation, which can grow after an
out-of-memory failure, up to the class limit. `srun` itself gets only
`PATH=/usr/bin:/bin`, `LC_ALL=C` and the variables that identify the job
and controller: `SLURM_JOB_ID`, `SLURM_JOBID`, `SLURM_CONF` and
`SLURM_WORKING_CLUSTER`. Job-level defaults inherited by the batch script,
such as `SLURM_MEM_PER_CPU` or `SLURM_EXPORT_ENV`, cannot override the
explicit step options.

On each node a small Praxic shim starts first. It records the rank, the
Slurm node name, the job and step IDs, its CPU affinity and the names of
the variables it passes on. It checks the command's executable against the
frozen digest on that node, then replaces itself with the command in the
shared staging directory. The command sees exactly the request environment
(`LC_ALL`, `PATH`, the thread counts set to the task's cores and
`CUDA_VISIBLE_DEVICES=-1`) plus the scheduler's own step and MPI wire-up
variables. Those are names starting with `SLURM_`, `PMI_` or `PMIX_`, and
`OMPI_MCA_orte_precondition_transports`. The rank discards other
environment variables inherited from the launcher.

When the step ends the payload captures the declared outputs from the
shared directory, then removes it. Ranks usually agree on which one writes
each output. Standard output and error are those of `srun`, which merges
all ranks.

## Settings a program needs

Because no inherited variable reaches a rank, put any setting the program
needs into `argv`. For example, a site MPI built against a library outside
the system path:

```json
"argv": ["/usr/bin/env", "LD_LIBRARY_PATH=/opt/mpi/lib", "/home/me/bin/solver"]
```

The same applies to `I_MPI_PMI_LIBRARY` and similar runtime selections.
These values then become part of the computation identity, as they should.

## Identity and evidence

The request keeps the command's own executable, digest and `argv`. Its
`conditions.launch` records the shape that can change results:

```json
{"nodes": 2, "ranks_per_node": 1, "cpus_per_rank": 4, "mpi": "pmix"}
```

so the same command on a different node count or MPI plugin is a
different computation for reuse. The pinned `srun` is stored in the
request's `launcher` field beside the identity, like the Python that runs a
single-node payload. A Slurm upgrade therefore does not invalidate earlier
results, but the receipt shows which launcher ran each attempt. Memory is
an admission reservation and is not part of the identity.

Each attempt receipt contains one report per rank in `ranks`. A command
counts as successful only if `srun` exited 0 and the reports show ranks
`0` to `nodes - 1`, each on a distinct node, all in the worker's job and
in one step, with no rank error. Otherwise the attempt is an
`output_error` that names the problem. Published executions carry the
same `ranks` list, and `pool inspect` checks it again offline together
with the job's node count from the worker's join record.

Expansion decisions of a multi-node task run on the batch host of a
worker with the same node count, without `srun`, using one CPU and at most
64 MiB. The node count only selects which workers may run the decision.

## Limits

Peak memory and the out-of-memory verdict describe the `srun` process on
the batch host, not the remote ranks. Per-task observers also describe the
batch host. Use Slurm accounting for remote memory use.

If `srun` times out or is interrupted, the payload kills it and then runs
`scancel JOB.STEP` with the `scancel` next to the pinned `srun`, for each
step named in the rank reports. A step that never started a rank has no
reported step ID to cancel. Ending the job always ends its steps.

Every node must see the pool directory at the same path, with coherent
reads after a writer closes a file. Python, Praxic, the command and the
same `srun` path must exist on the nodes. `pool local` never starts a
multi-node class. Inside an existing allocation of the right shape,
`praxic pool worker "$queue" --class pair` works like a submitted job.

## Check a cluster

This plan only uses the system shell. It checks the job shape, one rank
per node and the shared staging directory without MPI:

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
      "argv": ["/bin/sh", "-c", "env | sort > env.$SLURM_PROCID; uname -n > host.$SLURM_PROCID"],
      "outputs": ["env.0", "env.1", "host.0", "host.1"],
      "timeout": 120
    }
  }]
}
```

```bash
praxic --root "$project" --study nodes --json pool prepare nodes.json "$queue"
praxic --json pool submit "$queue" --follow --poll-seconds 15
praxic --json pool collect "$queue"
praxic --root "$project" --json pool publish "$queue"
```

Add `partitions`, `slurm_memory` or class account options as the site
requires. Expect `host.0` and `host.1` to differ. `env.*` should list only
the request environment and Slurm, PMI or PMIx variables. The attempt's
`ranks` should name two nodes and one step. For an MPI program add
`slurm_mpi` if the site needs it and run a small program such as a ring
exchange that writes one output from rank 0.
