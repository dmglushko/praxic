# Architecture

| Module | Role |
| --- | --- |
| `records.py` | The three kinds of records, in memory and in SQLite |
| `graph.py` | Declaring, tracing, and whether results are up to date |
| `links.py` | Which output depends on which input, worked out from statements |
| `study.py` | Templates, judgments, planning, reuse and import of results |
| `engine.py` | The workflow manager: batches and workers |
| `slurm.py` | Starts workers with `sbatch` |
| `lean.py`, `Inspect.lean` | Results into Lean, theorems into the graph |
| `store.py` | Copies of bytes, named by SHA-256 |
| `view.py`, `view.html` | The graph as a page |
| `cli.py`, `text.py` | One command per method, and its short text |
| `guide.md` | The guide, which `praxic guide` prints |

## Three kinds of records

A study consists of **data**, **operations** and **rules**. `study.db` has one table for
each. `digests.db` next to it is only a cache for the digests of files.

- **Data** is a name with contents.
- **An operation** has something it does, inputs and outputs. It is *declared* or it has
  *happened*, and both have the same fields:

| | Declared | Happened |
| --- | --- | --- |
| `does` | a template, by name | the digest of that template |
| `inputs` | `{port: name of data}` | `{port: digest}` |
| `outputs` | `{port: name of data}` | `{port: digest}` |
| Changes | when you declare it again | never |

- **A rule** says whether one output depends on one input, because of which claim.

A run is an operation with exact contents in place of the names. If the present
contents of the names give what happened, the result is up to date. A result points to
the operation that happened and made it. A template is data, with the command as its
contents. It is stored as `template NAME`, so it can have the same name as other data.

There are four places for contents:

| Contents | Stored in the graph |
| --- | --- |
| A file of the researcher | Its path. The present bytes count |
| A small file that Praxic keeps, or the statement of a claim | The digest of a copy in `blobs` |
| A template | The command and its settings themselves, so a lost copy cannot break it |
| What an operation makes | The operation that happened and made it |

The place never matters to a run, which only knows digests and file names. The template decides
how a command gets each input: as a `path`, as a path with its `own` name, as a
`value`, or not at all (`hidden`). That is part of the recipe, and so is the file
name of each `path`, which is the name of the input unless the template sets
another. The command cannot see what such a file is really called, so only its
digest counts. With `own` the command does see it. An operation that happened then has
`digest/file name` as its input, so two inputs are the same only if both agree.

Values may be results of the same batch. So a worker completes the command just
before it starts it, and checks then that each value is text.

## The graph

Data has at most one producer. Whether an output depends on an input is worked out
from the rules. A row of `rule` speaks for one output and one input of its `owner`, a
template or one operation:

| Column | Meaning |
| --- | --- |
| `depends` | 0 if the output does not depend on the input, otherwise 1 |
| `claim` | Why. Needed for 0. For 1 it is a claim that vouches for the input |
| `given`, `pinned` | What the claim was made for, by name, and its contents and command then |
| `marked` | 1 if `use` wrote it for an input marked with `irrelevant` |

Declared records, rules and the operations that results came from are held in memory
and written through to SQLite in the same transaction. Four rules keep memory right:

- All of it is loaded in one transaction, or loaded again.
- What decides about a change is read inside `edit`, which locks the database and
  first takes in what other processes wrote.
- What a public method returns is a copy.
- A public method sees one state of the graph from beginning to end. After a long wait,
  such as running commands, it has to ask for a newer one with `refresh(now=True)`.

Inputs and outputs are names in JSON, so `Graph` checks that they exist, not SQLite.

A `Links` object is one look at the graph. Its `edges(output)` has one entry per
input: the real input, what tracing follows (the claim or the input), whether
the input is ignored, and claims that do not count with the reason. Tracing,
states, planning and reuse all use it, so they cannot disagree. Nothing of this
is stored.

For each output and input:

1. Rules of the operation replace those of its template. Without any, the
   output depends on the input.
2. A claim counts if its rule was made for the same command and program, and
   the output is not evidence for it. To ignore an input, the claim must also be
   `current` or `assumed`. A claim that vouches may be in any state, because
   that state then shows in the result.
3. One claim that counts is enough. If none does, the output depends on the input.

**Evidence** of a claim is everything it could rest on: all real inputs above it
and all claims written there, whether they count or not. This is a little too
strict, but it does not depend on the order in which claims are looked at, and
two claims cannot support each other. Every circle through a claim is cut this
way, so only real inputs have to be checked for cycles.

Going back along what tracing follows until data has no producer gives the
assumptions. Going forward along inputs that are not ignored gives what may
change.

A folder input such as `parts/` exists only in the template. Each file in it is an
input of the operation with the port `parts/NAME`. A rule about `parts/`
counts for all of them, and one about a single file goes first.

A removed template is only marked. It goes when no operation uses it any more.

## Runs and states

An operation that happened has the digest of every input, also of ignored ones, and
where it ran or who judged. Results point to it, and name the claims that allowed
other inputs. That is all the history there is.

A result is up to date if its run matches the present recipe and inputs, apart
from ignored ones, and everything above it is up to date. This is computed when
asked. No edit has to mark anything, and undoing an edit restores the state.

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

A worker owns cores, memory and GPUs. It takes ready commands that fit, stages
their inputs in a new directory, pins them to cores and saves the outputs. A
heartbeat shows that it is alive. When it stops, others take over its commands.
This is safe because a command only touches its own directory. After three lost
workers a command counts as failed. Failed commands are not repeated by
themselves, and only what depends on them is blocked.

`run` is one worker in the calling process. `submit` starts workers in Slurm jobs.
`collect` imports results into the database. Importing twice is harmless, and a
late result does not replace one that fits the graph better.

## Lean

`Inspect.lean` lists each declaration with the constants it uses and its axioms.
`lean.py` follows definitions until it reaches a theorem or an axiom of the
project. Each theorem becomes one operation with those as inputs. Its source
files are inputs too, and the claim `lean-is-sound` vouches for them: an edit puts the
theorem out of date, but a trace does not list the files as assumptions.
