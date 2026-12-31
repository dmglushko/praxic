# Architecture

What the [graph](../praxic/graph/promises.md) and the [workflow manager](../praxic/workflow/promises.md)
promise to the other modules lives next to their code, along with their goals
([graph](../praxic/graph/goal.md), [workflow](../praxic/workflow/goal.md)).

| Module | Role |
| --- | --- |
| [`graph/`](../praxic/graph/architecture.md) | What was declared, what happened, and what depends on what |
| `study.py` | Templates, judgments, planning, reuse and import of results |
| `sweep.py` | Matching operations as rows with optional JSON fields |
| `workflow/engine.py` | Workers, and the files of a batch |
| `workflow/runner.py` | Launch commands and stop them if their worker dies |
| `workflow/batches.py` | The life of a batch: reservation, collection, archive and reports |
| `workflow/state.py` | What clients know about pools, and which of them may change pools, in the records |
| `workflow/pools.py` | Decides whether each planned worker is alive, ended or unknown |
| `workflow/failures.py` | Last collected failures and where their logs are |
| `workflow/slurm.py` | Starts workers with `sbatch` and finds their jobs again |
| `lean.py`, `Inspect.lean` | Results into Lean, theorems into the graph |
| `machine.py` | Which machine and process this is, and what it can know about another |
| `store.py` | Copies of bytes, named by SHA-256 |
| `view.py`, `view.html` | The graph as a page |
| `cli.py`, `text.py` | One command per method, and its short text |
| `guide.md` | The guide, which `praxic guide` prints |

## How a study goes through the parts

1. `study.py` puts what the researcher declares into the graph.
2. `Study._plan` asks the graph what is up to date and finds what must run.
3. `engine.py` runs these commands as a batch, here or through `slurm.py`.
4. `batches.py` decides which batches to collect, and has `study.py` import the
   results of each into the graph, which then points to them.
5. `cli.py` and `view.py` show what the graph says. `lean.py` uses it in proofs, and
   puts the theorems into the graph.

The graph runs nothing, and workers never open the records. `study.py`
connects the two. They share the stored copies in `store.py`, and the way an input
of a run is written, `exact` in `graph/records.py`.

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

## The workflow manager

Each directory under `.praxic/batches` is a pool and its first batch.
A batch holds the commands and one file per claim and result. Workers
create these files with a hard link, which is atomic and also works on
network filesystems. They never open the database.

The manifest stores a batch format, separate from the study format. Raise it
with any new setting, so that a worker which would ignore the setting stops.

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

`run` is one worker in the calling process. `submit` starts workers in Slurm jobs.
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
| `pool` | Its owner or Slurm jobs, the last unclear request, final job states and which problems reached a caller |
| `batch` | The first batch and the additions of a pool, their operations and what was imported so far |
| `reservation` | The one batch that holds an operation |
| `failure` | The last collected failure of an operation |
| `claim` | The one process, on any machine, that may change pools and stored copies now |

A change of the records can be refused as a whole, but moving or deleting a file
cannot be undone. So only the holder of the **claim** does that. The one exception is a new pool. Its folder is
new, so nobody else can touch it, and the change that adds its rows also reserves its operations. If someone
else has them by then, deleted copies, or changed anything that the plan looked at, nothing is added, the folder goes,
and the plan is made again. While a pool is active, no copies are deleted. Taking the claim it is a change like
any other, so one machine gets it. Processes of one machine also wait for each other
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

All calls about pools first **look** without a claim. As long as they find nothing to change, that is all, so a poll or
a mistyped name leaves no file behind. The first change that they would make, to records or files, raises
`NeedsClaim`, and they start again with a claim. If they are refused and the study changed as they
looked, they may have seen half of a change, so they also start again. So everything on the way to a file step
must call `still_ours` before it.

A pool remembers the name of its Slurm cluster, as Slurm gave it in the reply to `sbatch`. Another cluster can use the same job numbers, so from there
nothing is polled or cancelled, and neither if the machine cannot tell its cluster. Only a person can confirm that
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

For Slurm, the manifest holds a capacity per planned job, which fixes the slot count.
Before registering, the worker claims `started-N` with a single `os.mkdir`.
Only an existing marker proves a replay. Conflicting registrations
prevent additions and count as a pool failure even if all outputs exist.
The heartbeat carries the slot, so a job can start
before its ID arrives. A fit uses cores times ranks,
memory and GPUs per node, plus the node count. Submission, additions
and dispatch use the same test. A local run has one measured capacity.

Before each `sbatch` call the submitter saves the job name, its slot
in the job ID list and the requested memory and cores per node. The reply
replaces this request with the job ID in one step.
After a crash, a request without a reply keeps the batch open. Later slots
were certainly never submitted. Collection takes one
queue snapshot for all selected batches before moving any of them and
consults accounting for unresolved names and known IDs missing from the
queue. Array elements and heterogeneous components share the parent ID.
A definite refusal keeps its request and diagnostic,
ending that slot and those never attempted. Earlier jobs keep their IDs.
Once this is settled, a client writes the IDs and final job states
to `jobs.json` in the pool, because workers wait for each other's results
and cannot read the database.

Status, controls, collection and waiting workers use the same test for
each slot. An identified worker exit, a verified local process exit, a
terminal job state or explicit confirmation can end it. An active queue
entry or local process wins even after a previous worker signed off.
Nonterminal accounting also keeps the pool alive, but cannot establish
spare capacity and can be overridden after independent verification while the queue answers.
If the queue cannot be read, active accounting blocks confirmation. Without
either, confirmation releases the pool and the report says nobody checked.
A heartbeat from another host within a lease also refuses it, measured with
the clock of the shared storage. One check looks for such signs before every
confirmation. `--set-aside` moves a pool that cannot be collected to
`.praxic/set-aside`. Cancelling and closing never need a known worker. Only
additions do.
Missing IDs, failed polls and silence leave the outcome unknown. A slot
with unknown status keeps its reservation and may still supply existing
work. Only known available capacity accepts additions. Status reads files
only. Collection checks the queue before it can archive all slots together.

The database remembers terminal Slurm states, because Slurm forgets old jobs.
Waiting workers check the scheduler after three leases, at most once
per lease with a five-second timeout per call.
Only login clients register job IDs, resolve lost replies and archive results.

Collection writes the final report, including each addition's own report,
and renames an ended pool into `.praxic/history`. Looking up its ID reads
that report without importing again.
The database records which batch, operation and failure
state of a pool reached a caller. The CLI adds these after flushing its
output, even if another collector has since archived the pool.
A named addition only acknowledges its own problems. Automatic collection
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
in `blocked_by` in place of an error. Reads follow missing inputs through the
current graph to a matching failure. If a parent failed again, reports
keep the blocked attempt's batch and give the newer failure's `cause_batch`.
A twin with all inputs available shared the failed command in its own batch. Logs can move
from an active pool to its archive. None of this
participates in planning, freshness or delivery of notices.

A final Slurm collection checks each apparently missing result with an
exclusive directory creation at its exact path. This cannot replace a
worker's file. A conflict with an unseen file stops archival for a later
poll. Workers use the same probe when every supplier is gone and
reuse has missed. Readers ignore probe directories and a later check
removes any left by an interrupted probe. A publisher that meets a probe
removes the empty directory and retries the link. A damaged result
counts as a failed operation. Import intact results and archive the damaged
file with the failure report when workers have ended.

## Lean

`Inspect.lean` lists each declaration with the constants it uses and its axioms.
`lean.py` follows definitions until it reaches a theorem or an axiom of the
project. Each theorem becomes one operation with those as inputs. Its source
files are inputs too, and the claim `lean-is-sound` vouches for them: an edit puts the
theorem out of date, but a trace does not list the files as assumptions.
