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
| `workflow/pools.py` | Decides whether each planned worker is alive, ended or unknown |
| `workflow/failures.py` | Last collected failures and where their logs are |
| `workflow/slurm.py` | Starts workers with `sbatch` and finds their jobs again |
| `lean.py`, `Inspect.lean` | Results into Lean, theorems into the graph |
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

The graph runs nothing, and workers never open the database. `study.py`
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
Each links the manifest of `additions/POOL.N`, a departure naming one
Slurm slot, or an empty JSON object that closes admission. Addition
numbers can skip departures. Clients stage a complete batch under the
study lock. The manifest appears last. If the client dies, the next
writer retries that link or discards the staging directory if a departure
or close won. A directory without a manifest can be reused. Only the submitting
host stages additions. Recovery accepts equal bytes after a copy loses
hard links. If recovery fails, `names.json` still identifies the operations
to reserve. Affected pools need attention. Other named work and local
completion can continue.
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

On the submitting host, a file lock in the study covers changes to the set of
batches. Under that lock, clients combine visible manifests with the IDs
in `.praxic/active-pools.json`. Register each pool after publishing its
manifest and before starting any worker or calling Slurm. Remove the ID
after the archive rename. A collector interrupted between those steps
leaves a named archive that the next client can check directly. Without
either manifest or archive, block changes and report the gap. Explicit
confirmation of the missing ID can release it after a queue check where
available and an exclusive probe of the missing directory. No result or
archive is synthesized. Workers never read or write this list.

A submitter locks its manifest before releasing the study lock.
While it waits for Slurm, collectors may import results but cannot recover
IDs or archive that batch. Process exit releases the manifest lock. A local launcher
publishes its host, PID and Linux process start time in the manifest
and reacquires the lock to mark the run `ended` and import. If import
fails, the same process can collect again. A runner still cleaning up after a dead
worker keeps the batch active. Collection checks again after up to 250 ms.
An exited process on this host no longer owns its batch, even before its
parent reaps it or after the kernel reuses its PID. For a local pool on
another host, the launcher stays visible through the final archive rename.
A foreign or unknown owner blocks edits and batch changes until the owner
finishes or a caller explicitly confirms the pool ended. Without an
owner in the manifest, check Slurm registration and launcher or worker identity.
An empty listing cannot establish that a local pool ended.
The modification time of a remote heartbeat informs progress only. It
cannot justify archiving a pool. This check cannot serialize writers on
different hosts that have yet to publish their presence.
Workers never need this lock. Once submission is settled, the collector
commits the graph before replacing each batch's `imported.json`. This
snapshot contains the cumulative report and the operation names that
can be used again. It includes twins with the command that supplied them.
Later polls skip those names at import and merge their saved outcomes
into the report. An interrupted update can repeat the import safely.
The batch directory name in each run origin distinguishes successive
runs of the same operation.

For Slurm, format 6 publishes a capacity per planned job in `capacity.json`
before the manifest. This fixes the slot count even if `jobs.json` lags.
New slots record `requeue: false` and `exclusive_start: true`. Before
registering, the worker claims `started-N` with a single `os.mkdir`.
The new script argument `--claim-slot` stops workers that lack this
guard. The capacity field describes the script for collectors.
Only an existing marker proves a replay. Conflicting registrations
prevent additions and count as a pool failure even if all outputs exist.
The heartbeat carries the slot, so a job can start
before its ID arrives. A fit uses cores times ranks,
memory and GPUs per node, plus the node count. Submission, additions
and dispatch use the same test. A local run has one measured capacity.

Before each `sbatch` call the submitter publishes the job name, its slot
in the job ID list and the requested memory and cores per node.
The next slot is not started until that ID is saved.
After a crash, a missing ID keeps the batch open. Collection takes one
queue snapshot for all selected batches before moving any of them and
consults accounting for unresolved names and known IDs missing from the
queue. Array elements and heterogeneous components share the parent ID.
A definite refusal records its request and diagnostic in `refused.json`,
ending that slot and those never attempted. Earlier jobs keep their IDs.

Status, controls, collection and waiting workers use the same test for
each slot. An identified worker exit, a verified local process exit, a
terminal job state or explicit confirmation can end it. An active queue
entry or local process wins even after a previous worker signed off.
Nonterminal accounting also keeps the pool alive, but cannot establish
spare capacity and can be overridden after independent verification while the queue answers.
If the queue cannot be read, active accounting blocks confirmation. Without
either, confirmation releases the pool and the report says nobody checked.
Missing IDs, failed polls and silence leave the outcome unknown. A slot
with unknown status keeps its reservation and may still supply existing
work. Only known available capacity accepts additions. Status reads files
only. Collection checks the queue before it can archive all slots together.

In mixed pools the login client remembers terminal Slurm states in
`ended.json`. Older format 6 slots lack `exclusive_start` and may restart. Only a fresh terminal
Slurm state or explicit confirmation settles a submitted job there.
Waiting workers check the scheduler after three leases, at most once
per lease with a five-second timeout per call.
Only login clients register job IDs, resolve lost replies and archive results.

Collection writes the final report, including each addition's own report,
and renames an ended pool into `.praxic/history`. Looking up its ID reads
that report without importing again.
A pool's `delivered.json` records which batch, operation and failure
state reached a caller. The CLI merges these keys under the study lock
after flushing, even if another collector has since archived the pool.
A named addition only acknowledges its own problems. Automatic collection
checks undelivered outcomes. Explicit reports retain every failure.
Before moving a pool with undelivered problems, create
`.praxic/unreported/POOL`. Only markers with archived reports count.
Remove the marker when all problems in that archive have been delivered.
If an interrupted archive is retried and all results have arrived, remove
the obsolete marker before the rename. Successful local runs also keep archives.
Logs are separate from the graph, so cleaning unused runs does not erase
archived logs.

After importing a batch and before releasing operations for another attempt,
the collector updates `.praxic/last-failures.json` under the same lock.
It only considers newly collected commands. Later polls of an open pool
cannot reinstate an earlier failure after a successful retry. The index
stores a digest of the declaration at submission, available input digests
and paths relative to the batch. A blocked entry names a failed ancestor
in `blocked_by` in place of an error. Format 6 manifests now include a
declaration digest on twins too. Reads follow missing inputs through the
current graph to a matching failure. If a parent failed again, reports
keep the blocked attempt's batch and give the newer failure's `cause_batch`.
A twin with all inputs available shared the failed command in its own batch. Logs can move
from an active pool to its archive. Nothing in the
index participates in planning, freshness or delivery of notices.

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
