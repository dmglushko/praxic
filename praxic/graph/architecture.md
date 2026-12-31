# How the graph works inside

What other modules can rely on is in [promises.md](promises.md) (and why the
graph exists is in [goal.md](goal.md)). How the parts of
Praxic work together is on the [project page](../../docs/architecture.md).

| File | Role |
| --- | --- |
| `records.py` | The three kinds of records, in memory |
| `changes.py` | The files that hold them, and which of several machines may add the next |
| `graph.py` | Declaring, tracing, and whether results are up to date |
| `links.py` | Which output depends on which input, worked out from rules |

## Three kinds of records

A study consists of **data**, **operations** and **rules**. Every process has them in
a SQLite database of its own in memory, with one table for each. On disk they are
[a list of changes](#changes-from-several-machines). `digests.json` next to it is only
a cache for the digests of files.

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

A declared inline input stores `{"inline": name}` in place of the name alone.
On load it becomes a name and a mark on that input port. Only cloning and
redeclaration care about the mark. Format 9 lacked it, so all of its names
stay shared.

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
and written to the tables in the same transaction. Four rules keep memory right:

- All of it is loaded in one transaction, or loaded again.
- What decides about a change is read inside `edit`, which first takes in what other
  processes wrote. If another machine is faster, nothing of the block counts.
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

## Changes from several machines

`.praxic/changes` has one file per change. `0` is the SQLite database that the study started
with, and `1`, `2`, `3` and so on hold the SQL statements of one `edit` block each. A file is
complete before it gets its name, and is **never changed, replaced or deleted** afterwards.
Nobody opens a SQLite file that another process writes, so SQLite's locks and
journals do not matter.

`.praxic/copies` has a full copy now and then, such as `64-ID.db`, where the ID is that of change 64.
It spares readers the changes before it. The newest two are kept, and none is needed.

Whoever makes a change writes it to a temporary file and links that to the next
number. **We rely on one thing: of several machines that link the same name, one
succeeds.** The others worked on an older state, so they start again or raise `Conflict`.
What follows from this:

- **Two machines start at once.** One gets the number.
- **A machine is lost** before the link: nothing happened. After it: the change is complete.
- **A machine sleeps in the middle of a change and wakes later.** Its number is taken, whatever it
  remembers about the directory, because the server answers the link. This is why no number may become free again.
- **A block fails on an older state.** The reason may no longer hold, so this counts as a conflict too.
- **A machine sees new files late.** It reads an older whole state. Its next change
  gets a number that is taken.
- **Clocks disagree.** They decide nothing. Each machine only measures its own waits.
- **The reply to a link is lost,** or it is an error although the link was made. The change has a random id,
  so its writer reads the file and finds out whether it is its own.
- **The filesystem breaks its promise.** Each change names the one before it, so the next one
  does not fit. Everybody stops with an error. We notice this, but one change is lost.
- **Someone replaces the study while it is open.** Every look checks the id of the last change we know.
- **A file is missing in a copy.** Nobody adds a number if a later one is there but the one before is not.

Saved, confirmed by the disk, and tidied up are three things. After the link the change
is saved, and no later problem may say otherwise. If the disk does not confirm the
directory, the error says that the change was saved but may not survive a power
failure. Problems with full copies and temporary files are ignored.

Processes of one machine also take turns, through an abstract socket name in the memory of their
kernel. A long block leaves a note that asks others to wait up to 10 seconds. Both
only save repeated work, so if one is not possible, everything goes on without it.

A method with `@change` can run again after a conflict. So it may only change records and
files that are harmless to write twice. Statements must do the same on every machine:
no random values, times or paths computed by SQL. Moving and deleting files needs
[the claim](../../docs/architecture.md#the-workflow-manager).

SQLite itself tells us which statements write: the private database is read-only, except while
`execute` records a statement. So a write that others would not get cannot happen unnoticed.

A study in format 9 to 11 is read from `study.db` without touching it, also if a
write was interrupted. The first change saves it as `study-format-N.db` and as `changes/0`,
and leaves a `study.db` that older versions refuse. Until all of that is done, the
process goes on with the older study in memory.

### To add a table or a column

1. Add the statements that lead from the last format to the next one to `STEPS` in `records.py`, such as
   `13: "CREATE TABLE tag (...) STRICT"`. New studies and the first change to an older one make them. A comment
   goes on its own line before a statement, never behind the last word of `ALTER TABLE`.
2. Until that first change the table is missing, also in a study that you can only read. Ask `records.has("tag")` first.
3. Write with `db.execute` inside `edit`. Everybody then reads the records again. That is always right.
   `_KNOWN` and `_QUIET` in `records.py` are exceptions for speed. Add a table there only if `Records` keeps its
   own memory right, or if no view of the graph depends on the table.
4. If the graph needs the rows in memory, load them in `_load`.

Every change names its format, and everybody checks it before applying the change. So a
client that was open before the step stops with an error instead of writing into a
study that it no longer understands.

## Runs and states

An operation that happened has the digest of every input, also of ignored ones, and
where it ran or who judged. Results point to it, and name the claims that allowed
other inputs. That is all the history there is.

A result is up to date if its run matches the present recipe and inputs, apart
from ignored ones, and everything above it is up to date. This is computed when
asked. No edit has to mark anything, and undoing an edit restores the state.
