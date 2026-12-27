# Architecture

| Module | Role |
| --- | --- |
| `records.py` | The two kinds of records, in memory and in SQLite |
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

## Two kinds of records

A study consists of **data** and **operations**. `study.db` has one table for each.

- **Data** is a name with contents.
- **An operation** has something it does, inputs and outputs. It is *declared* or it has
  *happened*, and both have the same fields:

| | Declared | Happened |
| --- | --- | --- |
| `does` | a template, by name | the digest of that template |
| `inputs` | `{port: name of data}` | `{port: digest}` |
| `outputs` | `{port: name of data}` | `{port: digest}` |
| Changes | when you declare it again | never |

A run is an operation with exact contents in place of the names. `Graph.pin` puts in
the present ones. If that gives what happened, the result is up to date.

What used to be separate records are uses of these two:

| | Is |
| --- | --- |
| Template | Data named `template NAME`, with the command as its contents |
| Run | An operation that happened |
| Which run a result came from | The contents of that data: a reference to the operation that happened |
| "This input does not matter" | An operation, called a rule. Its inputs are the claim, the command and the program that the claim was made for |
| Confirming a claim | The same rule happens again |

Names that contain a space belong to Praxic. A researcher cannot choose them, and
lists and traces leave them out.

There are three places for contents:

| Contents | Stored in the graph |
| --- | --- |
| A file of the researcher | Its path. The present bytes count |
| A small file that Praxic keeps, the statement of a claim, or a template | The digest of a copy in `blobs` |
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
from the rules. What a rule does is a sentence, such as
`ignore threads for solution of template solve`. It speaks for one output and one
input of a template, or of one operation. `ignore` needs a claim. `depend` can have
one that vouches for the input. When you declare a rule it happens at once, so the
command and the contents of the program are pinned like the inputs of any run.

Declared records are kept in memory and written through to SQLite in the same
transaction. Operations that happened are read when needed.

A `Links` object is one look at the graph. Its `edges(output)` has one entry per
input: the real input, what tracing follows (the claim or the input), whether
the input is ignored, and claims that do not count with the reason. Tracing,
states, planning and reuse all use it, so they cannot disagree. Nothing of this
is stored.

For each output and input:

1. Rules of the operation replace those of its template. Without any, the
   output depends on the input.
2. A claim counts if its rule happened with the same command and program, and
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
