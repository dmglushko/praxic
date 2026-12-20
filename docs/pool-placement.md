# Place pool tasks on NUMA nodes, classes and allocations

A [pool task](pools.md) can ask for more than a number of CPUs. Three
`Resources` fields control where its command runs:

* `numa=true` puts all of its CPUs on one NUMA node of the worker.
* `worker_class="NAME"` runs it only on workers of that class.
* `local_to="TASK"` runs it in the same allocation as an upstream task.

Each one also applies to tasks returned by a decision program. The
scheduler, the worker and the offline verifier all apply the same rules.

## Keep a command on one NUMA node

Set `numa_cores` on a worker class to the number of CPUs each allocation
of that class provides on one NUMA node. A NUMA task with more than one
core must fit within that number. A class without `numa_cores` can only
run single-core NUMA tasks. A plan that no class can satisfy is rejected
at preparation.

```json
{
  "classes": [
    {"name": "socket", "cores": 32, "memory": 128000, "walltime": 7200, "numa_cores": 16}
  ],
  "tasks": [
    {
      "id": "solve",
      "step": {"name": "solve", "argv": ["/work/build/solver"], "outputs": ["answer"]},
      "resources": {"cores": 16, "memory": 32000, "seconds": 1800, "numa": true}
    }
  ]
}
```

In Python, the same fields are `WorkerClass(..., numa_cores=16)` and
`Resources(cores=16, numa=True)`.

On joining, a worker reads the NUMA layout of its CPUs from
`/sys/devices/system/node`. A kernel without NUMA support has one node.
The local launcher reads the same layout once and passes it to each local
worker. When it chooses a worker's CPUs it places them on as few nodes as
possible. A worker whose CPUs give fewer than `numa_cores` on any one node
refuses to join with `cpu_placement`. For Slurm, ask the site how to keep
an allocation on one socket or node, for example with a partition or a
constraint. A refused job uses one allocation from the lifetime budget.

For a NUMA claim, the live scheduler prefers the node with the fewest
free CPUs that can still hold the whole request. Tasks without `numa` follow the same preference when they
fit on one node, which keeps other nodes free for NUMA work. Otherwise they
take CPUs from the nodes with the most free CPUs first. The command gets
this CPU set as its affinity, as before. Memory placement is left to the
Linux default, which allocates on the node of the CPU that first touches
a page. Praxic does not set a memory policy.

The scheduler checks that a backfill extending past a reservation leaves
enough cores on a single node for a waiting NUMA task. A pinned task is
listed as unplaced when its estimate exceeds its worker's remaining time.

`status` and the published report show each worker's layout in
`workers.WORKER.numa` and each task's nodes in `allocation.numa_nodes`.
To include placement in reuse decisions, record `affinity` or
[hwloc](pool-observers.md) and add it to the policy `match`.

## Run a task on one worker class

`worker_class` limits a task to one class, even when a cheaper class has
enough capacity. The planner requests that class for it, and other
workers never claim it. Use it for a licence, a node feature or hardware
that the CPU, memory and GPU counts do not describe. A local launch only
starts classes that fit the host. A task for any other class stays ready
until a worker of that class joins, for example one started with
`pool worker --class NAME`.

The decision program of an expandable task is ordinary Python. It runs on
a worker with the same node count and any required hostname, independently
of its task's class, NUMA or locality settings.

## Run a task in its upstream's allocation

`local_to` names a task whose outputs this task reads. Once that upstream
succeeds, this task can start only on the worker that ran the accepted
upstream attempt. Use it for state outside the declared outputs, such as
node-local scratch files, a warm file cache or a large file on a local
disk. Praxic does not copy that state. The task's computation identity
includes the upstream computation it was colocated with, under
`conditions.local_to`.

```python
from praxic_evidence.pool import Resources, Task

mesh = Task("mesh", mesh_step, Resources(cores=4, seconds=600))
solve = Task(
    "solve",
    {**solve_step, "inputs": {"mesh.json": {"step": "mesh", "output": "mesh.json"}}},
    Resources(cores=8, seconds=3600, local_to="mesh"),
)
```

A decision program can return children with `local_to` set to its own
task ID. They then run where its command ran.

A cache hit runs no command. For a hit from this pool the child follows
the worker that executed the original command, even if a different
worker recorded the hit. Results imported from another run or shared
queue have no local allocation in this pool. A child requiring one
fails before launch. Give producers of machine-local state the `fresh`
[reuse policy](policies.md) to ensure a new execution.

The planner holds the producer's allocation while a decision can add
local children or an unfinished child still needs it. This includes a
ready alias awaiting a potential hit for a pinned child. The worker waits
through gaps between submitter polls when another allocation can make
progress. The local launcher checks which classes can fit alongside
the worker. If no other work can proceed, a pin alone cannot keep an
idle allocation open.

A standalone worker started outside Slurm and the local launcher gives
an absent submitter up to the longer of `idle_seconds` and `lease_seconds`
to supply another class. Running or pending work resets that wait.

### When the upstream allocation ends

A pinned task cannot move. When it is ready and its worker drains, exits
or is lost, Praxic fails it with `local_to allocation ended`. It fails at
release with `local_to allocation cannot host task` when the worker can
never run it, for example with too little memory or a different `worker_class`. The run then completes instead of waiting for
an allocation that cannot return. With `fail_fast` it stops. With
`continue_on_error` independent branches continue and consumers of the
failed task are blocked. A task that would only be cancelled by a stopped
run is not reported as a locality failure.

Run the pair again with a new run ID, or remove `local_to` if the state
can be recreated. Praxic does not rerun a successful upstream to
re-establish locality, because it cannot know whether the upstream's
external effects are safe to repeat.

## Verify placement offline

`pool inspect` replays the journal using only the local store. Each join
must partition its CPUs into node groups and keep its class promise. Each
claim must use the requested number of free CPUs, match its
`worker_class` and, for `local_to`, use the original producer's worker.
A NUMA claim must fit on a single node. Replay accepts any assignment
satisfying those constraints, regardless of the live scheduler's current
preferences. A locality failure must follow from the recorded worker states.

The layout itself is reported by the worker, like its affinity. The
verifier checks that it is consistent, not that it matches the hardware.
Record the hwloc observer when the physical topology needs independent
evidence.
