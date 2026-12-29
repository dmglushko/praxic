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
Claims only need atomic publication. The last owner's heartbeat releases a
claim, so preemption and a crash both count towards the three attempts.
Spare workers wait for the remaining work or the end of their allocation.
Before taking over, a worker checks again for a published result. A failure
blocks only its descendants.

One runner process per worker starts commands in new sessions. It watches a
pipe that closes if the worker dies, and ends command groups before exiting.
A local takeover waits for that runner too. Linux abstract socket names keep
local workers of one batch from using the same logical CPU or GPU identifier
at once. Slurm controls placement across its jobs. Ranks can run outside the
launcher's process group, so termination goes to the launcher first.

`run` is one worker in the calling process. `submit` starts workers in Slurm jobs.
`collect` imports results into the database. Importing twice is harmless, and a
late result does not replace one that fits the graph better.

On the submitting host, a file lock in the study covers changes to the set of
batches, including the interval before Slurm returns job IDs. A local launcher
registers its PID and Linux process start time before releasing the lock
and reacquires the lock to import. An exited worker or launcher no longer
owns its batch, even if its parent has yet to reap it or its PID is reused.
Workers never need this lock. Active batches own their operation names,
including operations that share a command.

Before each `sbatch` call the submitter publishes the job name, its slot
in the job ID list and the requested memory and cores per node.
The next slot is not started until that ID is saved.
After a crash, a missing ID keeps the batch open. Collection takes one
queue snapshot for all selected batches before moving any of them and
consults accounting for an unresolved name that has left the queue.
After a definite refusal partway through a batch, `refused.json` keeps
the request for the final report without reserving another job.

Collection writes the final report and renames an ended batch into
`.praxic/history`. Looking up its ID reads that report without importing again.
Before moving a failed or incomplete batch, create an `unreported` file
inside it. The next collector also looks up marked archives.
Remove a marker when the Python call delivers its outcome or the CLI has
flushed its report or error. Local runs also keep their archives.
Reports link each completed command to its log and include its execution
details even on failure. Cleaning unused graph runs leaves the logs alone.

## Lean

`Inspect.lean` lists each declaration with the constants it uses and its axioms.
`lean.py` follows definitions until it reaches a theorem or an axiom of the
project. Each theorem becomes one operation with those as inputs. Its source
files are inputs too, and the claim `lean-is-sound` vouches for them: an edit puts the
theorem out of date, but a trace does not list the files as assumptions.
