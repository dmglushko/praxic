# Decisions

One short entry per choice: what, why, and when to look at it again. The records
before the redesign are in the Git history up to `d46973f`.

## R1. Declare inputs and outputs, do not discover them (2026-12-24)

Researchers declare what each command reads and writes. Weeks of work on tracing
file access did not give reliable dependencies. Running in a directory with only
the declared inputs catches most forgotten files. Lean is the exception, because
it reports exactly what a proof used.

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

## R5. Compare on request, store no log (2026-12-25)

A result stores where it came from. Whether it is up to date is computed by
comparison. The alternative, marking everything after an edit, has to notice
every edit and clear the marks correctly. Earlier runs stay as a cache until
`clean`. Checking hashes changed files again. Revisit if that becomes slow.

## R6. A new, smaller workflow manager (2026-12-25)

The old pool had about 8,000 lines, most of them for receipts and an event
journal that could be replayed as evidence. We kept shared workers, placement on
cores, memory and GPUs, several nodes, Slurm, time limits and recovery from lost
workers. Files with atomic creation replace the journal.

We dropped tasks created during a run, NUMA placement, larger memory after a kill,
budgets and shared work between studies. The first is the one we expect to need
again. See [what does not work yet](limitations.md).

## R7. Trust honest agents (2026-12-24)

Praxic protects against mistakes, not against cheating. There is no signed
inventory, no replay by an independent checker and no sandbox. The record
formats of the old evidence store are gone, and old studies need an old version.

## R8. Kept from the old log (2026-12-25)

These choices survived the redesign, and their reasons still hold.

- **SQLite in the standard library** (D57). A graph service or a compiled engine
  adds a dependency without a measured need. Tracing 100,000 chained operations
  took about a second in the first prototype. Revisit if traversal gets slow.
- **SHA-256** (deferred BLAKE3). It needs no dependency. A change would rename
  every stored file, so do it only if hashing dominates a real study.
- **Lean checks the argument, not the data** (D12, D15). A theorem holds under its
  assumptions, and measured values and unproved claims remain visible as such.
- **Coordination through files** (D34). Nodes of a cluster often share only a
  filesystem, and SQLite locks are unreliable on network filesystems.
- **No scientific verdict from a change** (deferred ideas). A changed input tells
  us that a judgment needs review, not whether the conclusion survives.

## R9. Limits have their own page (2026-12-25)

Missing features used to hide in the decision log as deferred ideas. They now
stand in one [list](limitations.md) for users, with the workaround and a pointer
to the old implementation. The log explains choices.

Changed on 2026-12-27: ideas and worries from discussions that we postponed on
purpose are listed under [Deferred](#deferred) again. The list of limits is for
what a user runs into, and many of these are not that.

## R10. Short text by default, everything as JSON (2026-12-25)

Agents are the main users, and they pay for every line they read. A trace of the
small example took over 300 lines of JSON and now takes about 40 lines of text.
`--json` keeps the complete answer for programs. The guide ships inside the
package, because an agent often has only the installed command. We rejected a
server or a separate agent protocol, since every agent can run a command.

## R11. Field studies return with the same assignments (2026-12-25)

The four field studies test whether a fresh agent can use Praxic and hand its
work to another one. The redesign removed them with the old interface. They are
back with unchanged research questions, so results can be compared with those of
21 December. Only the harness changed.

## R12. What the field studies changed (2026-12-25)

Four studies ran on the first version of the redesign. Their problems led to
these choices.

- **Two files never share a name.** An automatic file name could equal one set in
  the template, and one input silently replaced the other. `use` now refuses this.
  We rejected picking another name, because the command might rely on it.
- **Cores, GPUs, nodes and ranks are part of the recipe.** They set thread limits
  and what the command can see. Say "threads do not matter" with an input and
  a claim, as before. Memory and time limits do not count.
- **Commands get the caller's `PATH`.** A short fixed path looked cleaner, but a
  shell script then found another Python than a direct command.
- **Looking never writes.** `plan` used to bind reused results, and a read-only
  study could not be opened at all.
- **A claim without support is `assumed`.** It was `current`, which reads like
  established.
- **Folders of inputs.** Each member is an input of its own, so tracing, covers
  and reuse need no new rules.
- **Import copies a study under a prefix.** Links to a live study would need its
  files and its version at every check. A copy keeps one database per study.

## R13. Data is contents, and the template says path or value (2026-12-27)

Data used to be a file or a JSON value, and that kind decided whether a command
got a file name or the contents. The digest did not show the difference. A value
`4` and a file containing `4` counted as the same input although the command saw
other arguments, so Praxic could reuse a wrong result.

Now all contents are files, some of them kept by Praxic, and the template says
`{name:path}` for a file name or `{name:value}` for the contents. This follows `path` and
`val` in Nextflow. As a consequence, results can be passed as values.

We rejected types such as numbers and text. Praxic would have to parse contents
that only the program needs to understand. The number of cores is the one
exception, because Praxic reserves them. We also rejected a default, because a
program that accepts any text would silently use the file name as the value.

What a file is called in the run directory is the subject of R14.

Studies of format 1 cannot be opened. Run their script again.

## R14. A file name counts only if the template asks for it (2026-12-27)

A program can use the name of a file as well as its contents. Praxic must not
reuse a result if a name that the program saw has changed. But most programs do
not care, and then a renamed file should not run again. So the template chooses for each
input:

| In the command | The program sees | The name of your file |
| --- | --- | --- |
| `{x:path}` | `x` | Does not count |
| `{x:path=NAME}` | `NAME` | Does not count |
| `{x:path:own}` | The name of your file | Counts like the contents |

- **A name that does not count is hidden.** This needs no claim and no trust,
  because the program cannot use what it never sees. Praxic never shows a name
  and ignores it, except under a claim that the whole input does not matter.
- **The template chooses, not the data.** Whether a name matters depends on the
  program that reads it.
- **Without more, only contents count.** At first the name always counted, which
  made every template with two similar inputs set names. We then debated the default.
  Claude, Astra and Neon ended at "no default, always write one of the last two forms".
  The researcher chose the first form as the default, because it is shorter and
  equally safe for reuse. Path or value still has no default (R13).
- **The file is called like the input**, without an ending. We rejected keeping
  the ending of the original, because the program would see it while Praxic
  ignores it.
- **What Praxic keeps has no name of its own**, so `:own` refuses it. We rejected
  using the name of the data, which nobody chose as a file name.
- **One way to set a name.** `inputs` and `-i` in a template are now only for
  inputs that the command does not mention.
- **Files in a folder are named one by one**, and these names count. A list of data
  used to take the names of the data, which was one more hidden rule.

Open concerns:

- A program may need an ending, or fall back to a default when it cannot read a
  name. The first usually fails loudly. The second can give a wrong result without
  an error, for example a program that takes the station from `station-042.csv` and
  otherwise assumes station 1. The guide warns about it, Praxic cannot detect it.
- Agents may write `:own` everywhere to be safe, and then rerun too much.
- "The program sees the name, but it does not matter" cannot be said yet. See the
  [limitations](limitations.md).

Look at this again if field studies run into one of these. The alternatives are
to require a choice each time, or to let the name count by default.

Studies of format 3 cannot be opened. Run their script again.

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
- **SQLite stays**, for transactions and locks. The declared graph is held in
  memory, because following names there is simpler and faster than SQL.
  Neon advised against this copy, because it caused most bugs of the
  experiment. We kept it with strict rules (see the
  [architecture](architecture.md#the-graph)), because
  checking 20,000 operations takes about 1 second instead of 5.
- **Digests of files are in a database of their own**, `digests.db`. It is only a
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

Look at this again if opening a large study gets slow. Studies of an earlier
format cannot be opened. Run their script again.

## Deferred

Things we talked about and left for later on purpose, with the worry behind them.
Remove an entry when it is decided, and add a decision if it needs one.

- **Exact inputs** (2026-12-27). A third answer besides yes and no: "this input must
  be exactly this one, and no claim may ever excuse it". Left out to keep the map
  a plain yes or no. `depend` on an operation covers most of it.
- **Storing the finished map** (2026-12-27). Seeing the map is useful, and a stored
  one could make large studies faster and searchable with SQL. Today it is
  computed each time. If we store it, it must be possible to rebuild it.
- **Equivalent versions** (2026-12-27). "Version 2 gives the same as version 1" is
  about two contents, and a yes or no per input cannot say it.
  See [limitations](limitations.md#equivalent-versions).
- **Close enough for one reader only** (2026-12-27). A rounding error can be fine for
  a plot and wrong for the next solver. A claim now holds for an output, whoever
  uses it. Until then, make two outputs or override the operation.
- **Changes that only matter together** (2026-12-27). 1 with metres and 100 with
  centimetres are the same length, but each input alone matters.
- **Settings inside a file** (2026-12-27). If the number of threads is a line in a
  configuration file, a claim can only be about the whole file. Make it an input.
- **Runs that contradict a claim** (2026-12-27). If two runs differ only in an
  ignored input and give other results, Praxic does not point it out.
- **Which input is the program** (2026-12-27). Praxic has to ask what a claim was
  made for. A template could name its program and make that the default.
- **Who confirmed** (2026-12-27). Confirming a claim without a judgment, after its
  program changed, leaves no name.
- **Imported withdrawals stay** (2026-12-27). If a claim is restored in the original
  study, importing again does not restore it here. Nothing records whether the
  withdrawal came from there or was made here. Until then, call `praxic restore`.
- **An error caught inside a larger edit** (2026-12-27). In Python, a failed step inside
  `with study.edit():` that you catch can leave half of its changes. Let the error
  end the block.
- **Confirming a claim after an operation changed its program** (2026-12-27). If a rule was
  made for one program and a clone uses another, `confirm` does not renew it,
  because it looks at the data named in the rule. Say the rule again with
  the new program.
- **Several processes that run or clean at once** (2026-12-27). One can remove a batch
  directory that another still uses, which then stops with "No such file". This
  is older than R16. The record stays right. Run again.
- **A preview needs write access** (2026-12-27). `--preview` locks the study for a moment, so
  it fails if you may only read. Copy the study.
- **Whether the tests cover what the graph is for** (2026-12-27). The researcher worries
  that there are many tests, but that nobody wrote down the cases that should
  guide the design of the database: how well dependencies can be traced, and how
  far the answer can be trusted. Left open until we agree on a list of such cases.
  Until then, passing tests do not show that these cases are covered.
