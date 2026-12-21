# D34 companion: Native pool trials, placement and multi-node steps

Detailed protocol notes, cluster trials and follow-ups supporting
[D34](../decisions.md#d34-share-allocations-and-publish-evidence-locally).

## Preparation, fencing and initial trials

An export interrupted after recording a submission once left that run ID
unusable. A durable preparation marker identifies the original snapshot until
the plan is readable by workers, and cannot authorize rebuilding an active
queue. Copying every output for a matching interpreter also made unrelated
dynamic submissions depend on each other's files; include initial commands,
previous branches of this decision program and explicitly reusable steps.

Validate each transition before the winning link, including the bytes
referenced by a complete attempt receipt. An injected damaged receipt could
otherwise poison all later reads of an append-only journal. Replaying the
transition uses the same checks. Identify an ambiguous link reply by the inode
of the writer's private file, since equal data alone cannot distinguish two
writers. An interrupted worker can return after takeover; the new token fences
its late result, but cannot undo a second external effect. Automatically retry
only explicitly repeatable work and keep other uncertain outcomes and their
aliases blocked until investigation.

In an isolated single-host Slurm trial, eight jobs completed a 72-task graph
with 55 discovered leaves while the project was disconnected. Killing a worker
left one failed job and one retry. Under load, using only the payload estimate
to admit work near an eight-second deadline led to interrupted commands. The
first implementation reserved the largest observed staging, capture and overrun
cost for that class, rounded up to seconds
([D39](../decisions.md#d39-verify-recorded-allocations-independently-of-scheduling-choices)
revises that estimate). A loaded repeat completed all 72 tasks without
interruptions.

Cap retry growth and durations inferred from peers at the longest compatible
class walltime. With a 60-second CPU class and a longer GPU class, a CPU-only
task evicted after 45 seconds previously requested 67.5 seconds and could never
run again. Keep the task's own estimate and observed eviction time as lower
bounds, even if they rule out every class.

DelftBlue required an explicit partition and memory per CPU. Keep the class
budget in total MiB and round up only the Slurm request. Two single-CPU jobs on
separate nodes shared the BeeGFS journal. Both ran commands, including work
released on the other host. The login host used a local disk for SQLite and an
offline copy verified on a third machine. These checks cover a small workload.
Network partitions and metadata costs at scale remain unmeasured. Revisit the
transport if larger trials show lost progress or excessive contention. A
network service for claim ordering remains an untested alternative.

## Follow-up: Fail pinned work when its allocation ends

[Placement](../pools.md#resources-and-classes) adds single-node NUMA claims, worker class
targets and `local_to` locality. A NUMA claim needs a class promise,
`numa_cores`, because the planner must decide which class to request before any
allocation reports its layout. Without a promise, an unsatisfiable request
would keep spending the allocation budget. A worker that breaks the promise
refuses to join. The cost is a refused Slurm job on sites that do not keep
allocations on one node. CPU choice is a fixed best-fit rule, so the offline
verifier can recompute every claim.
[D39](../decisions.md#d39-verify-recorded-allocations-independently-of-scheduling-choices)
later separated verification from the live picker.

A task pinned with `local_to` fails when its allocation drains, exits or is
lost. Rerunning a successful upstream could repeat its external effects, and
running elsewhere would ignore the unstaged state the pin stands for. An idle
pinned worker stays only while other work runs or a job is pending, so two idle
pinned workers cannot keep each other alive. Local tests modelled two NUMA
nodes by replacing the sysfs layout, killed an upstream worker and checked the
moved and spread receipts offline. DelftBlue workers also recorded single-CPU
NUMA placements. Revisit the hold rule if pinned work is often lost to idle
retirement on real clusters. An automatic upstream rerun for `repeatable` tasks
remains an untested alternative.

## Follow-up: Launch multi-node commands as steps from the batch host

A multi-node worker is one Slurm job of the class's node count. Its worker
stays on the batch host and starts each multi-node command as an exclusive
`srun` step with one rank per node. Decisions run on the batch host. The
alternatives were one worker per node coordinating through the journal, or one
job per command. The first needs a cross-node barrier in the journal before
every launch. The second pays the queue delay for every command and loses the
shared queue. Exact node counts keep single-node work off expensive multi-node
allocations.

The request keeps the command's executable and `argv` and adds the rank shape
to its conditions. `srun` is pinned and recorded beside the identity. Ranks
receive only the request environment plus Slurm, PMI and PMIx variables, so
settings a program needs appear in `argv`. Revisit the allowlist if an MPI
runtime needs another scheduler-provided variable. The fake Slurm tests include
a missing rank report and a timed-out step. A two-node Open MPI reduction on
DelftBlue returned the expected sum through PMIx. In a separate two-node job,
forced cancellation after both ranks reported left a cancelled Slurm step and
an empty staging directory. The fake Slurm tests also kill a payload wrapper
independently of its job. Remote memory accounting and multi-node GPU steps
remain untested.
