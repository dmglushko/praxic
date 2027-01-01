# Architecture

What the [graph](../praxic/graph/promises.md) and the [workflow manager](../praxic/workflow/promises.md)
promise to the other modules lives next to their code, along with their goals
([graph](../praxic/graph/goal.md), [workflow](../praxic/workflow/goal.md)).

| Module | Role |
| --- | --- |
| [`graph/`](../praxic/graph/architecture.md) | What was declared, what happened, and what depends on what |
| `study.py` | Templates, judgments, planning, reuse and import of results |
| `history.py` | Command attempts, their names and which files can be dropped |
| `parts.py` | Copies records between studies: a part as its own study, and imports |
| `sweep.py` | The operations of a template as rows with optional JSON fields |
| `choices.py` | Turns the contents of a decision into declared steps |
| `twins.py` | Recognizes commands that would do the same work under different names |
| `unattended.py` | Keeps a study going on its machine until no decision asks for more |
| `workflow/engine.py` | Workers, and the files of a batch |
| `workflow/runner.py` | Launch commands and stop them if their worker dies |
| `workflow/batches.py` | The life of a batch: reservation, collection, archive and reports |
| `workflow/supplies.py` | What a batch gets from operations that another batch computes |
| `workflow/state.py` | What clients know about pools, in the records of the study |
| `workflow/pools.py` | Decides whether each planned worker is alive, ended or unknown |
| `workflow/failures.py` | Last collected failures and where their logs are |
| `workflow/submission.py` | Sizes slots, writes launch scripts and records each request before submitting |
| `workflow/machines.py` | Loads installed adapters and represents what the machine reported |
| `workflow/adapter_process.py` | Runs each installed adapter call with a time limit and a private reply channel |
| `workflow/slurm.py`, `workflow/delftblue.py` | Slurm commands and the default site's resource and refusal rules |
| `lean.py`, `Inspect.lean` | Results into Lean, theorems into the graph |
| `machine.py` | Which machine and process this is, and what it can know about another |
| `store.py` | Copies of bytes, named by SHA-256 |
| `view.py`, `view.html` | The graph as a page |
| `cli.py`, `text.py` | One command per method, and its short text |
| `guide.md` | The guide, which `praxic guide` prints |

## How a study goes through the parts

1. `study.py` puts what the researcher declares into the graph.
2. `Study._plan` asks the graph what is up to date and finds what must run.
3. `engine.py` runs these commands as a batch, here or on allocations requested through a machine adapter.
4. `batches.py` decides which batches to collect, and has `study.py` import the
   results of each into the graph, which then points to them.
5. `cli.py` and `view.py` show what the graph says. `lean.py` uses it in proofs, and
   puts the theorems into the graph.

The graph runs nothing, and workers never open the records. `study.py`
connects the two. They share the stored copies in `store.py`, and the way an input
of a run is written, `exact` in `graph/records.py`.

## What a command is about

Every command that takes several data asks `Graph._aim` first. It returns the data that
were named or that a condition matches, and those left out because a tag hides them.
`_mention` is the only place that accounts for hidden data. It gets this choice and what the
command showed or touched, and counts the rest as left out. An action asks `_aim` with
`acting=True`, so that it never takes hidden data only because a view would show them.
A new view or action needs both, and gets
`--select` and `--include-hidden` in `cli.py` from the shared `choose` arguments. The words for
states are `Study.WORDS`. A new state or outcome joins them, and then no tag can have that name.

`_Request` keeps the first state words of each item for one call of `run`, `submit`
or `add`, even for items whose tags do not yet match. Each reservation checks
the whole condition again with those states and current names and tags, including
hidden matches. A retry keeps committed reuse and choices, but only the successful
reservation tells us what waits. `follow` chooses once when it starts so that
the targets identify its pools. Without names or a condition the commands look
at the whole graph again.

## Planning and reuse

`Study._plan` goes through the graph from the inputs down. It gives each output
the digest from its present run, from another run that fits, or none. Then it
walks back from the goals to find what must run. An operation that must run for
one output will replace all of them, so the pass repeats until that is stable.

A claim made for a program that this same plan would change does not count during
planning, nor in the batch.

An earlier run fits if recipe and inputs agree, apart from ignored inputs. An
exact match wins over one that needs a claim. Digests are of contents, so two
different histories with equal bytes can share a run. The data stay separate.

Before reserving work, check the source digests again even if the records did not change.
If either changed, compare goals, available results, reuse and commands with a new plan.
Any reuse the first plan found has already been recorded, so a new binding means another
attempt is needed. A call gets at most ten attempts, including the first look without a claim.

Some inputs only appear during a batch. The batch therefore carries earlier
results that may fit, and a worker reuses one instead of running a command.

## Results that choose the next steps

A decision is the output of an ordinary command whose template says `chooses`.
Its contents are a JSON list of steps. `Study._import` binds the decision to
its run and `choices.follow` declares the steps, both in one transaction, so a crash
leaves either neither or both. A decision that is reused without running goes
through the same function while planning. If any step cannot be declared, none is, and the
decision keeps the error. How the graph judges the steps is on
[its page](../praxic/graph/architecture.md#decisions).

`_plan` holds back a step while its decision still has to run, because nobody
knows yet whether it will be wanted. Such steps are `undecided` in the plan. If the
decision was withdrawn or rests on something withdrawn, they do not run either.
A step that repeats its earlier declaration keeps its run, so only the decision
runs again.

Someone has to plan again after each decision, and workers cannot:

- `Study.run` repeats plan, run and import until no decision adds work. Each round is
  a pool of its own.
- `unattended.Follower` does it through the selected machine adapter. Each look takes the claim,
  collects the pools that work on its targets, plans, and adds what is ready
  to its own open pool or reserves a new one. It releases the claim before submission. What failed is not tried again
  under the same recipe, inputs and limits. A command that was running when
  its job ended gets three allocations from one process.

### Which command failed and what still needs it

A command can run for several steps. Its recipe and the inputs it actually
received identify the work. A step can accept that work if its own rules
allow every difference in inputs. This goes one way. A step that ignores a
tag can use a strict step's result, but cannot speak for what the strict
step would run.

- The command gets the largest requested memory and time. Its failure counts
  under each request that shared it. Each participating step remembers the
  same recipe and actual inputs under its own limits until another attempt
  replaces that record or the step is removed. Changing or removing one
  step leaves the other step's record intact. Swapping inputs between steps
  with the same recipe and limits repeats known work. Lost allocations
  count the same requests.
- A failure mark on a result has a stricter test. The step must still have
  the declaration, inputs and result binding it had at submission. Reuse
  can clear the mark while the command remains known to have failed.
- `Study._new_work` holds back steps that can use work in progress or would
  repeat failed work under the same limits. After a cancellation, compare
  only the commands the next plan would launch with what the pool left undone.
- `Study._conclude` checks the final graph. Named results and the steps they
  chose must be current and readable. Without names, unfinished claims and
  withdrawals still show in the report, but success asks whether all work
  that can run is done. Leave out steps nobody chose. When work remains,
  plan without excluding failures to find even deleted inputs that need
  restoring. For each blocked step, `follow` reports the command that failed
  even if it belongs to another branch.

Making deleted contents again is work like any other. If that is not possible now, because the
command failed or fits no job, `_plan` holds up what would read them (`gone`), while everything that
only needs the digest stays as it is.

A follower recognizes its own pools by their targets in `pool.follower` and the
adapter identity in `pool.machine`. It adds to and closes only these pools.
It also watches other pools that hold work it needs, including equal work
under another name. It reads their final reports from the archive if necessary.
When a reserved step waits for another batch, its open waits tell the planner
which inputs may need a correction. The usual redirect can deliver a new result
without submitting the waiting step again.

If the adapter reports a refusal (`machines.Rejected`), the follower stops
unless a limit may pass. It also stops if the jobs accepted before such a limit
cannot run the steps. Otherwise a failed submission may have left a job in the
queue. The follower checks the machine before submitting, so it can usually
wait out an outage without reserving any work. After an uncertain reply the pool
keeps its operations and each look checks for the job. The same checks for
disputed job numbers apply here as in `collect`. If only pools of unknown
state remain for ten minutes, a person has to decide.

## The workflow manager

Each directory under `.praxic/batches` is a pool and its first batch.
A batch holds the commands and one file per claim and result. Workers
create these files with a hard link, which is atomic and also works on
network filesystems. They never open the database.

### Waiting for another batch

A wait is for one data item, not for an operation. `Study._tasks` leaves out operations that another
batch holds. Where a command needs their data, its input refers to a wait such as `data mesh`, which no
operation can be called. The manifest lists the waits under `awaits` with the pool, batch, command and
output that make the data now. `workflow/supplies.py` answers all questions about them:

- `Makers` says what gives a data item now: a value, the output of a command in some batch, or nothing.
- `Log` says where each wait looks and what it finally got.
- `Suppliers` says whether a command elsewhere has a result, can still get one, or never will.

`Batches` only supplies what the graph and the database say. New waits, redirects and the check
that a batch does what is asked for now all use `Makers`. An input is the same if it has the same
bytes, or if it is the same output of the same command. New work is also refused if it needs something that
`Suppliers` says will not come, or that a cancelled pool has not finished.

**The log.** `supplies/1`, `2` and so on are write-once files in one order. Each
says for some waits either where to look from now on or what the batch finally
got. Clients with the claim write the first kind, workers the second. The first final word on
a wait counts, so all workers use the same value. Whoever adds an entry must have
read all earlier ones, or its number is taken. So the end of an old supplier
can never be held against its correction, not even if a client's cached
listing hides that correction. The final collection probes for the next number as it does
for results. An earlier poll leaves out a result while the entry that it depends on is not visible.

**The judge.** `Suppliers` decides about each command, not about the whole
pool, because a pool can go on for work that waits for us. A command will never get a result if
its pool ended, or if no worker that is left there can run it or something it needs. A worker reads the
files of the other pool twice a second and looks at its workers every five seconds. One that signed off
is done, whatever the machine says, even if it does not answer or the reply to its submission was lost. Only archiving
and releasing the pool still need certainty about the job itself. If a job
gives no sign of life, the worker asks the supplier's machine at once, then after 5, 10, 20 and 40 seconds and
later once per lease. One question covers all silent pools on the same machine with the same
adapter digest. One entry gives up all inputs that are lost. Before a worker gives up, an exclusive probe always makes sure that the result which shows the loss
is really missing, also in an archive. If the probe finds a file, the worker reads it by name, since its
listing may stay old for a while. Clients use the same judge without asking the machine or probing,
because they only show or refuse something and never write a final word.

**Redirects.** After each new batch, and at the end of any other batch change, also one that was refused,
a client compares each open wait with the graph. If the graph has a fitting value, the
wait gets it. Otherwise it follows the data to the batch that makes it now, also if the operation has another
name or port there or was split. Two things limit this. Work that was submitted together with a repeat
carries `fresh` in its waits. Those never take a value that was there before, so if the repeat fails, the work
does too. `fresh` is `itself` if the data was to be made again, and `inputs` if only something above it was. The
latter also accepts a command that found its inputs unchanged and reused its run. And a wait never moves to
something that can only happen after it. If a worker adds an entry at the same time,
the client reads it and tries again. All this is derived from the present state, so the next client makes up for
one that died. The report comes from the logs afterwards. Every input on the way from held work to the new
batch counts, also those that arrived or were given up meanwhile. `feeds` lists the work that uses the new batch for all
that it makes, and `unreached` the work that needs it but lost an input or took it from elsewhere.

The recorded run has the value that was used, so the graph decides whether the result is current. Collection
imports what a batch used before the batch itself, including outputs that
the other batch was not asked for. The result of that supplier must exist, so if a listing hides it, the collector
probes for it. It releases nothing in the other pool.

Only Slurm adapters with `slurm_dependencies` can hold jobs in the queue, and only for
undisputed receipts on that same machine and adapter version. Other waits use the worker's
time limit. The manifest of a Slurm pool says under `after` whether its jobs wait for the end or only for
the start of other pools. `Batches._needs` says what must happen before a command, a wait, or the start or end of
a pool. New work and redirects both search it, so that nothing waits for something that can only happen later.

### Files of a pool

The manifest stores a batch format, separate from the study format. Raise it
with any new setting, so that a worker which would ignore the setting stops. Loading checks the
commands and each wait, so a damaged manifest only holds up its own pool.

A pool's `entries/1`, `entries/2` and so on are write-once hard links.
Each links the manifest of `additions/ATTEMPT/POOL.N`, a departure naming one
Slurm slot, or an empty JSON object that closes admission. Addition
numbers can skip departures. Under the claim, a client stages a complete
batch, reserves its operations in the records and then links the entry. Every
attempt has a directory of its own, which the manifest and the records name. So a client that
was wrongly declared lost cannot touch the addition that took its place. If it
dies before the reservation, its directory stays unused. If it
dies after it, the next client retries the link, or withdraws the batch if a departure
or close won. Recovery accepts equal
bytes after a copy loses hard links. If recovery fails, the pool needs attention.
Other named work and local completion can continue.
A worker can leave voluntarily only against the prefix it processed.
In mixed pools with zero idle time it records its own departure while
other jobs remain. A positive wait starts only once the accepted work
finishes, so the first worker to exhaust that wait closes admission.
The last job can close the pool. Each worker considers the unfinished
commands it could run, including claimed work and descendants. A ready
parent can stall if every capable worker disappears. In that
case the worker checks reuse and probes for a missed result before
discounting descendants. Incompatible commands stay available to peers.
If departure loses, the worker reads the winner, retrying cached misses. Explicit close
ends admission but leaves the queues running. Cancel stops the workers.

Each worker checks the next entry during its ordinary polls. It keeps
a queue for each unfinished batch. The queues share its runner, heartbeat
and free resources. They have separate dependency graphs, reuse tables,
claims, results and logs. A worker resumes after the last batch to
receive resources on the previous pass. A spare starts its idle timer when no queue
still needs it. A deadline or job stop can end that wait at any
point. All directories stay in place until the pool ends.

After choosing reusable commands, pass each named target's position back to
its prerequisites. Stable ordering by earliest target keeps parents before
children. Workers group ready commands by resource request and try longer
limits and larger reservations first within each pass. A full worker skips the
queue, and a request that cannot fit for now lets it skip that entire group.
Completion wakes the scheduler. It polls shared files for other workers,
cancellation and lost claims. Results are flushed to disk before publication.
Claims only need atomic publication. A clean exit releases a claim.
Only workers that disappear count towards the three losses.
Only mixed pools check GPU requests across all batches before CPU work.
Before reserving capacity for a ready GPU command, check reuse and peer
claims. Defer only CPU requests that another registered kind can run.
Local workers still try CPU work during device contention. A GPU job
can retire early only at zero idle time when CPU workers cover all work.
Before taking over, a worker checks again for a published result. A failure
blocks only its descendants.

One runner process per worker starts commands in new sessions. It watches a
pipe that closes if the worker dies, and ends command groups before exiting.
A local takeover waits for that runner too. The runner starts a shell that
waits on a pipe. After sending its PID and start time to the worker, the
runner writes a fixed exec instruction to the pipe. Arguments travel as
separate words and never become shell source. An early runner death closes
the pipe. A later one lets the worker identify and stop the process group.

Linux abstract socket names keep one user's local workers from using the
same GPU identifier at once. Before claiming a command the worker tries
to reserve all its devices. If it cannot, it releases any partial reservation
and checks other work. The runner receives copies of the sockets so the
reservation survives worker death until cleanup. Slurm controls placement
across its jobs. Ranks can run outside the launcher's process group, so
termination goes to the launcher first even when its runner dies.

`run` is one worker in the calling process. `submit` starts workers through
one adapter per pool. The default is Slurm with DelftBlue's task and memory
options. External adapters come from a directory chosen by the caller.
The pool row and manifest identify the machine so cancellation can still
reach it with a damaged manifest and workers can poll without SQLite.
Clients and polling workers check an external file's SHA-256 before executing
its bytes in a fresh process. The script records the adapter directory for
workers and redirects output into the pool's logs. Status and archived reports
need no adapter. The machine, pool and slot are execution facts. They do
not enter a recipe.

`collect` imports results into the database. Importing twice is harmless, and a
late result does not replace one that fits the graph better. A poll reads
one manifest and one listing of results per selected batch. The graph binds
them in one transaction. When two results fit equally well the later graph
record wins, even on a repeated poll of an older batch. Status reads the
same publications and worker claims without importing or querying Slurm.
Both readers list claims across a pool before reading its first result.
This keeps a later start from joining an earlier count during a slow
result scan. Delayed visibility and shared commands still make these
operation counts unsuitable for measuring concurrency.

Clients keep what they know about the pools in the [records of the study](../praxic/graph/architecture.md#changes-from-several-machines),
see `workflow/state.py`:

| Table | What it holds |
| --- | --- |
| `pool` | Its owner or machine and job IDs, the last unclear request, final job states and which problems reached a caller |
| `batch` | The first batch and the additions of a pool, their operations and what was imported so far |
| `reservation` | The one batch that holds an operation |
| `failure` | The last collected failure of an operation |
| `claim` | The one process, on any machine, that may change pools and stored copies now |

A change of the records can be refused as a whole, but moving or deleting a file
cannot be undone. So only the holder of the **claim** does that. The one exception is a new pool. Its folder is
new, so nobody else can touch it, and the change that adds its rows also reserves its operations. If someone
else has them by then, deleted copies, or changed the work, nothing is added and the folder goes.
While a pool is active, no copies are deleted.

What can still change while preparing a pool or an addition?

| What was prepared | What the client checks before acting |
| --- | --- |
| Targets | For `run`, `submit` and `add`, check `--select` before binding reused results and at each reservation. Explicit names and the initial selection of `follow` are the caller's targets. With no targets, use the visible work in the current graph. |
| Source files and stored copies | Check source digests again and reject the plan after any removal. |
| Decisions, repeats, reuse and commands | If inputs or records changed, compare the new goals, choices, runs and prepared commands, including resources, twins and waits. A follower also checks whether another operation now holds equivalent work. |
| Suppliers | Recheck any proposed queue dependency against the supplier, its machine, slots and undisputed tickets. Without a queue dependency, workers can wait themselves. |
| Job requests | The caller's options stay fixed. Reuse a request only for the same folder, size and dependency. A retry gets a new folder. Each call to a user adapter checks its file against the recorded digest. |
| Existing pool | Check capacity under the claim. A worker can still leave, so admission and departure compete for the same slot. |
| Submission | Reserve operations together before submitting. Check the submitter and cancellation marker for each job and check for duplicate tickets when recording a reply. Graph edits after reservation do not change a worker's manifest. |
| Cancellation | Reconcile receipts, check the cluster and poll for job ownership. Check the claim and recorded disputes again before calling the adapter. |

Taking the claim is a change like any other, so one machine gets it. Processes of one machine also wait for each other
[in turn](../praxic/graph/architecture.md#changes-from-several-machines). A holder counts as gone
only if it ran on this machine, in this process namespace, and we can see that it no longer does. Everyone
else needs a person: `take-over` removes the claim, and from then on every change of
the late holder is refused, because its claim is no longer there. It also checks this right
before it moves files. Giving the claim back never fails a call whose work is done. If it stays
behind, the next caller on this machine removes it.

`drop` and `clean` delete in steps, so that a wrong confirmation loses nothing for good:

1. A change marks the claim as `deleting`. Graph edits now wait, so nobody starts to use a copy that is
   about to go. An edit that began before the mark loses the race for its number and starts again.
2. The copies move to `.praxic/aside/CLAIM`. If the filesystem refuses to move an open file
   between folders, it gets the name `.aside-CLAIM-DIGEST` in `blobs` instead. Both renames take
   the public name away in one step.
3. Another change takes the mark away. It can only succeed if the claim is still ours.
4. Only now the copies are deleted, each by its name. If step 3 is refused, they move back. If the process was
   lost, `take-over` moves them back, or else the next holder of the claim. The lost process may wake and move one
   more, so they are brought back one by one, and only an empty folder is removed.
   Restoration first links the public name if it is absent and then removes the private name.
   If Linux forbids a hard link to another user's read-only file, Praxic renames it within
   the folder or writes a private copy there, checks its digest and renames it into place.
   A crash can leave both names. Repeating the restoration is safe. Every client preparing
   pool work checks for private names in both places, even if the claim folder is already gone.

Both changes also make every other process read the records again, so a plan from before does not
count on copies that are gone. Praxic opens the copies that a run needs, because a network filesystem can still list deleted ones.

Most calls about pools first **look** without a claim. A follower takes a claim for each look because it can collect, close or extend several pools. As long as they find nothing to change, that is all, so a poll or
a mistyped name leaves no file behind. The first change that they would make, to records or files, raises
`NeedsClaim`, and they start again with a claim. If they are refused and the study changed as they
looked, they may have seen half of a change, so they also start again. So everything on the way to a file step
must call `still_ours` before it.

Praxic asks `scontrol` for the local Slurm cluster at submission and checks any cluster
in the reply to `sbatch`. If neither gave a name, ask once more before saving the
first job ID. A successful lookup lasts for the process. After a failed lookup
each `Suppliers` waits one lease before asking again. Submission, collection
and cancellation can ask immediately. Where a pool has a recorded cluster, a client
that cannot match it will neither poll nor cancel the jobs. Only a person can confirm that
the jobs ended, and even then a job in the queue with the name of this pool is a veto. If a later job lands on another
cluster, the submission stops and the pool names both, so no machine decides about it alone.

A report counts as delivered only after it was returned or printed and the claim was given back.
If recording that fails, the failures are reported again.

Create the folder of a pool first, then its rows, and only then start a
worker or call Slurm. A folder without rows is harmless. It is only a pool again
if someone names it in `collect`. After a failed start the launcher only cleans up a folder it
created and still recognizes. It deletes the folder only when it knows the pool is unlisted.
Otherwise it marks the launcher `ended`, so another process can collect it even while the
original Python process continues. For Slurm this says only that submission stopped. The rows go away once the report is
archived and all its problems were delivered. A collector
interrupted between the archive rename and that change leaves a named archive, which
the next client recognizes. If a folder is missing without an archive, only the
operations it holds are blocked. Explicit confirmation of the missing pool can release
them after a queue check where available and an exclusive probe of the missing directory.
No result or archive is synthesized. Workers never open the database.

A submitter records its machine, PID and start time before it gives the claim back.
While it waits for Slurm, collectors may import results but cannot recover
IDs or archive that batch. Once that process is gone, any client here can take over.
It writes `jobs.json` first and takes its name out of the records last, as anyone may move the folder after that.
If a cancellation arrived while waiting for the last reply, it keeps its name there while
stopping identified jobs. A later receipt update can fail without preventing that cancellation.
If interrupted between the two, the submitter or the next client saves the longer list of jobs
and its cluster before clearing the submitter. A poll cannot replace the file with a shorter
list or forget a second cluster. Conflicting IDs stop the call.
From another host nobody can tell, so only slots with known jobs count as clear there. A local launcher
publishes the same facts in the manifest and the records,
and takes the claim again to mark the run `ended` and import. If import
fails, the same process can collect again. A runner still cleaning up after a dead
worker keeps the batch active. Collection checks again after up to 250 ms.
An exited process on this host no longer owns its batch, even before its
parent reaps it or after the kernel reuses its PID. A local run on another
machine keeps its own operations until it is archived
or a caller explicitly confirms the pool ended. Host names can repeat, so a machine
is recognized by the boot of its kernel, and a container by its process namespace. An empty listing cannot
establish that a local pool ended.
The modification time of a remote heartbeat informs progress only. It
cannot justify archiving a pool.
Workers never need the claim. The graph, the failures, the cumulative
report and the released operations of a batch change in one transaction.
Twins are released with the command that supplied them.
Later polls skip released names at import and merge their saved outcomes
into the report.
The batch directory name in each run origin distinguishes successive
runs of the same operation.

For submitted work, the manifest holds a capacity per planned job, which fixes the slot count.
Before registering, the worker claims `started-N` with a single `os.mkdir`.
Only an existing marker proves a replay. Conflicting registrations
prevent additions and count as a pool failure even if all outputs exist.
The heartbeat carries the slot, so a job can start
before its ID arrives. A fit uses cores times ranks,
memory and GPUs per node, plus the node count. Submission, additions
and dispatch use the same test. A local run has one measured capacity.

Before each allocation request the submitter saves the job name, its slot
in the job ID list and the requested memory and cores per node. The reply
replaces this request with the job ID in one step.
After a crash, a request without a reply keeps the batch open. Later slots
were certainly never submitted. Collection takes one
queue snapshot per machine and adapter digest before moving any selected batch.
An ID on one machine says nothing about another. Submission and recovery
check other active pools for that ticket on the same machine before saving
it. The Slurm adapter checks every name reported for an allocation number,
including during recovery by name. For every adapter the pool saves the
other name by ticket under `outcomes.disputes`. A preliminary poll can add that
evidence in the records even if the caller never obtains the claim. Only the
holder reconciles the receipt with the records and clears disputes in collection.
A successful poll must confirm the original name and ticket before the entry can be removed. Accounting alone cannot clear a conflict during an outage.
A conflict rules out cancelling by number or using that job's state to
release work. A worker can still report its own exit. Every check during manual confirmation
vetoes release on seeing a live job under a saved number. Cancellation
tries the pool stop marker first and passes the expected request name
with each ticket.
Unnamed collection sets adapter errors aside until every readable pool has had a
chance to import the inputs it used. A failed poll leaves the supplier's files
available to that import. When the files themselves cannot supply the recorded
result, keep both pools for retry and finish collecting unrelated pools.
Automatic collection before new work still checks all selected pools first.
Slurm also consults accounting for unresolved names and known IDs missing from the queue.
In the queue, array elements and heterogeneous components share the parent
ID. In accounting their names can contradict the parent's identity, but
only the allocation row can establish its end. Job steps have their own names.
A definite refusal keeps its request and diagnostic,
ending that slot and those never attempted. Earlier jobs keep their IDs.
Once this is settled, a client writes the IDs and final job states
to `jobs.json` in the pool, because workers wait for each other's results
and cannot read the database.

Status, controls, collection and waiting workers use the same test for
each slot. An identified worker exit, a verified local process exit, a
terminal record from the machine or explicit confirmation can end it.
After a definite refusal or an end before startup, Praxic publishes a
file at `started-N` in competition with the worker's exclusive directory
creation. This applies to every poll that saves outcomes, including `add`
and `cancel`. Praxic's complete marker proves that the worker can never
start, even after a crash or if the machine later says the job is active.
A worker claim contradicts a refusal. A recent claim without a registration
also blocks manual confirmation. A recent heartbeat contradicts a terminal
record. A terminal record for a silent worker counts with a warning naming
the job. Automatic collection repeats the warning with the affected
operations when reporting undelivered failures before a retry. Additions
check for the same notices on the operations they would actually add.
A matching live queue entry or local process wins even after a previous worker signed off.
Nonterminal accounting also keeps the pool alive, but cannot establish
spare capacity and can be overridden after independent verification while the queue answers.
In that case a recovered ID is still useful, but a stale state like `RUNNING`
cannot become the final outcome.
If the queue cannot be read, active accounting blocks confirmation. Without
either, confirmation releases the pool and the report says nobody checked.
A heartbeat from another host within a lease also refuses it, measured with
the clock of the shared storage. One check looks for such signs before every
confirmation. `--set-aside` moves a pool that cannot be collected to
`.praxic/set-aside`. It keeps the old `jobs.json` and `imported.json` under
new names and writes fresh copies from the pool records before releasing the work.
Cancelling and closing never need a known worker. Only
additions do.
Missing IDs, failed polls and silence leave the outcome unknown. A slot
with unknown status keeps its reservation and may still supply existing
work. Only known available capacity accepts additions. Status reads files
only. Collection checks the queue before it can archive all slots together.

The database remembers terminal states, because machines forget old jobs.
Waiting workers poll as described under [Waiting for another batch](#waiting-for-another-batch).
Built-in worker queries have a five-second timeout per command. External
adapter processes get five seconds for polling and cancellation, 65 for
submission and 30 otherwise, including startup. Workers check whether they
owe a heartbeat before each poll. A poll that times out cannot end a job.
Option checks also read the adapter's Slurm settings, before taking a claim.
Submission runs after the pool has recorded the submitter and released the claim.
Followers can still hold the claim while sizing or preparing a job. A claim
does not expire with time.
Only login clients register job IDs, resolve lost replies and archive results.

Collection writes the final report, including each addition's own report,
and renames an ended pool into `.praxic/history`. Looking up its ID reads
that report without importing again.
The database records which batch, operation and failure
state of a pool reached a caller. The CLI adds these after flushing its
output, even if another collector has since archived the pool.
A named addition only acknowledges its own problems. A follower can retry work
it has already seen in this call, including in an idle pool. It lists problems
outside its targets in the final report and acknowledges nothing if it aborts
without that report. Automatic collection
checks undelivered outcomes. Explicit reports retain every failure.
A pool with undelivered problems stays listed as archived until they
have all been delivered. Successful local runs also keep archives.
Logs are separate from the graph, so cleaning unused runs does not erase
archived logs.

In the same transaction, the collector updates the last failure of each operation.
It only considers newly collected commands. Later polls of an open pool
cannot reinstate an earlier failure after a successful retry. An entry
stores a digest of the declaration at submission, available input digests
and paths relative to the batch. A blocked entry names a failed ancestor
in `blocked_by`. Reads follow missing inputs through the current graph to
a matching failure. If a parent failed again, reports
keep the blocked attempt's batch and give the newer failure's `cause_batch`.
A twin with all inputs available shared the failed command in its own batch.
It also records the error and the actual inputs in `ran`. The operation ID
distinguishes a step from a later one created under the same name.
Older entries have only the declaration digest. While it matches, read
the limits from that declaration and the actual inputs from the command
in the same batch. Logs can move from an active pool to its archive.

A final Slurm collection checks each apparently missing result with an
exclusive directory creation at its exact path. This cannot replace a
worker's file. A conflict with an unseen file stops archival for a later
poll. Workers use the same probe when every supplier is gone and
reuse has missed. Readers ignore probe directories and a later check
removes any left by an interrupted probe. A publisher that meets a probe
removes the empty directory and retries the link. A damaged result
counts as a failed operation. Import intact results and archive the damaged
file with the failure report when workers have ended.

## Finding old runs

Batch format 14 freezes input and result names alongside the worker's
file names and the budget. Before removing scratch, the worker walks it
once. It skips successful declared outputs by name. Staging already
verifies the input digest. Keep that digest alongside the file stamp.
An unchanged stamp avoids any extra read. A different length proves an
edit. Otherwise compare the bytes by digest so that chmod, touch and
replacement with identical contents leave no history file.

Each retained file gets a random name in `.praxic/kept`. For a nonempty
file the worker hashes while copying up to the observed length. This
isolates the snapshot from any process still writing through an open
descriptor. Empty files can move directly. If a snapshot runs out of
space or quota, try a rename of a single-link file. Neither kind of
moved file supplies links.
A receipt under the batch's `work` names the files even if the worker
stops before publishing its result.

The worker looks for equal snapshots in its batch. Collection also
looks across earlier attempts. The optional `content` hash suggests a
private path or a stored blob to link under a fresh random name. Check
the linked bytes before trusting an older copy. If the link fails or the
bytes disagree, keep the independent snapshot. Workers can unlink their
unpublished snapshot immediately. Collectors queue the replaced token
for disposal with the new record, so a failed commit leaves the receipt
usable. No history operation publishes a blob. Old receipts and records
without a hash still work and need no scan of their contents.

In study format 17, collection adds an `attempt` in the same numbered
change as the results, failure marks and release. A batch and command log
identify the execution across polls, workers and transfers. Final collection
also checks for logs without a publication, for example after cancellation.
A shared command has one row. Binding a result on reuse adds that name and
output port to the row, including when there was no new batch. A lookup
scans these rows, resolves the logs in live or archived pools and reports
the results still pointing to each run. Freshness and planning never read
these rows.

Successful outputs borrow their normal blobs until `clean` releases a run
from reuse. Then a hard link gives each surviving file a private name before
normal blob removal. The limit in `retention` applies only to private files.
Trimming and reporting charge each path its full length, regardless of
hard links. They measure again because a detached writer can still grow
a moved file.
Collection and changes of limit record each eviction and queue the private
name in `disposal`. Only after commit may a claim holder unlink it. A later
holder retries outstanding deletions. A late unlink can never reach a
different file because no private name is reused. With workers excluded,
`clean` also finds private files left without a record after an interruption.
Explicit `drop` records the loss of borrowed bytes with the change that
confirms their removal.

## Copying between studies

A selected part takes attempts matching the steps and results it includes.
A whole copy takes all attempts, also for removed steps. Existing rules
decide which runs and blobs to copy for reuse. All other retained outputs
travel as private files. After trimming, the destination can link equal
files within its own store. It never links back to the source study.
A part inherits its source's budget. Import uses
the receiving study's budget, adds the prefix to names and merges repeated
visits to the same execution. Copied logs use the existing log store.


`parts.py` has one way to copy records, used by `extract` and `import_study`. They differ
in names, paths and which records they take. `extract` starts at the named data and follows inputs, all outputs
of each operation, templates, rules with their claims and what those were made for. It
builds the part in a hidden folder next to the target, compares all states with the
original, and then renames the folder. It opens the original for reading only.

A copied run is named by the digest of its contents, so it stays one run however
often and whichever way it arrives. It cannot find its log by batch any more. The log is stored in
`.praxic/logs` by digest, and the run or failure names it (`log_copy`, `copies`).
A matching failure mark is tied to its new declaration. A step also keeps
the failed command and its limits when the mark no longer applies.
Runs keep the machine, pool and slot when recorded.
Unfinished work appears only in the report, with the machine and what it was waiting for.
A part has no active pools, job receipts or live waits.

A step brings the decision that chose it. A decision brings the steps it still
owns, including those it dropped, and the ones it last named. On import,
`choices.renamed` prefixes the declarations in `followed`. The template keeps
the same prefix in `scope` so that reading the original JSON again, or reading
a new choice, names data, templates and steps in the same part.
The import remembers a digest of the prefixed choice. Two studies can have the
same run but differ on whether they could declare its steps. For an older
import without this digest, keep steps declared here for the same run. If this
study could not declare the steps, take the incoming choice.

The table `imported` has what each import brought. The next import compares three shapes of
each name: what was brought, what is here and what comes now. A shape (`_shape` in `parts.py`) holds what
only makes sense together: an operation with its outputs and rules, a template with its rules, a claim with
its statement and its judgment or proof. A result is no decision of its own. It goes with its
operation. `_Copy` works in steps:

1. `_decide` says for every name whose version counts, or refuses. Nothing has changed yet.
2. `_clear` takes away what gives way. Only then is it asked who still needs a name.
3. `_declare` adds theirs, and `_check` looks at the whole outcome. Among others, everything that is
   still declared must have all it names.
4. Runs and failures are attached, and the new shapes are recorded.

All this is one transaction. Copied bytes and logs stay hidden (`Blobs.staging`) until its last step, so
a refused import leaves nothing behind. The files get their names just before the commit. If the process dies
between the two, the records are unchanged but some files can be there already. An import
inside `study.edit()` is refused, because a caught error there could keep half of it.

With `--discard-changes`, `_Copy` takes every incoming name and also clears
extra names under the prefix in the same edit. For a part it spares names
recorded in `imported` that the part omits. It checks active reservations,
users of disappearing names, rules and tags shared with outside data. An
ordinary import can try this choice in a rolled back edit before suggesting
it. Both choices use the same declarations, run records and checks.

In an ordinary import withdrawals are not compared. `imported.withdrew` marks those that an import made, and
only these can end with an import, which then reports it. `withdraw` and `restore` clear the mark. The digest of a file
is recorded too, because the same file lies in another place in every part. A new kind of record has to find its place in
a shape or get a rule of its own.

Tags are not compared as declarations either (`_Copy._tags`). `tagged.source` says who made each entry, and an ordinary import
changes only its own. The recorded shape of data has the tags they had there, which shows whether one was
taken off here.

A part takes these records along, so it can go on importing where its original would. Studies from
before format 13 lack them, so what is there counts as made here.
`tests/unit/test_imports.py` checks all this with random work on both sides.

Runs are copied in the order they were recorded, because of several equal runs the latest is reused.

Bytes are checked against their digest before they are stored under it, so a damaged copy
elsewhere cannot touch what is here. A run is named by the digest of its contents without its log and
without the place of its Lean project, so it is the same run in every study.

`verify` works out what is missing from the records, in any study. `.praxic/part.json`
has what the records cannot show.

## Lean

`Inspect.lean` lists each declaration with the constants it uses and its axioms.
`lean.py` follows definitions until it reaches a theorem or an axiom of the
project. Each theorem becomes one operation with those as inputs. Its source
files are inputs too, and the claim `lean-is-sound` vouches for them: an edit puts the
theorem out of date, but a trace does not list the files as assumptions.
