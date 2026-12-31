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
| `select.py` | The language for choosing data. It parses conditions and knows nothing of the graph |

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

## Tags

`tag` holds the researcher's words and whether they hide data, `tagged` which data have
them and who said so: an import by its prefix, or the researcher. Importing again
replaces only its own entries. These tables sit beside the three kinds of records, and nothing that
decides about a result, a recipe or a plan reads them. A tag goes with its data when these are removed.

`Graph._matching` decides a condition in steps from cheap to expensive: names and
tags, stored inputs, input files, and freshness only for data that are still undecided. A term
that is not known yet counts as unknown, so `final and stale` never compares results
without the tag.

`select.asked` says by which words a datum matches, and only these can bring back hidden
data. A word under `not` never does.

`_aim` finds hidden data that have a problem and carry visible data. Views show them. With
`acting` they stay out, because showing a problem is no permission to change something. That
needs their states and one walk up from everything visible, and only when a
hidden tag matches.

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

## Decisions

A decision is data whose contents name operations. Three things are stored: the
template says which output `chooses`, the decision has `followed` with the digest that was
read and the declarations it gave, and each of these operations has `chosen`
with the name of the decision.

The choice is an edge from the decision to the step. Tracing, effects, states,
evidence of claims, removal and the check for cycles follow it like an input. Reuse does
not: a run is about its recipe and inputs, whoever asked for it. So a new decision
that names the same steps leaves them current without running them.

Values written inside a chosen step rest on the choice as well, although no operation makes
them. `Graph.step` gives the step for both kinds of data, and `Graph.needs` what they
follow from. Otherwise such a value used elsewhere would stay current after the step was dropped.

`Links.steps` compares on request, like everything else here. The digest of the
decision has to be the one that was read, and every step has to be declared as it was
then, by this decision or by hand. So a step has one owner at a time. A decision takes over a
step whose former owner no longer names it, even if nobody read that yet, so two can
exchange their steps. If the former one comes back, its steps are declared again. This gives two states:

- `not followed`: the decision is up to date, but its steps are not declared, could
  not be, or were changed or removed since.
- `no longer chosen`: the decision is up to date and does not name this step, or
  is itself no longer chosen. What uses such a step is `unsupported`.

While a decision is out of date its steps are `waiting`. Declaring a step by hand
clears `chosen`, and it stands on its own from then on. A decision that names such a step only
compares it, and never writes to it.

A decision may not declare anything that it rests on itself. It would change its own
reason, be asked again and possibly never settle.
## Changes from several machines

`.praxic/changes` has one file per change, in folders of 1000: change 1234 is `changes/1000/1234`. `changes/0/0`
is the SQLite database that the study started with, and the others hold the SQL statements of one `edit` block each.
Each begins with its id, which is a checksum of the rest, and names the id of the change before. A file is
complete before it gets its name, and is **never changed, replaced or deleted** afterwards.
Nobody opens a SQLite file that another process writes, so SQLite's locks and
journals do not matter.

Creating a folder opens no race: making it twice is harmless, nobody ever removes one, and which change counts
is still decided by the link. Whoever links a file also asks the disk to confirm both folders.

`.praxic/copies` has a full copy now and then, such as `64-ID-CHECKSUM.db`, where the ID is that of change 64.
It spares readers the changes before it. The newest two are kept, and none is needed. The checksum covers the
number, the ID and the bytes, so a damaged copy, or one of another state or study, is ignored.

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
  A different id stops the reader. A failed stat or a read error can clear up, so
  the reader asks again for up to five seconds. If it still cannot check the file, the error
  names the change. A miss just beyond the last known change can still mean we are up to date.
- **Files are missing in a copy of the study.** Whoever opens a study lists all numbers. If one is missing after
  the full copy that we start from, nothing can be read. If it is before that, everything can be read, but
  no change is accepted. If we have a sound full copy of a change that is not there, the last changes are missing.
- **A file looks damaged.** An empty or short read can give a wrong checksum or even a wrong id.
  Read the file up to three times before reporting damage. A complete change with a valid
  checksum and another id is refused immediately. `verify` reads all changes.

Saved, confirmed by the disk, and tidied up are three things. After the link the change
is saved, and no later problem may say otherwise. If the disk does not confirm the
directory, the error says that the change was saved but may not survive a power
failure. If one attempt to link had an unclear outcome, no later error can prove that nothing was saved, so then the
error says that we cannot tell. Problems with full copies and temporary files are ignored.

Processes of one machine also take turns, through an abstract socket name in the memory of their
kernel. A long block leaves a note, `changes/.next`, that asks others to wait up to 10 seconds. Without it, a change
that takes a second might never get through while others are busy. Both
only save repeated work, so if one is not possible, everything goes on without it.

A method with `@change` can run again after a conflict. So it may only change records and
files that are harmless to write twice. If a person vouches for something, take what they could see
before the method, and refuse inside it if that changed, as `judge` does. Statements must do the same on every machine:
no random values, times or paths computed by SQL. `execute` refuses those that could differ, and `RETURNING`. Moving and deleting files needs
[the claim](../../docs/architecture.md#the-workflow-manager).

SQLite itself tells us which statements write: the private database is read-only, except while
`execute` records a statement. So a write that others would not get cannot happen unnoticed.

A study in format 9 to 15 is read from `study.db` without touching it, also if a
write was interrupted. The first change saves it as `study-format-N.db` and as `changes/0/0`,
and leaves a `study.db` that older versions refuse. With older writers excluded,
Praxic checks the last old state for active pools and unread reports again
before publishing the first change. If that check reads another machine's
completed upgrade, use it. All of that happens before the `edit` block starts, so the block sees
what others have changed since. A call that is refused or changes nothing leaves the study as it was. If an older version still
wrote to `study.db` after `changes/0/0` was there, that state is kept under another name and an error says so.

### To add a table or a column

1. Add the statements that lead from the last format to the next one to `STEPS` in `records.py`, such as
   `17: "CREATE TABLE notes (...) STRICT"`. New studies and the first change to an older one make them. A comment
   goes on its own line before a statement, never behind the last word of `ALTER TABLE`.
2. Until that first change the table is missing, also in a study that you can only read. Ask `records.has("notes")` first.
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
other inputs. [Run history](../../docs/architecture.md#finding-old-runs)
can still describe a command after this graph no longer has a use for it.

A result is up to date if its run matches the present recipe and inputs, apart
from ignored ones, and everything above it is up to date. A run of a judgment or proof
also has the digest of the claim, text and Lean statement together, and must
match that too. Its entry `judged` tells the text from the Lean statement, for
the claim and for the claims among its inputs. Older runs have no such entry. This is computed when
asked. No edit has to mark anything, and undoing an edit restores the state.
