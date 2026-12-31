# How the graph works inside

What other modules can rely on is in [promises.md](promises.md) (and why the
graph exists is in [goal.md](goal.md)). How the parts of
Praxic work together is on the [project page](../../docs/architecture.md).

| File | Role |
| --- | --- |
| `records.py` | The three kinds of records, in memory and in SQLite |
| `graph.py` | Declaring, tracing, and whether results are up to date |
| `links.py` | Which output depends on which input, worked out from rules |
| `select.py` | The language for choosing data. It parses conditions and knows nothing of the graph |

## Three kinds of records

A study consists of **data**, **operations** and **rules**. `study.db` has one table for
each. `digests.db` next to it is only a cache for the digests of files. The table `imported`
is no part of the graph. It keeps what imports brought, for
[the next import](../../docs/architecture.md#copying-between-studies).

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

## Runs and states

An operation that happened has the digest of every input, also of ignored ones, and
where it ran or who judged. Results point to it, and name the claims that allowed
other inputs. That is all the history there is.

A result is up to date if its run matches the present recipe and inputs, apart
from ignored ones, and everything above it is up to date. A run of a judgment or proof
also has the digest of the claim, text and Lean statement together, and must
match that too. Its entry `judged` tells the text from the Lean statement, for
the claim and for the claims among its inputs. Older runs have no such entry. This is computed when
asked. No edit has to mark anything, and undoing an edit restores the state.
