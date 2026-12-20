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

The batch host and every rank need the class Python at the same path.
With [`installed=True`](pool-slurm.md#worker-python), each node imports
Praxic from that environment. Otherwise all nodes must see the same source
directory. Each attempt rechecks the launcher and each rank hashes the
executable it will run. This costs a full read per rank and can put pressure
on shared storage for large binaries. Independent checks detect an executable
changed after the worker joined or a node with a different local copy.
A cached digest based on path or file metadata could miss either change.

For each attempt the worker's payload process stages code and inputs into
a new private directory, `steps/TOKEN/`, inside the shared pool directory.
It then runs:

```text
srun --nodes=2 --ntasks=2 --ntasks-per-node=1 --cpus-per-task=4 --mem=4000M \
     --exclusive --kill-on-bad-exit=1 --export=NONE --input=none \
     --chdir=POOL/steps/TOKEN [--mpi=pmix] PYTHON -I -B -c ... POOL/steps/TOKEN
```

The step always uses [`srun --mem`](https://slurm.schedmd.com/srun.html#OPT_mem)
for the claim's per-node reservation, including after an out-of-memory
retry. The `slurm_memory` setting applies only to the batch request.
For example, a class with four CPUs and 1000 MiB can request 250 MiB
per CPU from `sbatch`. A one-CPU task in that class can still request
512 MiB per node for its step.

`srun` itself gets only
`PATH=/usr/bin:/bin`, `LC_ALL=C` and the variables that identify the job
and controller: `SLURM_JOB_ID`, `SLURM_JOBID`, `SLURM_CONF` and
`SLURM_WORKING_CLUSTER`. Job-level defaults inherited by the batch script,
such as `SLURM_MEM_PER_CPU` or `SLURM_EXPORT_ENV`, cannot override the
explicit step options.

On each node a small Praxic shim starts first. It records the rank, the
Slurm node name, the job and step IDs, its CPU affinity and the names of
the variables it passes on. It checks the command's executable against the
frozen digest on that node and repeats the task's observations there (see
[Observations on every node](#observations-on-every-node)). It writes its
report, checks once more that the payload has not withdrawn the step, then
replaces itself with the command in the shared staging directory. The command sees exactly the request environment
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
counts as successful only if `srun` exited 0 and the reports show:

- ranks `0` to `nodes - 1`, each on a distinct node, with no rank error;
- all ranks in the worker's job and in one ordinary step, whose ID is a
  decimal number (never `batch`, `extern` or another special step);
- exactly `cpus_per_rank` CPUs in each rank's affinity;
- the declared rank observations, agreeing on every matched field.

Otherwise the attempt is an `output_error` that names the problem, for
example `rank 1 on node7 ran on 8 CPUs, not 4`. The exact CPU count needs
Slurm to bind each task to its CPUs, with `TaskPlugin=task/affinity` or
`task/cgroup`. Without binding every rank sees the whole node and no
multi-node command can succeed.

The receipt also has a `step_window`: the batch host's monotonic time just
before `srun` started and when it ended, or `null` if it never started.
Steps of one worker share a batch host, so their windows compare without
clock skew. When a step finishes, its ranks must not share a CPU on any
node with an earlier finished step of the same worker whose window
overlaps its own, and they must not reuse that step's ID. The later step
of such a pair becomes an `output_error` that names the shared CPUs. The
earlier result is kept, because it was already accepted when it finished.

Published executions carry the same `ranks` list. `pool inspect` replays
the journal offline and checks all of the above again, with the job's node
count from the worker's join record. Receipts written before `step_window`
and rank CPU checks existed do not replay with this version.

Expansion decisions run on the batch host of a worker with the same node
count, without `srun`. Each uses one CPU. By default the scheduler reserves
the smaller of 64 MiB and the task's memory per node. Set `expand_memory`
in MiB to request a different reservation, including one above 64 MiB.
At least one class with that node count must be able to provide it.

## Observations on every node

The worker still observes the batch host before it claims a task. That
observation is the request's `observed` field and decides reuse, as for a
single-node task. Each rank then repeats, on its own node and bound to its
own CPUs:

- the task's selected observers: `libraries`, `spack` and `hwloc`;
- `architecture` and `cpu_model`, if the policy records them.

The results are kept apart from the request, in each rank report's
`observed` field. `hostname`, `affinity` and `slurm` describe one node by
nature and are not repeated. Each rank stores its Spack lock by digest in
the queue. Offline inspection checks each manifest against its own lock
even if the batch host observed a different one. It verifies library and
hwloc records as on the batch host, using the rank's CPU mask.

A failed rank observation is a rank error, so the command does not start
on that rank and the attempt fails. If the reuse policy matches a field
that the ranks observe, for example `libraries.libmpi.so.40`, every rank
must report the batch host's value. Otherwise the result becomes an
`output_error` such as `rank 1 on node7 observed a different
libraries.libmpi.so.40`, and it can never be reused for a matching
request. A difference in a field the policy only records is kept in the
reports and does not fail the attempt. `hwloc.affinity` and
`hwloc.locality` follow each rank's own CPU binding, which Slurm chooses,
so ranks are not compared on them. A match on all of `hwloc` compares the
remaining fields, such as the topology and its digest.

Rank observations run inside the step, so they count against its timeout.
A reused result is chosen from the batch-host observation alone, because
a reuse hit starts no ranks. The guarantee is about the producer: every
one of its ranks agreed with its batch host on each matched field.

## Limits

Peak memory and the out-of-memory verdict describe the `srun` process on
the batch host, not the remote ranks. Use Slurm accounting for remote
memory use.

The CPU overlap check sees what each rank reported at its start. An
interrupted or timed-out step can keep its CPUs after `srun` ended, until
`scancel` takes effect. Slurm does not give those CPUs to another step
meanwhile, but the check does not cover that interval.

If a command times out or the payload is interrupted by `cancel --force`,
the worker's walltime or the worker's death, it first withdraws the step by deleting
`command.json`. A rank that has written its report but not yet passed its
final check then exits without starting the command. The payload reads the
reports and runs `scancel --quiet JOB.STEP` with the `scancel` next to the
pinned `srun`, while `srun` is still running, and only then kills `srun`.
On timeout, the two-second grace period to drain the output pipes starts
after the cancellation attempt and the signal to `srun`.
Only a step ID taken from a valid report of the worker's own job is
ever passed to `scancel`. A step that never wrote a report has no step ID
to cancel, but its ranks cannot start the command after the withdrawal.
Ending the job always ends its steps.

The worker signals all interrupted payloads and continues sending
heartbeats while they stop. Each multi-node payload has 45 seconds after
SIGTERM before SIGKILL. Each `scancel` call may take 15 seconds. If a
payload leaves `steps/TOKEN/` behind, the worker withdraws the command
and tries to cancel each reported step. If Slurm does not acknowledge
cancellation, the worker drains the allocation and keeps the reports.

A peer can intervene only after the journal records the loss or failed
attempt. A late heartbeat that wins the race against expiry preserves the
step. Peers run cleanup in the background so they can renew their own leases.
They use `scancel` beside the recorded `srun`. A login host without
`SLURM_CLUSTER_NAME` targets the recorded cluster with
[`scancel --clusters`](https://slurm.schedmd.com/scancel.html#OPT_clusters).
If the reported cluster is unknown or differs from the peer's cluster,
the peer withdraws the command and leaves the reports for later recovery.
`pool recover` can retry a failed cancellation. Once `pool sync` confirms
that the job has ended, it can remove the directory without cancelling
anything. A follower in a different queue never controls these steps.

The withdrawal relies on the shared file system showing a deleted
`command.json` to a rank that opens it afterwards, like the other
close-to-open guarantees below. A rank report that is not yet visible to
the batch host leaves its step uncancelled. That step's ranks have already
started the command and run until the step or job ends.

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
requires. Expect `host.0` and `host.1` to differ, and each rank's
`affinity` to list exactly one CPU. `env.*` should list only
the request environment and Slurm, PMI or PMIx variables. The attempt's
`ranks` should name two nodes and one step. For an MPI program add
`slurm_mpi` if the site needs it and run a small program such as a ring
exchange that writes one output from rank 0.
