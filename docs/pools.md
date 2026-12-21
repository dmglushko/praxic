# Run a native worker pool

Use a pool when tasks can appear during a run, need different amounts of
a machine or must survive an allocation ending. Each allocation runs one
long-lived worker. A worker can run several commands, release children and
take work from the same queue as its peers. All allocation slots are available
for work. A separate Slurm controller job is unnecessary.

Use a [local graph](engines.md) for a fixed set of file dependencies on one
machine or an [ordered workflow](workflows.md) for an interactive Python loop.
These interfaces keep their own budgets and retry rules.
To keep a reusable recipe in a project, [save a native experiment](experiments.md#save-a-native-pool).
You can reopen the plan, inspect its history, launch it locally or stage a
new Slurm submission from the saved code and inputs.

## Try a branching calculation locally

From a Linux checkout, start a disposable local project. The project owns
the SQLite database. The separate queue holds only files needed for transport.

```bash
project=$(mktemp -d)
queue=$(mktemp -d)
praxic_demo() { python3 -B -m praxic_evidence --root "$project" --study example --json "$@"; }
praxic_demo init
praxic_demo pool prepare examples/workflow/pool.json "$queue"
praxic_demo pool plan "$queue"
praxic_demo pool local "$queue"
praxic_demo pool status "$queue"
praxic_demo pool collect "$queue" --expected examples/workflow/expected.json
praxic_demo pool publish "$queue" > "$project/run.json"
run=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["result"]["id"])' "$project/run.json")
praxic_demo pool inspect "$run"
```

The [plan](../examples/workflow/pool.json) starts 128 millikelvin above ambient.
The seed halves that to 64. The [decision](../examples/workflow/branches.py)
then measures every half-life on one branch and every two on the other.
Each stops at its first reading of 8 or less. Check the six task IDs against
the [expected inventory](../examples/workflow/expected.json). The terminal
values are 8 and 4.

`pool plan` previews placements, class requests, retirements and tasks without
a suitable worker. It reserves nothing. `status` shows the saved task and
worker states. Its `running` entries identify the current owner, attempt
token, action, CPUs, devices, memory and timeout. `collect` also checks the
staged and returned bytes and includes attempts. Only a successful task has
accepted outputs. A failed command's diagnostic bytes remain in its attempt.
All three are read-only and work while the project is disconnected.
No read polls Slurm, starts a command, evaluates a decision or recovers a
worker. Check `complete`, `status`, the task inventory and the allocation
report separately. A job that exits zero can contain a failed calculation or
finish no calculations at all.

## Specify a study

The Python interface uses the same fields as the CLI plan. `store` must be
an initialized `praxic_evidence.store.Store`. For a CLI plan the working
directory is the directory containing the plan.

```python
from pathlib import Path
from praxic_evidence.policy import Policy
from praxic_evidence.pool import Pool, Resources, Task, WorkerClass, prepare

source = Path("examples/workflow").resolve()
step = {
    "name": "cool",
    "argv": ["/usr/bin/python3", "-B", "cool.py", "1"],
    "code": ["cool.py"],
    "files": ["state.json"],
    "outputs": ["next.json"],
    "conditions": {"stop_at": 8},
}
pool = prepare(
    store, "example", "cooling-2",
    [Task("seed", step, Resources(cores=1, memory=64, seconds=1),
          repeatable=True, expand=True)],
    cwd=source, directory=queue, expand=source / "branches.py",
    classes=[WorkerClass("cpu", cores=2, memory=512, walltime=600)],
    allocation_limit=3, max_allocations=6, max_tasks=8,
    policy=Policy(reuse={"cool": {"mode": "content"}}),
)
pool.run_local()
report = Pool(queue).publish(store)
```

Use a new empty directory and a new run ID for a different submission.
For the Python example, set `queue` to a new directory as well.
Reopen an existing one with `Pool(queue)`. Preparing the exact same plan and
ID reopens its original cache snapshot. If preparation was interrupted,
repeat the command with the original inputs and directory. Praxic can
finish an incomplete export. It refuses to recreate a missing journal
after a worker could have started. A changed plan under that ID is an error.
Keep the queue at its original absolute path until publication.

* Give every task a unique ID. Use the same step fields as a
  [file graph](engines.md#declare-a-file-graph). Write a dependency as
  `"inputs": {"state.json": {"step": "seed", "output": "next.json"}}`.
  An artifact ID can replace the inner object. List parents before children.
  Praxic validates paths, output names and whether any class can run each
  task before admission.
* Set `expand=true` on a task to call `expand(task, outputs)` in a separate
  process after a successful command or cache hit. `outputs` is a read-only
  mapping. Listing names reads no file contents. `outputs[name]` loads that
  file into memory. For large files, call `outputs.copy_to(name, destination)`
  with a private binary file. Use the copy only after the method returns
  the verified byte count. Discard it on error.
  Return or yield more `Task` objects in dependency order, or
  return an empty iterable to stop. Entries can depend on previous decisions.
  The accepted list is recorded, including an empty one. Make the function
  deterministic and safe to repeat if its process disappears before acceptance.
  The body is trusted Python. Keep arguments, imports and file access explicit.
* Prepare freezes the program digest and target, declared files, artifact
  bytes and decision source. For work first named by a decision, list any
  extra relative source paths in `sources` and absolute executable paths in
  `runtimes`. Code, inputs and outputs are staged in private directories.
  Executables must resolve to the pinned target and digest on the worker.
  Libraries, system services and arbitrary undeclared reads remain the
  submitter's responsibility.
* `max_tasks` counts logical tasks, including discovered tasks. The default
  is 10,000. `allocation_limit` bounds concurrent jobs, including queued
  submissions. `max_allocations` bounds the whole run and defaults to three
  times the cap. A continuation uses the remaining budget. `max_attempts`
  defaults to two per command and two per decision. On an expandable task,
  set `expand_timeout` in seconds (default 30) and `expand_memory` in MiB
  (default the smaller of 64 and the command reservation). Decisions use
  one core. The allocation deadline and remaining study budget still apply.
  If a worker runs out of walltime first, another worker can retry just the
  decision within `max_attempts`. Reaching `expand_timeout` itself fails
  the decision. Memory is a scheduling reservation. Use the worker Python environment
  for installed dependencies. There is no byte cap on the decision source.
  It is loaded and compiled in memory each time the decision runs.
* Linux checks argument and environment size on each execution host.
  Look for `E2BIG` in the launch error or, for remote Slurm ranks, in
  the step's stderr. The pool does not automatically retry those failures.

## Study budgets and cancellation

Set either or both positive integer limits in the plan. The journal
records a reservation at claim time and any later grants to that attempt.

* `max_compute_seconds` counts core-seconds. Each command reserves its
  deadline times its cores per node times its nodes. A decision uses one
  core. When capacity is tight, workers divide the remaining time among
  ready tasks up to the pool's CPU capacity. When a peer finishes, new
  tasks share the returned time with running commands and decisions
  whose deadlines were shortened. Each can reclaim time up to its
  original deadline. Workers offer returned time early to decisions and
  commands likely to use it. Halfway through a shortened reservation,
  even an underestimated command can get an extension. The worker pushes
  extensions over a private local socket while the payload drains its pipes.

  A command that times out records the deadline it actually used when
  grants were enabled. An extension that arrived too late is released.
  A missed renewal with time still available produces `grant_timeout`.
  Only decisions and repeatable commands can retry automatically, up to
  `max_attempts`. A non-repeatable command needs investigation. An expired
  decision cannot release children. When a shortened deadline exhausts
  the budget, the stop reason is `compute_budget`.

  Command time excludes
  scheduler waits and idle workers. Cleanup after a deadline can take
  additional time. This limit cannot predict the cluster bill.
* `max_storage_bytes` bounds new captures of declared outputs and the two
  diagnostic streams. After the command exits, the worker reserves the
  combined size of its captures in one grant. If they exceed the available
  bytes, capture fails before writing the files. Without this option, declared files have no byte ceiling.
  Repeated bytes count again for each capture. The limit
  excludes staged inputs, reused results, scratch space, logs and journal
  metadata. Use a filesystem quota to limit total disk use.

Lost attempts spend their reservations. Failed captures spend the bytes
already granted, since some files may have been written. Check `budget` in
the report for limits, charges, active reservations and the stop reason.
Using the last byte still permits decisions
with remaining compute time. Reuse can still satisfy requests after
either limit is reached. A miss cannot start an unfunded command. Publish
the settled history to see which tasks finished or were cancelled.

An exhausted allocation count leaves the run available for continuation.
To raise that count, record a larger **total** and a reason. The original
plan and simultaneous limits stay fixed.

```bash
praxic pool extend "$queue" --max-allocations 12 --reason "Finish the remaining branches"
praxic pool submit "$queue" --follow
```

To end a run, use `praxic pool cancel "$queue" --reason "Study stopped"`.
This records a permanent stop, drains active commands and requests
withdrawal of queued jobs. Use `--force` to interrupt running commands,
including after an earlier drain request. An interrupted non-repeatable
command can have an unknown outcome. If the storage budget cannot cover
its diagnostics, the receipt still records the interruption and why the
streams were omitted. Those streams consume no storage grant.
Repeating cancellation retries
scheduler requests. Use `pool sync` until Slurm confirms the jobs have
ended, then publish. In Python use `pool.extend(12, reason=...)` and
`pool.cancel(reason=..., force=False)`.

## Resource placement

Class and task memory are integer MiB. `cores` counts Linux logical CPUs,
`gpu` counts devices, and `walltime` and `seconds` use integer seconds.
The latter estimates the runtime and must leave room for worker startup in
at least one class. The step's `timeout` is a separate command deadline.
`queue_delay` estimates seconds waiting for a worker class.

Reserve space for worker overhead. The reported `peak_mib` measures
the largest child resident set. It excludes the Python wrapper and does
not sum concurrent processes. Diagnostic streams spill to temporary
storage above 64 KiB each. Allow up to 16 MiB of scratch per stream with
the default settings. A memory-backed temporary directory also consumes
host memory. The storage grant charges the retained bytes on capture.

Workers use the intersection of inherited affinity and any policy CPU mask.
The local launcher supplies more workers as branches appear. Narrow its
host budget with `--cpus`, `--memory` in MiB and `--devices`. Use repeated
`--class` options to choose the initial set of allocations explicitly.
A task receives disjoint CPUs and devices and its own thread counts for
OpenMP, BLAS and other supported runtimes. `exclusive=true` keeps the
entire allocation free of other pool tasks while the command runs. It
does not reserve a physical host from unrelated jobs. `host` requires a
matching hostname. Use an existing worker on that host for machine-local
inputs. The automatic Slurm planner cannot infer a partition for a hostname.

Use [placement rules](pool-placement.md) for a specific `worker_class`,
CPUs on one NUMA node (`numa` with a class guarantee of `numa_cores`),
or the worker that produced an input (`local_to`). Use matching `nodes`
counts on a CPU class and task for [multi-node steps](pool-multinode.md)
with one rank per node. These steps require Slurm.

Set `CUDA_VISIBLE_DEVICES` to the assigned indices or full GPU UUIDs before
starting workers. The pool cannot widen this list. CPU-only commands see
`-1`. Add `"cuda"` to `Policy.record` to probe the actual CUDA driver, check
the number of visible whole devices and convert ordinals to stable UUIDs.
This requires a working driver on the allocation. Without the probe, masks
are scheduler declarations. For example, index 0 on two machines can be
different GPUs. Use UUIDs and explicit reuse criteria for device-specific
results. A visibility mask, thread counts and affinity constrain cooperative
programs. Use scheduler cgroups for hard isolation.

Memory is an admission reservation. Workers honor physical, visible cgroup
and Slurm limits, account for simultaneous reservations and increase estimates
using the largest recorded peak for the same step name. The peak is the
largest child resident set, so a process tree may need a larger reservation.
A failed command killed by `SIGKILL` with a contemporaneous rise in the same
cgroup's OOM kill count is classified as `oom`. The next reservation grows
to at least twice the previous one, up to the largest compatible class.
The receipt saves the two counter readings in `oom_kills`, or null if no
consistent pair was available. A bare kill supplies no OOM evidence. A
shared counter cannot identify the victim of two simultaneous kills.

Placement favors constrained work and long known dependency paths. A task
that must wait can reserve a future start. Other tasks may finish before it
or fit beside it. After `starvation_seconds` (default 60), the oldest waiting
requests get priority, including when a reservation opens. Workers learn
from overruns and leave work that will not fit for another allocation.
Retry growth and estimates learned from other tasks are capped at the
longest compatible worker class walltime. The task's own requested time
and the duration of a previous walltime eviction remain lower bounds.
The worker estimates staging and capture separately from command runtime.
It halves the previous overhead estimate on each success and keeps the larger
of that value and the latest measured overhead. The worker subtracts that
allowance after the first launch. Replay checks the actual allocation deadline.
The scheduling [simulator](../examples/workflow_evaluation/scheduling.py)
uses the same decision function.

## Reuse and failures

Unspecified stages execute fresh. Set [reuse policy](policies.md) by step
name. `content` allows a verified producer, `read_only` fails on a miss,
and `fresh` bypasses lookup, sharing and publication to the cache. Use
`upstream="bytes"` only if two parents with identical output bytes are
interchangeable. The default also compares their computation identities.
The key includes declared conditions, code, input bytes, executable, command
environment, output contract, timeout and selected matching observations.
A CPU count can change the thread environment. A device assignment changes
the visibility mask. Use `match` for further scientific requirements.
The pool can record the CPU model, architecture, hostname, affinity, CUDA
inventory, Slurm allocation, [library digests, hwloc topology and Spack
environment](pool-observers.md). Missing matching observations disable `content` reuse and
give a `read_only` task a recorded failure without launching its command.
Use [named results and refreshes](pool-reuse.md) to select a calibration
by name or replace an earlier binding with a recorded reason.

Within a submission, concurrent shareable requests use one producer.
A waiting alias occupies no CPU. Each hit retains its own request and
links to the original execution without a new timing.

Each pool freezes verified candidate bindings at preparation. To limit
staged bytes, supply `cache_slots` with the content keys or `name:LABEL`
slots to import. An empty list skips all imported hits. Refresh still pins
the previous head ID. Without a filter, Praxic
includes candidates for the initial commands. For branches discovered at
runtime it also looks for earlier work with the same decision program or
a step named explicitly in `policy.reuse`. Name the reusable step when
changing a decision program if its children should use earlier results.
The worker still compares the complete identity for each actual request.
By default, independent submissions can both execute before either
publishes. The first publication owns the study cache entry. The second
keeps the binding used by its own followers.

To share in-flight work, pass the same `sharing` directory to each
`prepare` call or set that field in the JSON plans. Use a dedicated
directory for one group of concurrent submissions in the same project
and study. All workers must be able to read and write those queues and
the sharing directory while sharing is active. Each accepted hit retains
its producer evidence in the follower queue. The follower can publish after
the producer queue is removed. Preserve each queue until its own publication
succeeds. Use a new sharing directory for the next group. Workers never open
the project database.

For an ordinary `content` miss a worker proposes its token and journal
position before it starts a command. An identical request in another
pool can wait without reserving CPUs and accept the producer's verified
outputs. Named, fresh, refresh and allocation-local requests do not join
this election. A waiting follower [recovers a lost producer](pool-reuse.md#wait-for-a-producer-in-another-submission)
in its original queue. An uncertain non-repeatable outcome blocks a duplicate launch. Publishing
a follower first also imports a checked partial snapshot of its producer.

`failure_mode` defaults to `fail_fast`. After observing a failure workers
stop claiming new work and finish active commands. `continue_on_error`
keeps independent branches eligible and blocks consumers of failed inputs.
An invalid expansion fails its task and cannot seed the cache. If a
declared output grows or shrinks during capture after a successful exit,
the attempt records `output_error` and publishes no outputs.

A dead worker can leave a complete result. Praxic checks that result first.
If unavailable, only a task marked `repeatable` may automatically try again
after an uncertain interruption. Choose this for calculations whose effects
are confined to a private attempt. A partition can cause overlapping
attempts. A unique token fences stale results, but cannot undo external
effects. For a paid submission or other non-repeatable task, check the
external service before any further attempt. The original task stays
`unknown_outcome` and its aliases cannot silently repeat it.

```bash
praxic pool recover "$queue"
praxic pool retry "$queue" TASK --reason "Scheduler audit found no accepted submission"
```

`recover` writes recovery decisions without launching work. A live peer
times heartbeat silence using its own monotonic clock. Renewal and expiry
compete to rename one lease marker per worker. Only ownership changes need
permanent journal entries. Set `lease_seconds`
(default 60) above normal pauses and filesystem latency. A peer checks
each directory once per sweep. Losing sight of the marker restarts the
observation period. A continuously unreadable marker for one lease
reports corruption and leaves the worker's ownership intact. A one-shot
reader retries an inconsistent listing for up to 2.55 seconds and cannot
infer a dead remote worker from clock skew. Use `pool sync` to confirm
ended Slurm jobs.

A retry requires an investigation and no live workers. A `local_to` task
cannot retry after its original allocation ends. If a task lacks compute
or capture budget, it can retry only while the pool is open to lookups
and there is a possible source for that task. Named reuse needs the named
slot with matching output names. Content reuse needs a candidate with
matching fixed inputs and settings, or an active sharing configuration.
The worker checks the full identity after placement and observation.
You can extend the lifetime allocation count separately.

With `fail_fast`, every failure must be eligible for retry before you can
authorize the first one. Investigate and authorize each task separately,
then continue with `local` or `submit`. With `continue_on_error`, independent
failures do not prevent a retry. A refused retry leaves `unknown_outcome`
and the journal intact. Snapshots taken before the retry remain valid.

New plans use version 3. Each authorization records the attempt token you
investigated. A task awaiting its retry is `ready`. If a probe fails, a
lookup misses, the budget blocks launch or the retry is cancelled before
launch, the result remains `unknown_outcome`. Check the retry history and
the last execution before taking further action. A second queue cannot
treat the unsuccessful lookup as permission to repeat the command.

Version 2 receipts retain their original status when inspected, including
older retries that recorded a cancellation without another launch. Check
the attempts in those receipts. A new retry on a reopened version 2
queue records the prior token and follows the new rules. Old queues lack
the index for imported results with variable observations, so a retry
that needs such a result may be refused. For earlier experimental formats
use the revision that produced them.

## Slurm

Prepare on the evidence host. Supply an empty shared directory accessible
at the same path to the submitter and workers. Use a private, trusted Linux
filesystem with coherent reads, atomic hard links within a directory, rename
and durable file and directory sync. Keep the SQLite project on local disk.
The first launch, ledger update or cancellation records its host in
`.controller-host`. Use [that same host](pool-slurm.md#coordinate-launchers)
for subsequent control commands. Workers coordinate claims through hard links. Keep declared executable paths
available on compute nodes. A class can set `installed=True` to use Praxic
installed in its [worker Python](pool-slurm.md#worker-python) on each node.
Otherwise the submitter's package path must also be visible there. The directory can contain sensitive code, arguments,
inputs, outputs and logs.

```bash
praxic --root "$project" --study example --json pool prepare PLAN.json "$queue"
praxic --json pool plan "$queue"
praxic --json pool submit "$queue" --follow --poll-seconds 15
praxic --json pool sync "$queue"
praxic --json pool collect "$queue" --expected expected.json
praxic --root "$project" --json pool publish "$queue"
```

`submit` requests a round of worker jobs with `sbatch`. `--follow` stays on
the submitting host and replenishes workers as capacity opens. Stopping it
leaves active workers running. Run the same command again to resume. Use
one submission host. Cooperating submitters serialize the intent ledger
there. Workers coordinate through a sequence of immutable files. Only a
worker that atomically publishes a claim can start it. Reads never acquire
the submission lock. The simplest manual launch inside an existing allocation
is `praxic pool worker "$queue" --class cpu`.

Set `partitions` to a mapping from class name to partition when needed.
By default each job requests one node, one task, the class CPUs, memory
and GPUs, and walltime rounded up to minutes. Praxic retains the shorter
seconds budget. Set [Slurm class options](pool-slurm.md) for account,
QoS, GPU type, node constraints or exclusive nodes. `max_concurrent`
caps one class within `allocation_limit`, including its queued jobs.
The default `"slurm_memory": "per_node"` requests the total class memory
with `--mem`. On sites requiring `--mem-per-cpu`, set
`"slurm_memory": "per_cpu"`. Praxic divides the total by the class CPU
count and rounds up to whole MiB. The worker still schedules within the
original total. A [multi-node step](pool-multinode.md) always requests
the task's memory per node.

For example, the small DelftBlue trial used `"partitions": {"small":
"compute-p1", "medium": "compute-p2"}` and `"slurm_memory": "per_cpu"`.
Each class used one CPU. Check the current site limits before submitting.
The [trial results](../examples/workflow_evaluation/README.md#native-results)
also cover eight simultaneous workers, a V100S, MPI and a killed worker.

`USR1` asks the worker to drain. `TERM` interrupts running work. Idle
workers may retire after `idle_seconds` (default 60). A later worker sees
all accepted decisions and completed work. Worker diagnostics live under
`logs/` and batch logs under `slurm/`.

A pending or uncertain submission holds its seat. `sync` queries `sacct`
without requesting jobs. If accounting lags, `squeue` can confirm a live
job and `scontrol` can confirm an exit using JSON or plain text while
the controller retains the job. Missing entries never
prove termination. If a submission response was lost, Praxic first tries
to recover the ID by its unique job name. After an independent scheduler
check, `pool reconcile "$queue" NAME --job-id NUMBER --reason TEXT` records
a confirmed ID. Use `--not-submitted` in place of `--job-id NUMBER` only
when the scheduler confirms no job was accepted.

## Operate a queue

Keep the project local. Run launch, accounting and cancellation commands on the host named
in the queue's [controller file](pool-slurm.md#coordinate-launchers).
Use the evidence host for `pool prepare`, `pool publish` and
`pool inspect`. To [save a pool as an experiment](experiments.md#save-a-native-pool),
run `pool save PLAN.json --text TEXT --scope SCOPE` on that host. Use
`pool prepare-saved PLAN_ID DIRECTORY --run-id NAME` to stage the saved
materials for cluster workers. The shared directory contains a frozen plan and a worker
journal. Use `pool plan`, `pool status` and `pool collect --expected FILE`
for read-only checks. Compare the expected task IDs and outputs, inspect
failed and zero-work jobs and retain all attempts. Use `pool sync` explicitly
to refresh Slurm accounting. Use the original revision for experimental
version 1 pool queues. Version 2 records the worker's chosen reservations
and pins the execution defaults in the plan. Investigate `unknown_outcome`
before [retrying](#reuse-and-failures), even if the storage budget
prevented capture of the interrupted command's diagnostics. A retry cannot
restore the private state of a retired `local_to` allocation. In a
`fail_fast` pool, check that every failure can be retried before
authorizing any retries.
Use `science configure PLAN_ID --settings pool.json` to retarget a saved
pool. Both `pool submit` and an explicit `slurm` option in
[reproduction](experiments.md#save-a-native-pool) can request Slurm jobs.
Use `pool publish DIRECTORY --partial`
for a snapshot of successful branches. Keep failed attempts' captures in
the handoff too. Offline inspection replays the whole journal. If an
older partial snapshot lacks those references, republish from its queue.
A `grant_timeout` means a shortened reservation expired before a usable
extension arrived. Check the attempt and its repeatability before retrying.
A decision cut short by worker walltime can retry without repeating its
successful command. A decision that uses its full `expand_timeout` fails.
Use `pool extend DIRECTORY
--max-allocations N --reason TEXT` before resuming an exhausted allocation
budget. Use `pool cancel DIRECTORY --reason TEXT` to stop new claims and
drain workers, adding `--force` to interrupt running commands.

## Publish and verify

While the study runs, use `praxic --root "$project" pool publish "$queue"
--partial` or `pool.publish(store, partial=True)`. The snapshot has its
own ID, `status="partial"` and `complete=false`. Its `nodes` include only
successful branches, including any required decision. The journal and
job report preserve what was running at that point. The archive retains
all captured outputs and streams needed to verify that journal, including
those of failed attempts. You can inspect these outputs immediately. Later snapshots and the final run share
unchanged records and leave the earlier inventory intact.

`publish` requires a settled workflow, no live workers and no unresolved
Slurm jobs. It checks outputs, decisions, attempts and placements before
committing the evidence records in one local transaction. A publication
error can be retried without executing the workflow. Preserve the queue until
publication succeeds. The returned `id` identifies a `manager_run`. Its
`nodes` contain artifact and attempt IDs. Use `praxic --root "$project" read
ARTIFACT_ID` for bytes or select a successful output with
[`run.file`](agents.md#get-data). A [comparison](comparison-table.md)
rechecks the actual producer and never counts a hit as a new repetition.

`pool inspect` reconstructs the recorded graph using only the local store.
It checks resource accounting, claim ownership, timings, file hashes, cache
links and Slurm totals. It never imports or evaluates the decision code.
A receipt describes what was accepted. An independent expected inventory
is still needed to detect omitted scientific work. For a transferred project,
also use an [independently supplied snapshot pin](agents.md#check-a-finding).
