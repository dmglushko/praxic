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
assumption, because every search would have to look for them.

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
to the old implementation. The log only explains choices.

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

A file keeps its own name in the run directory, unless the template sets one. The
name is part of the input, like the contents, because a program may use it. The
folder is not, because the command never sees it. We tried to call every file like
its input, so that only contents count. That is less strict: it hides the name
from a program that needs it. The cost is that a renamed file runs again, and that
templates must name inputs that would clash. This may change if it is a nuisance.
The name is stored per input and not in the recipe, so a claim that an input
does not matter also covers its name.

Studies of format 1 cannot be opened. Run their script again.
