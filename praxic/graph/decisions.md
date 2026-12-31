# Decisions about the graph

Decisions that affect more than the graph are in the
[project log](../../docs/decisions.md). The numbers are shared.

What guides the design is how well dependencies can be traced, and how far they can be
trusted.

## R2. Two kinds of nodes, and templates outside the graph (2026-12-25)

The graph holds data and operations. A template is not a node. The same solver on
two matrices is two operations, because they mean different things.

## R3. A claim covers an input (2026-12-25)

"Threads do not matter" and "the solver is correct" are claims, and claims are
data. The edge stores which claim tracing follows instead of the input. The rule
for finding assumptions stays: go back until nothing produces the data. We
rejected a reason written on the edge, because it could not be proved, judged or
limited to one output. We also rejected separate objects that cancel an
assumption, because every search would have to look for them. R15 replaces how
this is stored.

## R4. The reasoning is an input of a judgment (2026-12-25)

A judgment is an operation whose reasoning is data without a producer. So the
operation itself is never an assumption, exactly as with a command and its code.
A changed input needs a person or an agent to confirm the claim.

### A judgment counts for the words that were judged (2026-12-31)

A claim could get a new text, by hand or through another import, and stay `current`
under the name of someone who never read it. Every judgment and proof since the
first study format has stored the digest of the claim it was about, but nothing compared
it. Now the claim counts like an input. So this needs no new format, and
judgments in existing studies are checked exactly: those whose claim was reworded
since need review, and all others stay as they are.

Repeating a `judge` call is still no new look. It counts as one if the caller gives
words other than those judged before. A correction of a typo also needs a
`confirm`, because Praxic cannot tell which words matter. We rejected storing the
words a second time, and marking all older judgments as unknown.

That digest is of the text and the Lean statement joined by a line break. So the last line of
the text could move into the statement unnoticed, and a guess about the border could
take a repeated call for new words. A judgment or proof now also records the digest of
the text and the Lean statement of each claim it is about. It is one more entry in the facts of
the run, so the format stays the same and commands that read a claim get the same bytes.
Keeping the text digest for each cited Lean claim lets `check` compare unchanged
claims without opening their files. Check the boundary between the two parts
during signing too, since the combined digest can stay the same during an edit.
For an older record, words that fit several pairs of text and statement ask for a review. That is the case if the
text or the statement has more than one line. If both have one line, we assume
that they were judged as they are, because otherwise every older claim with a Lean statement would need
a review. A repeated `judge` call that fits any reading signs nothing.

The assumption `meaning:CLAIM` of a proof now quotes the theorem, the claim and its Lean statement.
It also quotes the Lean statements of exported claims in the theorem's type.
Lean can print `@Through Praxic.bound` as `Through`. Follow constants from the
type through definitions, keeping those used only by the proof separate.
For generated theorem and axiom claims as well as meaning assumptions, keep
Lean's explicit form when it differs. Otherwise changing an implicit argument,
instance or universe level could leave a judgment current. At the next `prove`,
judgments that relied on shorter statements need review. Revisit if long
statements become hard to inspect.

### Nobody signs what they did not see (2026-12-31)

`judge` declared the claim in one transaction and recorded who judged in a second.
Two agents could end up with one's conclusion under the other's name. Now it is
one transaction. `judge` and `confirm` first note what the caller did not give
but relies on: the words, the Lean statement, the evidence, the judgment, the program. If
any of it differs once the study is locked, they refuse and change nothing.
We rejected repeating the call on the newer state, because a person vouches for it. What
someone read before the call stays unknown, see [Deferred](../../docs/decisions.md#deferred).

## R5. Compare on request, store no log (2026-12-25)

A result stores where it came from. Whether it is up to date is computed by
comparison. The alternative, marking everything after an edit, has to notice
every edit and clear the marks correctly. Earlier runs stay as a cache until
`clean`. Checking hashes changed files again. Revisit if that becomes slow.

## R8. Kept from the old log (2026-12-25)

- **SQLite in the standard library** (D57). A graph service or a compiled engine
  adds a dependency without a measured need. Tracing 100,000 chained operations
  took about a second in the first prototype. Revisit if traversal gets slow.

## R15. Whether an input matters belongs to the operation (2026-12-27)

A claim used to cover an input. A cover on a template was copied to each
operation, an operation could not differ from its template, and a claim about
one version of a program silently counted for the next.

"Threads do not matter" is not a fact about the number 8. It is a fact about what
a program does with it. So each operation has a **map**: which output depends on
which input. The template has the general map, and an operation can replace
single squares of it. People only write statements with their claims, and Praxic
works the map out from them.

- **A square is yes or no.** Either the output depends on the input or it does not.
- **An operation's own statement replaces the template's**, also after its claim
  stopped counting. The result is then stricter and never looser.
- **You say what a claim was made for.** Editing that program or the command stops
  the claim until someone confirms it. Praxic asks, because it cannot know which
  input is the program. Repeating the statement in a script does not renew it.
- **A claim never counts for its own evidence.**
- **A claim that is outdated stops allowing reuse.** One that only vouches never
  allows it, and withdrawing it makes results `unsupported`.
- **Removing a template means no new operations.** It stays for those that use it.
  We rejected copying its statements into them, because the copies would lose
  where they came from.
- **A variable that never matters is a shortcut**, `praxic.irrelevant`. It writes
  ordinary statements of the operation.

We rejected knowledge stored on the variable, because the same number can matter
to one program and not to another. We rejected storing the finished map, because
copies go wrong, and working it out costs about as much as reading the old
copies: about 2.5 seconds to check 20,000 chained operations. Revisit if that
gets slow.

Studies of an earlier format cannot be opened. Run their script again.

## R16. Three kinds of records: data, operations and rules (2026-12-27)

The graph had nine tables. The researcher found it too much: a graph that is a
preview of the execution, runs and results stored next to it, and a separate
structure that says which input matters. A software engineer they trust said that two
or three types should be enough, but not how. We tried it as an experiment, and the
researcher accepted it as the better solution.

- **A run is an operation with contents in place of names.** The graph and its
  execution need the same fields, so they share one table.
- **A template is data**, because the vision says that the program itself is data.
  Its command is stored in the study itself. For a while it was a file in `blobs`, and one lost
  file broke the template.
- **A result points to the operation that happened**, as other data points to a file.
- **A rule stays a type of its own.** We first tried two types, with "this input does
  not matter" as an operation on the claim and the program. It worked, but Neon,
  asked as a judge, showed that this only hid the third type: in names that
  nobody may see, and in a sentence that had to be parsed.
- **SQLite stays**, for transactions. The declared graph is held in
  memory, because following names there is simpler and faster than SQL.
  Neon advised against this copy, because it caused most bugs of the
  experiment. We kept it with strict rules (see the
  [architecture](architecture.md#the-graph)), because
  checking 20,000 operations takes about 1 second instead of 5.
- **Digests of files are in a file of their own**, `digests.json`. It is only a
  cache and can be deleted. In the study, looking at it would count as a change.

Neon judged four versions, and advised to merge the last one after a few small
fixes. They are made, but it has not looked at them. The main one: if another process
changes the study while a run is being planned, for example withdraws a claim, Praxic plans again
before it reuses anything. A template still needs a prefix, `template NAME`, to share a
table with other data.

What it costs: SQLite no longer refuses a reference to data that is not there, so
`Graph` has to. Opening a study reads the whole declared graph, about 0.2 seconds for
20,000 operations. The code is hardly shorter.

We rejected a graph database. It stores nodes and edges, but the difficult
part is comparing what was declared with what happened, and it does not help there.
We rejected naming each operation by the hash of its inputs, as Nix does. Two
measurements with equal inputs would become one.

[R71](../../docs/decisions.md#r71-several-machines-change-a-study-through-numbered-files-2026-12-30)
replaced the shared SQLite file.

Look at this again if opening a large study gets slow. For formats before 9, run the study script again.

## R19. Skip redundant cycle checks on unchanged or leaf operations (2026-12-27)

Checking acyclicity used to walk every upstream node and sort them on every
`use` and `judge` call, making deep chains quadratic both on first declaration
and when re-running a study script. Now `_require_acyclic` skips outputs that
have no downstream users, and `use` and `judge` skip the check when the
operation's inputs and outputs did not change. A new cycle can only enter
through a changed edge whose output already feeds another operation.

We rejected keeping a persistent topological order, because rebuilding it on
edits is complex and this simple guard already keeps chain declarations linear.
Look at this again if large studies frequently rewire interior nodes of deep
graphs.

## R39. Show a built program once in a trace (2026-12-28)

A reader saw the same executable as a build result and as an undeclared
program. Compare the recorded program digest with the full digest of the
input staged at that path. If its build appears in the trace and the bytes
match, keep just the machine in the environment list. On a mismatch show
both digest prefixes. Searching the whole trace for equal bytes could hide
an unrelated program. Revisit if workers start recording programs launched
inside scripts.

Review on 2026-12-28 found that a changed template could give the program's
old path to a different input. Use the template's file names only when the
run's recipe matches. Otherwise show the recorded path and digest. A repeated
line costs less than attributing the run to the wrong build.

## R55. Classify effects across all paths (2026-12-29)

Use the shortest path to decide which results to show at a given depth.
Check all paths through actual inputs to decide which values can change.
Looking only within the limit can mistake a shortcut through a judgment
for the only path. Revisit if the full forward walk makes short queries
expensive.
