# Decisions about the workflow manager

Decisions that affect more than the workflow manager are in the
[project log](../../docs/decisions.md). The numbers are shared.

## R6. A new, smaller workflow manager (2026-12-25)

The old pool had about 8,000 lines, most of them for receipts and an event
journal that could be replayed as evidence. We kept shared workers, placement on
cores, memory and GPUs, several nodes, Slurm, time limits and recovery from lost
workers. Files with atomic creation replace the journal.

We dropped tasks created during a run, NUMA placement, larger memory after a kill,
budgets and shared work between studies. The first is the one we expect to need
again. See [what does not work yet](../../docs/limitations.md).

## R8. Kept from the old log (2026-12-25)

- **Coordination through files** (D34). Nodes of a cluster often share only a
  filesystem, and SQLite locks are unreliable on network filesystems.

## R20. Event-driven worker wakeup, program digest cache and core rotation (2026-12-27)

Workers used to poll child processes and the main loop with fixed sleeps, hash
every program binary again on each batch, and always pin single-core commands to
the lowest available CPU. Now `_wait` uses Linux `pidfd_open` with `select.poll`
and a non-blocking stop pipe (falling back to `wait4` polling if unavailable),
the main loop sleeps on a condition event woken by completed futures,
`_program_digest` caches stat-stamped digests of files older than two seconds,
and each worker rotates its core list by its PID and core count so concurrent
workers do not fight over core 0.

We rejected `select.select` because it breaks past file descriptor 1023, and we
kept `halt()` free of `Event.set()` so signal handlers cannot deadlock on the
event lock. Look at this again if workers move to a different platform or need
explicit NUMA placement.

## R22. Ask Slurm for tasks and memory per CPU (2026-12-27)

DelftBlue rejected jobs without a task count and rejected memory per node.
Request one task per node, with the worker's cores per task. Divide the node
budget by those cores, rounding up for Slurm only. When nobody sets a budget,
use 2048 MiB per CPU, the amount used for the first CUDA probe. Keeping the
study in MiB per node lets the same commands run locally. Reconsider the default
if it prevents work at another site. A site can supply a raw memory option
when no command reserves memory.

The worker and Slurm both count cores per rank and memory per node. Counting
only one rank on the worker let two ranks start in a single CPU slot.

## R31. Save the job name before requesting an allocation (2026-12-27)

An interrupted submitter could lose the job ID and delete a worker's
published result. Save each request before calling Slurm. Recover its ID by
exact job name from the queue or accounting. A missing reply or an empty
queue alone cannot prove rejection. Keep uncertain batches until resolved
and check the queue for all selected batches before archiving any. Revisit
if Slurm provides a request identifier with a definitive outcome.

### Compare the name with every job number (2026-12-31)

Slurm uses numbers again, for example after its database was reset. A record
`48|office|RUNNING` made Praxic cancel job 48, and `48|office|COMPLETED` released the
work without a warning. Now a record from the queue or accounting counts only if
its name is exactly the one Praxic gave. A shortened name, a name for another
slot, an empty one, or two records that disagree are no match. We ask `sacct` for full names,
and array elements keep the name while steps are not asked for, so no rule for suffixes is needed.

The rule is in `machines.Queue` for all adapters. A number counts as ours only while
every name that the machine gives for it is ours. After another name it stays disputed, also in later commands: it cannot end the
job or have it cancelled, but a worker's own report that it ended still counts. The number is
trusted again once the queue answers successfully and Slurm lists it with only
our name. Accounting alone can show a completed job while another job runs under
its number. An answer without the number or without a name does not settle it.
A renamed job looks the same, so the report gives both names.

At first the dispute lasted for one look. Then an outage made `cancel` stop job 48 by number,
right after `collect` had seen that it was `office`. Within one command, the search for a lost
number could contradict an earlier answer that had already been acted on. So all
queries come before the first decision. Save disputes with the outcomes of every
pool polled before reporting an error in any one of them. Otherwise the next
`cancel` could stop a job whose other name we already saw. Keep those outcomes
in `jobs.json` when setting a pool aside so a restored pool remembers them too.
Keep the other name by job ID, including on machines with nonnumeric tickets.
A preliminary poll can add a dispute in the records without the claim. It cannot
clear one. After a conflict ask again under the claim, even if a different
collector has since cleared the dispute. Reconcile the list of tickets before
updating the worker receipt. Recheck disputes just before cancellation.
After a failed Slurm cluster lookup, a worker checking suppliers waits one
lease before trying again. Otherwise a ten-second timeout for each look
can keep it from running independent steps. Submission, collection and
cancellation ask independently. If both the first lookup and the first
job receipt lack a cluster name, ask again before saving the job number.
A brief outage could otherwise make another cluster's jobs look like ours.
Reject duplicate receipts among active pools on the same machine. A Slurm number
that never had another name can still be cancelled while nothing answers.

"Is it ours?" and "is something active?" are separate questions. Whatever is active under one
of our numbers or names forbids `--confirm-ended`, whoever it belongs to. Every look at Slurm during
the confirmation checks that, because a job can appear between two looks. Accounting can lag, so what it
calls active counts here only if the queue does not answer. A number of which only some array
elements have our name is disputed as a whole, because Praxic submits no arrays.
A queue line without any name still counts as ours if the number was never disputed.
Revisit if Slurm supplies an identifier that survives renaming.

## R34. Pin the worker and its batch format (2026-12-27)

A checkout in the submitting directory could take precedence over the
requested worker and silently ignore template settings. Pin the installation
and use Python's safe path option. A worker refuses a batch format it does not
know, so raise the format with every new setting. A second check of what each
worker had supplied was removed on 2026-12-29, because the format already
rules that out. Revisit if workers of several versions should share a batch.

## R35. Identify local workers by PID and start time (2026-12-27)

A PID can outlive its process while a parent waits to reap it, or be
reassigned. Check the process state and start time in Linux procfs before
reserving work for it. Signal zero accepted both cases. Revisit for hosts
without procfs or with different PID namespaces for clients of one study.

## R36. Request workers as individual jobs (2026-12-27)

Raw array flags could make a live task disappear from collection because
the queue listed only its element ID. Reject those flags. `SBATCH_ARRAY_INX`
can still create one, so elements keep a batch live. Use `--jobs` until a study needs enough
workers to justify tracking individual array tasks through recovery.

## R40. Explain how to revise a refused request (2026-12-28)

Three agents exceeded a partition's memory limit. Two tried to replace
the operation and ran into an existing producer. Show the rounded MiB
per CPU, how to revise the same template and how to inspect its resources.
Keep the submitted amounts with the job name so a later edit cannot change
the advice in the final report. A recovered job ID rules out that advice.

Accept known refusals only on a positive exit code with empty
stdout. Ignore site notices and lines marked as warnings or information.
Require at least one refusal. Every other `sbatch:` line must also be a
known refusal or its accompanying detail. Looking only at `error:` lines
missed a fatal timeout or a report that Slurm had accepted the job, and
a simulated retry queued the same work twice.
Keep unexpected stdout for inspection even on exit zero and recover the
ID by name as in R31. Revisit when Slurm can reliably identify other
refusals. See [Deferred](../../docs/decisions.md#deferred).

### Keep the controller's reason (2026-12-30)

A memory rejection required manual recovery and the archive lost the
diagnostic. Recognize the recorded Slurm reasons for memory, partition
and time limits. Keep the reply in the report even when acceptance is
uncertain. The common submission failure prefix also covers lost connections.
Match [Slurm's request diagnostics](https://github.com/SchedMD/slurm/blob/master/src/common/slurm_errno.c)
by field and form. A rejected QoS, licence or reservation ends the
request. An invalid job ID or response may follow acceptance. Keep the
reservation on conflicting diagnostics, job receipts or a worker claim.
Only give memory advice for a memory diagnostic. Revisit when Slurm
returns a structured rejection reason.

## R42. One owner for the life of a batch (2026-12-29)

Reserving operations, recovering submissions, archiving and repeating unread
failures had grown to about 200 lines inside `Study`, between planning and
Lean. `batches.py` now owns them. It gets a function that imports one batch, so
it needs no knowledge of the graph, and `Study` needs none of the batch
directories. We rejected giving the workers access to the database (R8).
The contract covers submission and collection too since R43.

## R43. The contract is about the workflow manager (2026-12-29)

The module and its contract were called workers, after one part inside. The
contract said how that part behaves and not what the module lets you do. The
researcher expected to read where work runs, what goes in and what is possible.
The module is now `praxic.workflow`. Its contract starts with the supported
systems, then the input and the abilities, and covers a batch from submission
to report. A worker stays the name of the process that takes operations.

The contract states only what to expect. What has been tested where and what is
missing is in [what does not work yet](../../docs/limitations.md).
So it can promise something before we build it.

We rejected keeping two contracts, one for workers and one for batches, because
no other module uses a worker alone. An import of `praxic.workers` no longer
works. Jobs already queued from a checkout still ask for it, so let them finish
before updating that checkout.

## R44. Operations can be added while others run (2026-12-29)

An agent looks at a result and decides what to compute next, such as refining
a mesh until the error is small. Each round used to need a new Slurm submission
that waited in the queue again. The contract now promises that running jobs pick up
new operations. See R49 for the implementation. A program that adds operations
itself is a further step, because a trace must then show what chose them.


## R46. Poll while Slurm is answering (2026-12-29)

Holding the study lock during submission blocked unrelated clients. Publish
the reservation under that lock and hold a separate lock on the manifest
until submission ends. This lets others import early results without trying
to recover an ID that the submitter is still saving. Named commands limit
automatic collection to their upstream work. An unrelated failure stays
unread. Checking every batch on each command made one failure stop a study.
Revisit locking if scheduler polls themselves cause long waits.

## R47. Check missing results before releasing work (2026-12-29)

A [cached directory lookup](https://man7.org/linux/man-pages/man5/nfs.5.html)
can miss a remote publication. After the jobs end, probe missing names with
exclusive directory creation. A worker file wins even if a listing missed it.
Waiting a fixed interval cannot establish absence, and a departing worker's
inventory would miss abrupt deaths. Revisit if many unfinished operations
make final collection expensive. This has only been simulated locally.

Format 3 also moves unread notices out of the archives. Looking through
5,000 old directories cost about 22 ms per local poll. A separate marker
directory costs under 1 ms in the same test. Only a marker with a matching
archive counts, so either side of the final rename is recoverable. Finish
older batches and deliver pending notices before switching versions.

### Polling and recovery after the lifecycle review (2026-12-29)

An absent job can stay active in accounting indefinitely. Keep the
reservation by default, but let a researcher who verified the job ended
override accounting with `--confirm-ended`. Never override a live queue
entry. Waiting for accounting forever blocked every retry.

Keep the study lock through queue inspection and recovery for now. Moving
only the scheduler call outside it would let other clients finish a batch
or change which job IDs it owns before the reply arrives. Revisit with
a way to recheck the selected batches if slow polls cause frequent retries.

Treat a damaged publication as a failure and keep its bytes in history.
Requiring a repair before archival left a batch permanently reserved
without a backup. Reconsider if workers gain a recovery source for damaged
results.

## R48. Keep evidence and bound recovery across worker exits (2026-12-29)

Successful local batches used to discard logs. Keep the same archive locally
as on Slurm and record return code, timing, log path and available usage for
every command that returns, including one whose output cannot be saved.
Finish and collect format 2 batches with the old version. Only vanished
workers count towards the three losses. Ordinary walltime expiry and
preemption release work cleanly and the number of submitted jobs bounds
these retries. Wait a lease before replacing unreadable claims or heartbeats.

A spare used to leave after two minutes, before a long command needed it.
Keep spares until the batch or allocation ends. A separate runner watches
for worker death so a local retry can wait for cleanup. Killing just the
leader left shell children and MPI ranks running. Signal the MPI launcher
first and give it up to three seconds to stop its ranks. Local workers reserve
GPU identifiers per user with Linux abstract sockets across studies.
CPU locks stalled unrelated workers when other cores were free. Leave CPU
sharing to affinity and Slurm. Revisit if detached processes need isolation.

A runner killed while announcing its command left a process behind in
four of twenty probes. Hold execution until the worker can identify the
group, and let either side clean up when its peer dies. A lost runner
interrupts work. Publishing command failures in that case made one lost
process fail every operation still waiting. Successful execution details
stay in the graph and archive because repeating them on every poll made
a thousand-command response hundreds of kilobytes long.

Checking every ready command on each completion cost 1,275 checks for 50
commands sharing one slot. Group identical requests and skip a group when
its first request cannot fit. Keep the disk flush for results and omit it
for claims, which only coordinate live workers. Revisit if the cost of
retaining idle workers or waiting behind small commands becomes significant.

### Label progress sampled during a scan (2026-12-30)

A slow poll showed 38 running operations on 16 cores. Execution records
showed a peak of 16. List claims for the whole pool before reading
results so the next start on a core cannot enter the count during that
read. Mark live status as sampled. Locking out workers for the scan
would stall execution and still leave remote visibility delays. Revisit
if a caller needs exact utilization before results are available.

### Job signals and shared GPUs after review (2026-12-29)

Commands trapping TERM can exit normally with an error or missing output.
Once the worker is stopping, hand those back as interrupted. Still publish
a complete success. Guessing from exit codes alone failed in both cases.
Under load the command sometimes exited before Python handled the signal.
Give failures 100 ms in the scheduler so other work can use the resources.
Revisit if Slurm supplies an earlier reliable notice for every preemption.

Cleanup must preserve the outcome. Restore access only to real directories
because temporary directory cleanup could change permissions on a hard link
to an outside file. After runner loss, remember local group members before
signalling an MPI launcher that may exit before its children.

Waiting for a GPU after claiming work held a core and stopped independent
CPU work. Try the reservation first, release partial sets and pass the
sockets to the runner. Revisit if competing studies need a fair queue.

## R49. Share workers across immutable batches (2026-12-29)

Give each addition a batch under the original one. A scheduling trial
showed that the queues can share one worker's free resources, runner and
heartbeat. Keep their directories together until the jobs end. Moving
one out early would race workers still reading claims or writing logs.
One rename archives the whole pool. Waiting for the entire batch to
finish blocked corrections to a single case behind the slowest sibling.
Release each operation after its import and skip it on future polls.
Keep the cumulative report so those polls cannot rebind the old run.
Track failure delivery separately. An interrupted collector owes the next
caller a notice, but an old reported failure must not block a correction.
Use the planner after collection. A permanent failed-parent list rejected
even a parent restored to known good inputs.

Keep a second copy of the operation names so a damaged entry need not
stop independent work. Compare bytes when a copied entry no longer
shares an inode with its manifest. Revisit this extra file if filesystem
cost becomes significant. Rotate the first queue served after dispatch.
Always starting with the original batch delayed an addition behind 40
commands. Revisit with mixed sizes if large requests still wait too long.

Editing one manifest in place would also mix command indices and reuse
the same run origin for successive attempts.

An addition and a voluntary exit compete for the same numbered hard link.
A last look for new work could miss a concurrent writer or a cached file.
All workers have the same size, so the first to see the pool done after
its wait can close it for everyone. Revisit departure when sizes differ.
A worker crash or time limit can still leave unfinished work. Keep the
first published result and report every gap. Revisit attempt fencing if
commands need protection against overlapping retries after a lost lease.

The study lock orders clients. A staged manifest survives a lost reply.
Use the planner and existing reservations to recognize a repeat. Request
keys and receipts would add another lifetime to manage. A new measurement
after collection needs an explicit fresh request or changed inputs. A child
can be added before its parent finishes since
[R68](../../docs/decisions.md#r68-work-waits-for-a-data-item-not-for-one-attempt-2026-12-30).
Revisit if workflows need to grow without a client.

Default to zero idle seconds to avoid charging unattended studies for
waiting. Anyone who can write the study can add work or close a pool.
Praxic has no separate user identities. The researcher confirmed these
defaults on 2026-12-29 and chose to leave dynamic expansion and optional
logs planned for now. Revisit after interactive use. Optional logs were dropped
on 2026-12-30, see [R59](../../docs/decisions.md#r59-promises-that-span-modules-belong-to-the-project-2026-12-30).

## R50. Order individual job departures with additions (2026-12-29)

Use a list of job descriptions, repeated options on the CLI. Keep
automatic sizing for the single description written as ordinary options.
A GPU default inferred from the largest command would turn an explicit
CPU job into another GPU job. Check each whole command against individual
jobs before submission and again for additions. Keep the existing rule
that spare nodes are allowed. A time limit is a ceiling, so comparing it
to the minutes left could reject a command that finishes in seconds.

Write all capacities in submission order before the first request. Reuse
the existing one-at-a-time recovery by job name. Stop on the first error.
Continuing past a missing reply would need a way to leave holes in the ID
list. Format 6 keeps previous workers from interpreting a departure as a
batch or failing commands for other jobs. Finish active older pools with
the version that started them. Named archive reads still use saved reports.

With zero idle time a mixed pool records each job departure in the next
entry. Closing for everyone lost a GPU-only addition while the GPU job
was still pending. Checking once before leaving also races a simultaneous
addition. If departure wins, reject the competing addition so its retry
checks capacity again. Keep capable spares, even behind an unfinished
parent, until its work finishes or loses its suppliers. A finite wait
cannot tell a slow partition from a lost job. Use worker exits, refusals
and the collector's queue and accounting checks. Before abandoning a
branch, check reuse and probe for a publication hidden by a stale listing.

### After independent review (2026-12-29)

Keep GPU jobs for pending solves even if waiting costs the allocation.
At zero idle time yield them when CPU workers cover all remaining work.
A lost CPU job can then require resubmission. Filling every free core
with meshes starved ready solves. In mixed pools give GPU requests
priority only over CPU work another live kind can take. Holding back
short commands on a lone worker left cores idle behind an eight-second
command. Keep this GPU preference specific to mixed pools.
Revisit if small GPU requests starve larger ones.

A final heartbeat can precede a requeue. Prefer live registrations and
use occasional read-only queue checks after three leases without progress.
A fixed start timeout would abandon jobs pending for hours. Asking the
login client alone left allocations waiting until walltime after a crash.
New jobs no longer restart, see "Start each Slurm worker once" below.
With [R68](../../docs/decisions.md#r68-work-waits-for-a-data-item-not-for-one-attempt-2026-12-30)
workers now poll as soon as a supplier falls silent, then less often.

### Require evidence for each planned worker (2026-12-30)

A delayed job list let a collector archive a live pool and report success.
Publish all capacities before the manifest, then judge each slot against
that fixed list. Use the same decision for progress, admission, controls,
waiting workers and final collection. A worker exit, verified process
exit, terminal Slurm record, definite refusal or explicit confirmation
can establish an end. A live queue entry or process takes precedence.
Only archive when every slot ended. Missing records keep work reserved.

Retire the ten-minute cutoff. A replacement can queue longer under the
same job ID. Silence can trigger a scheduler poll but cannot prove death.
Keep named confirmation for lost records. Revisit if Slurm supplies an
identity for each restart that workers and collectors can both verify.

An accounting reply of RUNNING was displayed but lost to a previous
sign-off when the new worker was invisible. Give every nonterminal
accounting state a veto on archival. Accounting can lag, so keep named
confirmation for stale records and do not admit work on this evidence
alone. Revisit if accounting can establish current availability.

### Accept confirmation without Slurm (2026-12-30)

The researcher feared one lost message could leave a study stuck forever.
Explicit confirmation needed an answer from `squeue`, so a study copied to a
laptop or an account without cluster access could never release its pool.
Accept the confirmation, warn that the queue was not checked and keep that
warning in the report. Active accounting still refuses when the queue is
silent, because it is then the only sign of a live job. So does a heartbeat
less than a minute old. A reviewer showed that a user could go in circles when
one of two jobs was unknown: `cancel` asked for confirmation, which the other job
refused. Cancelling and closing only ever stop work, so they always go ahead.
Damaged pools are set aside rather than repaired. That has its own option,
because a file that is only hidden for a moment must not cost finished
results. We rejected releasing pools after a timeout, since a job can wait in
the queue for days. Revisit if someone releases a live pool this way.

### Start each Slurm worker once (2026-12-30)

An old sign-off and an invisible replacement look exactly like a finished
job when Slurm is silent. Request [`--no-requeue`](https://slurm.schedmd.com/sbatch.html#OPT_no-requeue)
and refuse conflicting extra flags. Claim each slot with `os.mkdir` before
worker registration. A shell utility reported success to concurrent
starters. A direct call elected one winner in local races and across two
cluster nodes. A job that claimed its slot lost its only start when
the manifest or worker directory appeared late. Give the claim,
metadata reads and first heartbeat one five-second wait within
walltime. Never repeat a successful claim or retry after work starts.
Only an existing claim means a replay. Multiple registrations invalidate
the allocation evidence even if the commands succeeded.
Batch format 7 marks this guarantee, so nothing supports restartable jobs.

On a [preempting partition](https://slurm.schedmd.com/preempt.html)
REQUEUE can now cancel the job. Suspension and resumption still work.
Other workers can take over, and resubmitting unfinished targets preserves
completed results. Revisit if losing the allocation's place after a node
failure or preemption outweighs the cost of tracking each restart.

### Keep requested idle time for the whole pool (2026-12-29)

The researcher chose to keep the worker-pool promise. Timing each job
separately could release GPUs during a long CPU step before the next
addition. Keep all workers for a positive wait and start it after all
accepted work finishes. Use zero to save GPU time. Revisit only if
researchers need different waits by job kind.

### Give long operations an early start (2026-12-30)

Three large controls named first waited behind smaller commands in the
first resource group declared. Within each pass try ready groups by
decreasing time limit, nodes, GPUs, cores and memory. Break ties by the
earliest requested target that needs the command. Keep batch rotation
and fill gaps with smaller work. No new priority setting or wait for
space. In an eight-core replay all three started in the first wave
instead of the fourth. Limits are only estimates. Revisit if loose
defaults delay measured long work or additions starve.

### Let additions use idle cores (2026-12-30)

Reserving cores for a waiting command helped a stream of CPU additions.
It missed a CPU command behind a GPU pass and left three short additions
unfinished at walltime. Restore the same fit rule for every ready batch.
Time limits alone cannot predict when space will become available.
Revisit fairness if separate pools for wide requests prove too costly.

## R57. Keep the state of pools in the study database (2026-12-30)

What clients knew about pools was spread over nine files and a folder of markers,
each written by its own rules and repaired by its own code. A reviewer found that
a lost or damaged one could block every other operation, and that two pools could
claim the same one. The user approved moving this state into `study.db` before we
build `add-dependent-work` and `one-writer`, which both need it. Both are now
broader [project promises](../../docs/decisions.md#r59-promises-that-span-modules-belong-to-the-project-2026-12-30).

Clients now keep the pools, their batches, reserved operations, Slurm requests, delivered
problems and last failures in tables. Workers still never open the database. They
read the manifest, the entries and `jobs.json`, which a client writes to tell
them about the jobs of their pool.

- An operation has one row while a batch holds it, so two batches cannot hold the same one.
- A result, the failures and the released operations change in one transaction. An
  interrupted collection leaves nothing half done.
- Praxic knows what a damaged or missing pool holds, so only that work has to wait.
- Each request is saved before its `sbatch` call. After a crash, a slot without a request
  was certainly never submitted, and needs no confirmation.
- A local run names its owner in the manifest and in the database. The separate launcher file is gone.
- **An interrupted submission can leave the last reply only in `jobs.json`** (31 December 2026).
  Keep the longer matching list of job IDs and every cluster named before clearing the submitter,
  polling or cancelling. Trusting only the database let a later cancel forget a job on a second
  cluster. An `ended` file also tells other processes that this launcher has stopped submitting,
  even if Python is still running. Revisit this if workers ever read the records themselves.

We rejected copying the manifests and results into the database, because the workers
need them as files anyway and a second copy could disagree. We also rejected reading pools of
batch format 7. Finish them with the version that submitted them. Failures from
before the change stay in the reports, but `check` shows them again only after a
new attempt.

A poll that imports something now changes the database, so other open clients
read the graph again. Look at this again if that becomes slow in large studies.

## R60. Fewer workflow promises, and pools are one method (2026-12-30)

The user wanted fewer promises that say more about what an agent can do and less
about how. They approved merging these:

- `contained-failure` into `dependency-order`.
- `add-while-running` and `mixed-worker-sizes` into `worker-pool`.
- `run-logs` and `results-and-status` into `inspect-runs`.
- `cancel-and-preserve` and `worker-failover` into `finished-work-survives`.
- `proven-end` into `queued-once`.
- `parallel-within-resources` and `concurrent-batches` into `parallel-work`.

`worker-pool` stays named as one method, because another way of running work may
be added later. The other promises should hold for any method.

These are now decisions that an agent may change. The behavior is the same:

- A pool stays open for the idle time you chose, zero by default, and then closes
  for all workers.
- An operation whose workers keep vanishing is reported as failed after three losses.
- If a silent worker was still alive, an operation may run twice, but only one
  result counts.
- Confirming the end works without Slurm, unless Praxic sees a worker still running.

We rejected replacing the promises with a few broad ones, because nobody could
check them. Look at this again when a second method of running work is added.
