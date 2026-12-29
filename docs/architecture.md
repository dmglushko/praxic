# Architecture

What the [graph](../praxic/graph/promises.md) and the [workflow manager](../praxic/workflow/promises.md)
promise to the other modules lives next to their code, along with their goals
([graph](../praxic/graph/goal.md), [workflow](../praxic/workflow/goal.md)).

| Module | Role |
| --- | --- |
| [`graph/`](../praxic/graph/architecture.md) | What was declared, what happened, and what depends on what |
| `study.py` | Templates, judgments, planning, reuse and import of results |
| `workflow/engine.py` | Workers, and the files of a batch |
| `workflow/runner.py` | Launch commands and stop them if their worker dies |
| `workflow/batches.py` | The life of a batch: reservation, collection, archive and reports |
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

A batch is a directory under `.praxic/batches` with the commands, and one file
per claim and result. Workers create these files with a hard link, which is
atomic and also works on network filesystems. They never open the database.

The manifest stores a batch format, separate from the study format. Raise it
with any new setting, so that a worker which would ignore the setting stops.

Workers group ready commands by resource request. A full worker skips the
queue, and a request that cannot fit for now lets it skip that entire group.
Completion wakes the scheduler. It polls shared files for other workers,
cancellation and lost claims. Results are flushed to disk before publication.
Claims only need atomic publication. A clean exit releases a claim.
Only workers that disappear count towards the three losses.
Spare workers wait for the remaining work or the end of their allocation.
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

On the submitting host, a file lock in the study covers changes to the set of
batches. A submitter locks its manifest before releasing the study lock.
While it waits for Slurm, collectors may import results but cannot recover
IDs or archive that batch. Process exit releases the manifest lock. A local launcher
registers its PID and Linux process start time before releasing the lock
and reacquires the lock to import. A runner still cleaning up after a dead
worker keeps the batch active. Collection checks again after up to 250 ms.
An exited process no longer owns its batch, even before its parent reaps
it or after the kernel reuses its PID.
Workers never need this lock. Active batches own their operation names,
including operations that share a command.

Before each `sbatch` call the submitter publishes the job name, its slot
in the job ID list and the requested memory and cores per node.
The next slot is not started until that ID is saved.
After a crash, a missing ID keeps the batch open. Collection takes one
queue snapshot for all selected batches before moving any of them and
consults accounting for unresolved names and known IDs missing from the
queue. Array elements and heterogeneous components share the parent ID.
An active accounting record keeps its reservation unless the researcher
confirms the job has ended. A visible queue entry always keeps it.
After a definite refusal partway through a batch, `refused.json` keeps
the request for the final report without reserving another job.

Collection writes the final report and renames an ended batch into
`.praxic/history`. Looking up its ID reads that report without importing again.
Before moving a failed or incomplete batch, create `.praxic/unreported/BATCH`.
Only markers whose reports have arrived in history count. A collector
can find them without opening every archive. Remove a marker when the
Python call delivers its outcome or the CLI has flushed its report or error.
If an interrupted archive is retried and all results have arrived, remove
the obsolete marker before the rename. Successful local runs also keep archives.
Logs are separate from the graph, so cleaning unused runs does not erase
archived logs.

A final Slurm collection checks each apparently missing result with an
exclusive directory creation at its exact path. This cannot replace a
worker's file. A conflict with an unseen file stops archival for a later
poll. Only the collector creates directories there, so it can also recognize
and remove an empty probe left by an interrupted poll. A damaged result
counts as a failed operation. Import intact results and archive the damaged
file with the failure report when workers have ended.

## Lean

`Inspect.lean` lists each declaration with the constants it uses and its axioms.
`lean.py` follows definitions until it reaches a theorem or an axiom of the
project. Each theorem becomes one operation with those as inputs. Its source
files are inputs too, and the claim `lean-is-sound` vouches for them: an edit puts the
theorem out of date, but a trace does not list the files as assumptions.
