# Decisions

One short entry per choice: what, why, and when to look at it again. The records
before the redesign are in the Git history up to `d46973f`.

A decision about one module is in the log of that module:
[graph](../praxic/graph/decisions.md) (R2 to R5, R15, R16, R19, R39) and
[workflow manager](../praxic/workflow/decisions.md) (R6, R20, R22, R31, R34 to R36,
R40, R42 to R44, R46 to R50, R57). Part of R8 is there too.

## R1. Declare inputs and outputs, do not discover them (2026-12-24)

Researchers declare what each command reads and writes. Weeks of work on tracing
file access did not give reliable dependencies. Running in a directory with only
the declared inputs catches most forgotten files. Lean is the exception, because
it reports exactly what a proof used.

This is how we do it today, and no promise. Full automatic discovery might partially
replace declarations, if it worked.

## R7. Trust honest agents (2026-12-24)

Praxic protects against mistakes, not against cheating. There is no signed
inventory, no replay by an independent checker and no sandbox. The record
formats of the old evidence store are gone, and old studies need an old version.

## R8. Kept from the old log (2026-12-25)

These choices survived the redesign, and their reasons still hold.

- **SHA-256** (deferred BLAKE3). It needs no dependency. A change would rename
  every stored file, so do it only if hashing dominates a real study.
- **Lean checks the argument, not the data** (D12, D15). A theorem holds under its
  assumptions, and measured values and unproved claims remain visible as such.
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

### Show pending work beside freshness (2026-12-29)

Status recommended running a compiler that was already running. Show
queued or running work alongside collected results and failures in
`status`, `check`, `plan` and `show`. Let `list` select either freshness
or progress. Replacing a freshness state with “running” would hide a
current result during a retry. A name match alone cannot say which
inputs a worker has. In plans and dry runs, also flag unreadable pools
and matching workers whose lifetime cannot be verified from local files.
Revisit if we need to compare inputs before collection.

### Preview a Slurm request without reserving work (2026-12-29)

Two agents had to reconstruct the job request by hand. Build the same
allocation and argument list for preview and submission, using a placeholder
for the future pool ID. A dry run uses only collected results. Contacting
Slurm for a test submission would prevent planning off cluster, and
auto-collection could acknowledge a failure. A judge saw a finished
command in a preview that real submission collected and skipped. Identify
publications still awaiting collection and state the preview's basis in
both formats. Revisit if sites provide a reliable way to check limits
without submitting.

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
| `{x:path}` | `in-x` in new templates (R37) | Does not count |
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
- **The name comes from the input port** (see R37). We rejected keeping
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

## R17. Goal, promises, contracts and tests have fixed places (2026-12-27)

Agents forget chats and saw what the code does, but not what it is for. The
project now follows the `project-structure` skill. The goal and the promises
have a file each, the graph and the workers have a contract, and a scenario or
contract test names the promise it checks.

`vision.md` became [the goal](goal.md), and `requirements.md` became
[the promises](promises.md). How the graph works inside moved from the architecture
page to its own. The graph and the workers
became packages, so that their contract and decisions lie next to the code. Other
modules get a contract when others rely on them. Tests that check no promise
directly are unit tests, and agents may change them.

We rejected a goal for each module, because it would repeat this one.

## R18. Parallel standard-library test runner and fast-test discipline (2026-12-27)

Running the full suite sequentially with `unittest` or `pytest` took about
23 to 25 seconds on a 16-core machine and slowed down iteration.
`python3 -m tests` now discovers and runs tests in parallel using only the
Python standard library, keeping class and module fixtures grouped while
fanning out independent test methods. It defaults to at most 4 workers per run
(overridable with `-j`), because several agents often run the suite on the same
machine at the same time. Related graph and worker speedups are recorded in
[graph](../praxic/graph/decisions.md) (R19) and
[workflow manager](../praxic/workflow/decisions.md) (R20).

We rejected requiring `pytest-xdist`, because Praxic keeps zero runtime or test
dependencies beyond Python 3.11+. Plain `unittest discover` and `pytest` stay
supported. Look at this again if the suite grows to need test sharding across
machines or per-test resource budgets.

## R21. Praxic does not prescribe how to do research (2026-12-27)

Agents can overstate a result, or do something else than they were asked. We considered
three requirements against this and rejected them:

- **Every conclusion names the cases it holds for.** The trace already leads to the
  cases it was tested on, and some research has no test cases.
- **Every study records the request and what counts as success.** Success is often hard
  to define beforehand. Who wants it can write it in a file or tell the agent.
- **Every attempt is kept.** An agent that wants to delete something can do so, and we
  build for honest ones.

They would force a structure that does not fit every field. Instead, a second agent
judges the study and reports to the researcher. Praxic makes that easy, but does not
enforce it.

## R23. Reserve an operation before submitting it (2026-12-27)

Two agents submitted the same measurement within milliseconds. Both jobs ran
and directory order chose the value. A study now locks batch changes on the
login host through registration of the job IDs. Workers run outside this lock.
Other clients get a retryable error. A local launcher registers before letting
go so a collector cannot remove its batch before the first heartbeat.

An uncertain submission holds its reservation until Slurm or the researcher
confirms the outcome, as described in the workflow manager's R31. Refuse overlapping
batches before importing either. Picking the latest result
would still hide a repeat. Since [R65](#r65-several-machines-change-a-study-through-numbered-files-2026-12-30)
this also holds between login hosts.

### Manage a local run on the host that started it (2026-12-29)

A login node archived an idle local pool on a compute node because it
could not see the process. Stop before changing a study with a visible
local run elsewhere. Name its host and allow recovery of one pool with
`--confirm-ended`. Use a heartbeat for progress only. A timeout cannot
prove that a process has stopped. Open the study read-only for
`status` so even the digest cache stays untouched. Since R65 such a run
only holds its own operations, and the rest of the study can change.

### Publish ownership with the work (2026-12-30)

A delayed directory listing and launcher lookup let a reader report success
and archive an idle worker's pool. Put the process identity in the manifest.
Refuse changes if neither scheduler nor process ownership is visible. An
empty directory cannot prove death. Require complete option names because
`--c` once authorized `--confirm-ended`. Keep the low-level graph out of
active pool edits and stop read-only edits before storing bytes.

### Keep the names of active pools outside the listing (2026-12-30)

A stale listing let another client start the same operation twice.
Record pool IDs under the study lock before launch and retire them only
after archive. Check named pools even when absent from the listing.
An in-memory list would miss fresh clients. Keep discovering older
manifests and adopt them on the next batch change. A directory link
count lagged after a real cluster archive and cannot establish membership.
At handover, a first listing cannot prove the absence of an older pool
with no saved ID. Close and collect by receipt on the original version.
No worker setting changes.

A duplicate pool moved aside for inspection still held its reservation.
After the user confirms the moved ID, check for live jobs and probe the
directory by exclusive creation before retiring that ID. Do not infer
that a missing directory means the worker stopped. Rebuilding the whole
list could discard unrelated reservations. Revisit if pool recovery needs
to preserve job identities even after a directory is lost.

## R24. A batch has a lasting outcome (2026-12-27)

Slurm reported success after a command failed and after a worker stopped
early. The only report of the problem disappeared on the next collection.
Keep the final report and logs together by batch ID, including on automatic
collection. Return a nonzero exit code until a reported batch succeeds.
Polling by ID lets a second agent check the outcome after the first left.
Check all selected jobs before importing, then finish the imports before
archiving. This keeps failures visible on retry if another import fails.
Report known IDs after a partial submission. Batch changes stay outside
graph edits (R30). Report every failed and uncertain batch in one error.
Keep a reminder until the outcome reaches the caller, even after archival.
A duplicate notice after interruption costs less than a silent repeat.
Listing all previous failures on every poll would hide new work. Revisit
retention if the logs become expensive to keep.

### Use one outcome for the whole pool (2026-12-29)

The guide let Python callers miss failures after `add`. Derive `succeeded`
when returning a report, including on an archive read. The CLI uses the
same answer. Keep operation lists per batch because a correction can
reuse a name and a merged list could hide the first failure. An addition
can finish before its pool does. Reviewers missed most of a pool by
counting only its first batch. Also count operations by state across
all batches when the pool has additions. Each retry counts separately.
Derive these totals when reading reports so they work on old archives too.

### Let a user service own long runs and collectors (2026-12-30)

Two collectors in terminal sessions died with the agent that started
them. Finished work waited two and a half hours. Show how to start a
service and poll the named pool to completion.
The host already manages service lifetime, logs and logout policy.
Revisit a Praxic supervisor if sites without a service manager need it.

## R25. Report GPU reuse across partitions (2026-12-27)

Asking for a different queue appeared to give a new timing, but submitted
nothing. When a partition is explicit, show it and the previous partition
if they differ or the previous one is unknown. Keep these warnings on
automatic collection. Record what Slurm actually assigned and offer
`submit --fresh` for a deliberate repeat. Each named repeat must run even
if another operation in the batch would match. Including a queue in every recipe
would repeat ordinary work on scarce GPUs and would still miss differences
within a queue. The benchmark declares and checks its device. Revisit if
Praxic gains a way to ask for a particular model and verify it directly.

### Limit partition comparisons to requested results (2026-12-30)

Repeated warnings on CPU diagnostics named old GPU ancestors several
steps away. Compare requested measurements at submission and addition,
including reuse with no new job. Keep warnings for actual reuse discovered
on workers. A CPU reader alone says nothing about a new GPU measurement.
Revisit if a study needs to enforce one device throughout its graph.

## R26. Check for missing sources on transfer (2026-12-27)

Copying only `.praxic` passed verification but left a study without its
source files. `verify` now lists missing sources and fails for an incomplete
copy. It still leaves freshness to `check`, since editing an input is a
normal part of research. Restoring an old stored input automatically could
hide a newer one. Revisit when studies have a portable export format.

### Report the names and hashes of exported bytes (2026-12-30)

Reviewers guessed which datum each filename belonged to, then looked
up hundreds of hashes separately. Return expected file hashes by data
name beside the existing file map, even for missing or changed exports.
For a claim this covers the exported text. The graph also counts its
Lean statement, which made a freshly saved text fail its own check.
Avoid writing an extra manifest into a directory chosen by the user.
Revisit when a review must carry the graph and its run records too.

## R27. Capture module settings in the template (2026-12-27)

The compiler was on the search path but CMake could not see the module's
libraries. Let a template name variables to save at declaration and include
their values in the recipe. A worker gets the same settings even if the
submitting shell changes. Passing through the whole environment could expose
credentials and make unrelated changes repeat expensive work. Revisit if
real builds need module initialization beyond named settings. For those,
keep a declared setup script.

## R28. Label the largest process RSS (2026-12-27)

One parallel build reported 832 MiB while its batch step reached about 1851
MiB. Linux [process accounting](https://man7.org/linux/man-pages/man2/getrusage.2.html)
does not give the simultaneous total. Call the measurement
`max_process_rss_mib`. A sampled sum
can miss peaks and count shared pages twice. A job-wide figure includes other
work. Neither should be presented as one operation's peak.

## R29. Inline JSON strings are text (2026-12-27)

The tracer study could supply numbers inline but had to name a device string
separately. Keep the distinction the caller already made. `device=gpu` refers
to data, and `device:="gpu"` passes text even if that name exists. Python uses
`Text("gpu")` for the latter. A clone copies the bytes of an inline input
without guessing its type from its contents. Format 10 records which
bindings are inline (R33). Revisit if the graph ever needs
to distinguish types with identical contents.

On 2026-12-30 a worker passed `Text("abc")` to `value` and stored
`["abc"]`. The tuple wrapper also failed to match literal filters.
Make `Text` a string and use the marker only when binding an input.
Unwrapping the tuple in each caller would still miss nested JSON.
This removes the tuple's `.contents` attribute. Use `str(text)`.
Existing stored bytes stay as they were. Redeclare affected inputs.

## R30. Keep batch changes outside graph edits (2026-12-27)

Rolling back a collection could leave a successful archive with no result
in the graph. Refuse batch and file removal commands inside `edit()` before
they touch anything. Committing the caller's edit early would break its
transaction. Revisit if we can roll back filesystem changes and queued jobs.

## R32. Offer local GPUs explicitly (2026-12-27)

Several agents can share a laptop. Discovering a GPU says nothing about who
is using it, so a local worker only takes devices the caller offered through
`CUDA_VISIBLE_DEVICES`. When none are available, give an example in the error.
Since R48, local workers coordinate matching device identifiers across studies
for one user. Offering a device still requires checking with other users.

## R33. Read earlier study formats, write the current one (2026-12-27)

Format 10 records which inputs were given inline. Guessing from a name like
`a.device` broke shared inputs and could replace another source on clone.
Reading leaves a format 9 study as it is, so a copy can be inspected. The first
change marks it as format 10, and earlier versions then stop.

Only the study is readable across formats. On 2026-12-29 we removed what kept
the GPU study running while Praxic changed: collecting batches of earlier
versions, and warnings about workers that ignored settings. None of the 101
studies checked needed those warnings. Revisit the reader once no studies need format 9.

Format 11 (2026-12-30) adds the [state of the pools](../praxic/workflow/decisions.md#r57-keep-the-state-of-pools-in-the-study-database-2026-12-30).
Formats 9 and 10 can be read, and the first change upgrades them. A study with
open pools or unread failures of an earlier version refuses that change, because
only the version that wrote them can read them.

Format 12 (2026-12-30) is [R65](#r65-several-machines-change-a-study-through-numbered-files-2026-12-30).

## R37. Leave bare names free for a program's directories (2026-12-28)

Seven cluster jobs failed because their scripts needed directories named
like file arguments. Two of the files were a build script and a plan, so
a warning about archive endings would have missed them. An output argument
can collide the same way when the program writes it.

Use `in-x` for `{x:path}` and `out-y` for `{y}` in new templates. Prefixes
leave any suffix on the port intact. The original source name stays hidden
as in R14. Keeping basenames would clash for two inputs called `binary`,
and even keeping a source suffix would make renames count for reuse.
Folders, explicit names and outputs the program creates without an argument
keep their names.

Refuse a new automatic name that matches another input or output port,
even when the two actual paths differ. A script opening `in-x` by convention
could otherwise read `x` instead of `in-x` without any error. Require an
explicit name in this case. Picking another prefix could hide the same bug.
Check the 255-byte limit for each component after adding prefixes, before
a worker is requested. Truncating a name could introduce a new collision.

The template already stores the names its commands use. Keep a bare name
already stored for that port on redeclaration. Rewriting existing templates
would invalidate measurements. A new study made from the same script uses
the new defaults, so show the actual paths in plans and failure reports.
Choose explicit names for scripts that rely on them. Revisit if the
prefixes themselves conflict with common work directories.

This makes a declaration depend on what the study already holds. We looked at
removing it on 2026-12-29 and kept it: 204 templates in 55 finished studies
have bare names, and repeating their scripts would run GPU work again. Remove it
once nobody continues those studies.

## R38. Refuse unquoted shell operators in command strings (2026-12-28)

Four agents passed shell operators directly to programs. Some commands
succeeded but created no file. Catch common standalone operators, including
redirections with a file descriptor such as `1>>` or `2>&1`, before
saving the template and show a shell example. Never start a shell implicitly.
Quoted or escaped words and Python argument lists can pass an operator
literally. Attached characters in words such as `a>b` stay literal. Revisit
if real commands need more shell syntax. Existing records already contain
argument lists, so reading them needs no interpretation.

## R41. Finish the work before reporting a closed pipe (2026-12-28)

A judge reading a prefix of a large file got the right bytes and a Python
traceback. Restoring the default action for `SIGPIPE` let a warning kill
a local worker before it saved either result. Leave Python's signal
handling alone. The standalone CLI catches a broken pipe when writing
or flushing its output, redirects further writes to the null device and
exits quietly with status 141. Success could hide an incomplete report.
Clear a failure notice only after flushing the report. Revisit if the
CLI starts streaming progress while the study is changing.

## R45. Same goal and promises structure for modules as for the project (2026-12-29)

`CONTRACT.md` collapsed module intent and invariants into a flat list of
one-sentence promises, leaving out why a module exists and mixing current
guarantees with unbuilt plans. It also treated module interfaces like fixed
pre-AI team contracts, even though agents can update callers cheaply when a
better shape is found.

Modules now use the same `goal.md`, `promises.md`, `stories.md`,
`architecture.md` and `decisions.md` structure as the project root, creating
each file only when there is information that belongs specifically to it.
`promises.md` splits promises into Current and Planned sections, and module
promise tests live in `tests/<module>/promises/`. Anything an agent should not
change without approval goes in `goal.md` or `promises.md`; changeable shapes
go in `decisions.md`. This supersedes the single-file `CONTRACT.md` layout and
the rejection of module goals in R17 and R43.

## R51. Filter declarations before reading results (2026-12-29)

A study with 2,410 data items took 2,445 lines to list. Match names, template,
state and input contents directly so agents need no naming convention or
query language. A table groups the same selection by operation and shows
each output's state because reuse can supply only some outputs. Parse JSON
only for fields the caller requests and keep each number as written. A
float could turn a small measurement into zero. Refusing extra digits
also rejected common scientific output. Revisit if field studies need
filters on result contents.

## R52. Keep the arguments the worker launched (2026-12-29)

Save the argument list in the existing execution facts after expanding values,
file paths and any MPI launcher. Reconstructing it from today's template can
attribute a later command to an earlier result. Keep it out of recipe and
input digests. Revisit if long arguments make opening studies expensive.

### Let reviewers match recorded inputs to results (2026-12-30)

A short value or digest prefix helps people read a report, but cannot
identify a large file for an independent audit. Include the full saved
input digests by port in Python and JSON. Reading today's sources would
lose evidence after an edit. Revisit if large folders dominate reports.

## R53. Keep failures separate from freshness (2026-12-29)

A failed repeat can leave a perfectly usable earlier result. Keep the last
collected failure per operation with its batch and logs. Check the original
declaration, limits, inputs and result bindings before showing it. Updating
a small index under the batch lock avoids scanning past archives on every
read. Reusing an old notice as a mark would lose it as soon as someone
acknowledged the notice. Compare actual input contents. An input may already
have needed review when the command ran. Warn if the index fails and
continue collecting. An archive scan cannot reliably
rebuild collection order across overlapping pools. Revisit if we keep a
searchable history of attempts.

### Distinguish blocked steps from untouched work (2026-12-30)

Record which failure blocked each descendant in the same index. When a
result is absent, name the outcome in reports and counts. Keep an existing
result's state even after a failed repeat. A table gains a `last_outcome`
column only when needed. Relying on logs alone missed blocked steps, which
never had logs. Revisit the column if exports need a fixed schema.

An archived cause alone goes stale after rewiring or repairing one of
two failed parents. Follow unmet inputs to a current matching failure,
including a later failed retry of that parent. Keep the original cause
while it applies, otherwise show one remaining failure. Distinguish the
two batches in reports. Leave the archive alone. Revisit if users
need every independent cause in the same display.

## R54. Keep the chosen proof inputs (2026-12-29)

Only `export` records the choice of JSON fields in the Lean header. Use
the same source for the axiom and its dependency. For old exports keep
the original rule. A declared name like `solution:/n` wins, even if its
bytes are unavailable. Otherwise use the field. If both can be exported,
require a new export before checking. This narrow compatibility break
protects provenance. Neither equal numbers, earlier proofs nor missing
files tell us which input the author intended. Revisit if exports record
source identities separately from names.

### Require named inputs in Python (2026-12-30)

A list caused an attribute error in a template, an empty list silently
passed, and clones accepted some lists of pairs. Require mappings for templates,
uses, clones and filters. A list alone cannot distinguish a hidden input
from an extra file. Show a working example on error. Revisit if Python
gets a separate way to name hidden inputs.

## R56. Ask for the outputs of an operation by name (2026-12-29)

The researcher wants easier access without breaking scripts or existing studies.
Resolve an operation to its results when asking for data. Keep data names
first and require an explicit choice when a single value is needed. Picking
the first would make the answer depend on port order. Never expand a drop or
withdrawal. Keep both meanings visible in `show` when a template shares an
operation's name. Revisit if we add groups of results.

## R58. A choice made from results is a promise of the project (2026-12-30)

The user noticed that some workflow promises assume that planning and execution
know nothing of each other, while a study that chooses its next step from a result
needs both. The planned workflow promise `dynamic-expansion` described only
the execution half: operations appear while a workflow runs. What a researcher
needs is also to see why they appeared, and to learn when that choice no longer
holds. Only the graph can say that. It is now the planned project promise
`results-choose-next-steps`, and the goal says that such a choice belongs in the graph.

The planner and the workers may talk to each other, but the graph alone decides
what is current and why. We do not promise how they talk. `mid-batch-reuse`
did, because it described how the planner hands known results to a worker, so it
is gone. What it gave a researcher is part of `no-repeated-work`, which keeps its test.

`add-while-running` (now part of `worker-pool`) stays with the workflow manager,
because a researcher uses it directly on a pool. We also dropped the idea of a promise that research goes on
without anybody present. The new one covers it. Look at this again when we design
how a study continues by itself.

## R59. Promises that span modules belong to the project (2026-12-30)

The user asked for a review of all promises: which conflict, repeat each other,
cannot be kept, or stop two modules from being designed together. They approved
these changes.

- **`one-writer` became `safe-together`.** It prescribed refusing the second host.
  That could lock a researcher out of a study that continues by itself on a
  cluster. Refusing still keeps the new promise, but so does queueing or
  forwarding the change. Until it is built, `open-assumptions` no longer says "at any time".
- **`add-dependent-work` became `build-on-unfinished-work`.** It covered one pool and
  tied new work to one attempt, so the planner could not use a corrected or
  reused result.
- **`no-silent-failure` and `supported-environments` moved up**, because they hold for
  all of Praxic.
- **`portable-operations` merged into `run-anywhere`.** It also promised declared inputs
  and outputs, which R1 leaves open.
- **`optional-run-logs` is gone.** It contradicted `run-logs` and the goal that runs can
  be audited later. Look at it again if collecting logs has a measured cost.
- **`queued-once` is about submission.** A worker on another host that is silent for a
  minute may still be alive when another one takes over. Preventing a second run
  would mean waiting forever for a dead worker. Only one result counts.
- **`proven-end` is shorter.** It said that no missing message can block a pool, while
  a missing one does until someone confirms the end. What other hosts block is in the
  [limitations](limitations.md#running-work).
- **Repeats are separate only if marked.** Two identical operations share one run.

The workflow goal no longer says that planning knows nothing about execution, as
R58 decided. Look at this again when `safe-together` is designed.

## R61. Warnings are about answers that look fine but may not be (2026-12-30)

The user asked for a promise about the warnings we have, and then to extend it. A
failure is already covered by `no-silent-failure`. What was missing is an answer
that Praxic itself has a reason to doubt, now `doubts-are-shown`. It lists the
cases, so each has a test and a new kind of warning means a new case.

It also limits warnings to what was asked for. Agents complained several times
about GPU warnings for distant inputs.

Results that would lose their names are now part of the planned `nothing-disappears`,
see [R64](#r64-fewer-and-bigger-planned-promises-2026-12-30).

We rejected a general promise to warn about problems, because nobody could check it.
Warnings about runs that contradict a claim stay deferred.

## R62. Link module docs from the project, lift presets, and plan discovery and isolation checks (2026-12-30)

The researcher wanted one place to reach every goal, promise and decision across
the repository without duplicating text, and approved three promise refinements
and two new planned promises:

- **Parent links and grouping:** [goal.md](goal.md) and [promises.md](promises.md)
  now link down to the graph and workflow module files (with a brief scope note
  for each module in `promises.md`), matching this decision log. Project promises
  are grouped under short headings so they stay easy to scan.
- **Level placement:** Audited all project, graph and workflow promises against
  the ownership-and-scope rule. Workflow-specific user-facing promises (pools,
  parallel work, failover, run inspection) stay in the workflow
  module so the project list stays compact and unrelated agents are not distracted
  by execution details.
- **`machine-presets`** (now `machine-adapters`) moved up from the workflow manager to the project promises,
  because adapting Praxic to a site can span more than job submission.
- **`open-assumptions`** now states at the project level that an assumption only
  applies to the outputs, program and command it was made for, and never its own
  evidence (matching `bounded-claims` in the graph).
- **`no-silent-failure`** now refers to a submission rather than a pool, keeping
  the project promise independent of any one execution method.
- **`discover-outputs`**, **`verify-declared-inputs`** and **`tagged-data`**
  are added as planned project promises, leaving the scheduling, isolation and
  tag-query mechanisms open until designed. Module `Serves` headers list the
  project promises they serve in one plain list without repeating current vs.
  planned.

## R63. Tables show NaN and infinity (2026-12-30)

The user worried about scripts that give these values on purpose. Tables used to
blank them everywhere and warn, even when the number was in a field nobody asked for.
Now text, CSV and Python show them as the result spells them, without a warning.

Only `--json` still shows null, because JSON has no such numbers. It warns, since the
cell would otherwise look like a missing result, and only about the requested fields.
We rejected writing `Infinity` into the JSON, which strict parsers refuse, and
writing it as a string, which would look like text from the result.

This is about a file format, not a reason to doubt an answer, so the user agreed to
take it out of `doubts-are-shown`. Its tests are now unit tests.

## R64. Fewer and bigger planned promises (2026-12-30)

The researcher found some planned promises too small and not general.

- **`nothing-disappears`** replaces `failure-files` and `losses-are-shown`. Both were
  about output that vanishes without anyone choosing so. The wording may still change.
- **`parts-stand-alone`** replaces `independent-review`. A part of a study that is itself a
  study serves review, moving work and importing one result.
- **`machine-adapters`** replaces `machine-presets`. Saved settings do not help when a
  machine needs jobs to be submitted differently. Praxic now holds DelftBlue's
  exact messages in its own code, which nobody else should have to do for their site.

Look at the wording again once each has been built or tried.

## R65. Several machines change a study through numbered files (2026-12-30)

A cluster granted the same file lock on two nodes, so two agents could damage
the SQLite file of a study. We wanted several agents on different machines
(the planned promise `safe-together`) without a server.

Each change is now a file with the next number, created with a hard link. If two machines
link the same number, one succeeds, and the other one worked on an older state. It starts
again or is refused. Nobody shares a SQLite file any more. How it works and
what follows is in the [graph architecture](../praxic/graph/architecture.md#changes-from-several-machines).

- **Hard links**, because that is the guarantee that workers already use for claims
  and results, and NFS and Lustre promise it. Files without them are refused. A new
  directory also elects one winner, but it would exist before its contents.
- **A late machine is refused by the number, not by the time.** So a machine that slept
  for a day cannot undo anything, and clocks do not matter.
- **We keep every change.** The first version deleted old ones to save space, which made
  their numbers free again. A late machine could then get one, and three reviewers found
  ways to lose a change like that. An empty file in place of the old change does not help
  either: if a process on the same machine has the old one open, NFS on Linux first moves
  it away and only then puts the new one in place, so the name is free for a moment.
- **File locks decide nothing.** Processes of one machine take turns through a name in the
  memory of their kernel, which only saves repeated work.
- **A long change asks others to wait**, with a note in a file. Two reviewers wanted to remove it, so
  we measured without it. A change that took 1 s did not get through in 30 s while one other
  machine changed something twice a second. With the note it took 1 to 2 s.
- **Copies prove themselves.** The name of a full copy holds the checksum of its bytes and of the change
  it belongs to, so a damaged or foreign one only costs time. A sound copy of a change that is not there
  shows that the study lacks files, and then nobody goes on by accident.
- **An older study is upgraded before the change, not with it.** The first version did both at once, and
  overwrote a change that another machine made in between.
- **Nobody signs what they did not see.** `judge` and `confirm` are the only changes in which a person
  vouches for words. So they are refused, not repeated, if those changed.
- **Starting a run or a submission needs no claim.** Its folder is new, and the change that reserves the
  operations decides who gets them. This also saved half of the changes of a `run`.
- **Changing pools and deleting stored copies needs a claim.** Moving a file cannot be refused afterwards, so one
  process does this at a time. If its machine is lost, waiting forever and
  damaging the work of a slow machine are the only choices Praxic has by itself. So a person
  confirms with `take-over`. After a wrong confirmation the records stay right, and deleted
  copies come back, because Praxic first only moves them aside. At most one other
  file step of the late process still happens, such as moving a pool to the archive.
- **A local run elsewhere holds only its operations.** It used to stop all changes.
- **Jobs belong to a cluster.** Two clusters can share a folder and use the same job numbers,
  so only the one that has the jobs can say if they ended.

On 31 December 2026 the first two-node check on BeeGFS found two more constraints.

- A change that we just read can briefly seem to be missing. Ask again for up to five seconds
  before reporting which file we cannot see. Only a different id tells us the file changed.
- BeeGFS refused to move an open file between folders. When that happens, give it a private
  name in its own folder. Linking it elsewhere and then unlinking the public name would let
  a late machine unlink a copy after someone else restored it. On the way back a hard link is
  safe because only the private name goes away. Linux can forbid linking another user's
  read-only copy. In that case restore it with a rename in the same folder, copying and
  checking it there first if needed. This keeps read-only files protected. Revisit this
  if copying large files or looking for private names on every pool check becomes costly.

Finish an interrupted block before the next call. A Python prompt can keep an exception
alive and release it during the next edit. Leaving cleanup to the generator's eventual
destruction then rolls back the wrong transaction. Revisit the wrapper if Python starts
closing these generators immediately on every exit.

A plan can also go stale without a change to the records. Check the source files again
before reserving work. If the results requested, the runs to reuse or the commands changed,
start again. After ten attempts ask the caller to retry. Waiting indefinitely made a submission
fail inside Python when the study kept changing.

It costs one small file per change, which takes 4 KB on most disks. A `run` of a single command
makes 4 changes: reserve the operation, take the claim, import the result, and archive the pool
together with giving the claim back. Looking for news, and calls that are refused, make none. After 5000 changes on a
local disk, a change took 15 ms instead of 12, and opening the study 7 ms instead of 3.

**We keep all numbers for now, but the files could be packed later.** They are in folders of 1000, and a
full folder never gets another file. One process, with the claim, could write all changes of
a full folder into one pack that lists their ids, and delete the files once the pack is on disk.
That makes numbers free again, so a writer would have to look for a pack right after its link. A
number can only become free after the pack is there, so a late writer always finds it and knows that
it was late. This changes what every client must do, so it needs a new format.

We rejected:

- **SQLite's own locks, or a lock file around SQLite.** A lost holder leaves a journal that any
  reader rolls back, a slow one writes on after someone took over, and another machine can
  read half of a write from its cache.
- **One host that may write.** It keeps agents and running jobs elsewhere from saving anything,
  and moving the right to write has the same problem of a lost host.
- **Leases that expire.** A suspended machine does not notice that its lease ended.
- **A server or a queue of requests.** Someone has to keep it running, and many clusters forbid that.

Look at this again if [`tests/two_nodes.py`](../tests/two_nodes.py) fails on a filesystem we need, if
many machines overtake each other so often that changes are refused, or if one process at a
time is too few for the pools.

## Deferred

Things we talked about and left for later on purpose, with the worry behind them.
Remove an entry when it is decided, and add a decision if it needs one.

- **Discovery needs an experiment first** (2026-12-30). The researcher doubts that
  `discover-outputs` should be promised before we know whether and how far it can work.
  They see it and `verify-declared-inputs` as two sides of one question: which files
  does a command really read and write? Finding everything is impossible, and outputs
  are much easier than inputs. Earlier tracing work did not give reliable
  dependencies, see [R1](#r1-declare-inputs-and-outputs-do-not-discover-them-2026-12-24).
  Both promises stay planned for now, by the researcher's choice. Try discovery on real
  commands before settling how far they go. Until then declare both.
- **How much `nothing-disappears` should cover** (2026-12-30). The researcher wants to
  think more about it, so it is built last. Open: does it cover every earlier result or
  only failed files and results about to lose their names, and what cleans up the
  storage? Until then, choose a new operation name as well as new output names to keep
  both sets of results, and mirror diagnostics to stderr.
- **Settings for one machine** (2026-12-30). The general Slurm request did not
  work on DelftBlue at first: the site wanted a task count and refused memory
  per node. The researcher wants anyone to be able to adapt Praxic to their own
  machine, with presets or plugins, instead of one Slurm solution for all sites.
  The researcher explained that saved settings are the smaller part. Someone whose
  machine Praxic does not support should be able to write their own adapter for it.
  The planned promise is now `machine-adapters`. How to do it is very uncertain, so
  a working prototype comes first. Decide what an adapter can replace, and where it
  lives so that several studies can use it. Until then pass the site's
  options on each `submit`, with `--extra` for the ones Praxic does not know.
- **CPU time and elapsed time** (2026-12-30). One comparison used a
  second of CPU time in a minute on a busy core. Reserved cores times
  elapsed time measures allocation. Measuring work across child processes
  and ranks needs separate accounting. Check placement and host load, or
  restrict the launcher with `taskset`. Revisit if contention keeps
  obscuring timeouts.
- **Stopping between commands** (2026-12-30). A worker wanted to inspect
  a finished mesh before starting the next solve. Closing a pool still
  runs accepted work, and cancellation can interrupt a running command.
  Split the stages and submit the second after inspection. Revisit when
  a decision needs to pause several workers in one allocation.
- **Review across retries** (2026-12-30). An empty failure map on the
  initial batch hid earlier failures in additions. A repair can reuse a
  name with different inputs, so name matching cannot establish which
  attempt it replaced. Check `succeeded` for the whole pool, read each
  addition and compare the logs and input digests before counting retries.
  Revisit explicit links when runs retain the original input names.
- **Comparing job and device records** (2026-12-30). A reviewer wanted
  job and slice details with input differences. Which measurements belong
  together when either result was reused needs a clear rule. Use `show`
  for both results and `collect ID` for the job history. Revisit when
  repeated timing audits need this comparison in bulk.
- **Earlier runs of a result** (2026-12-29). The researcher prefers to defer
  history if it needs a complicated change. Several results can use one
  recipe or even the same run. Archives miss reuse that never started a
  batch, and a run has no record of every result name that pointed to it.
  Inferring that from a recipe could report another measurement. Revisit
  when we can record each binding and output port in the same transaction
  as reuse, including imports, with clear retention rules for `clean` and
  missing bytes after `drop`. Until then use `save` before rerunning.
- **Wide requests and small additions** (2026-12-30). Holding back cores
  lost short work at walltime and still allowed GPU work to delay a wide
  CPU command. Run the wide command first or separately. Revisit when
  we can compare throughput and wait time across both kinds of workers.
- **Worker interruption** (2026-12-29). A hard loss of the runner or node
  can leave incomplete execution evidence. Inspect the remaining logs and
  scheduler accounting until the need for separate attempt records is clear.
- **Slow scheduler polls** (2026-12-29). A slow queue reply held the study
  lock until another client timed out. Moving the call would require
  checking the selected batches and their job IDs again before acting on
  the reply. Retry after the poll finishes. Revisit if the delay is common.
- **Optional strict input isolation** (2026-12-29). The researcher does not
  want strict isolation (hiding undeclared files and environment variables) to
  be a mandatory default promise of the workflow manager, since Praxic is built
  for honest agents; it belongs as an optional verification step instead (now
  the planned project promise `verify-declared-inputs`).
  Workers currently still isolate each operation in its own directory by
  default. Revisit when deciding how optional verification modes should work.
- **Discovering outputs** (2026-12-29). The researcher wants to give a command
  and its inputs, and have Praxic find the files it makes (now the planned
  project promise `discover-outputs`). New files in the
  operation's directory are easy to list after a run. Files written elsewhere may
  need a container or another isolated system that shows every write. A study
  could test how much this finds. The open question is scheduling: outputs are
  known only after a run, but later operations need their names before. A
  separate run just to discover them would be waste. Until then declare
  outputs, as in [R1](#r1-declare-inputs-and-outputs-do-not-discover-them-2026-12-24).
- **Run notes, proposal only** (2026-12-28). A later prediction added to a
  shared file put 38 earlier GPU results out of date. For now freeze one
  copy per study. Should a researcher also be able to attach a note to a
  run? Snapshot a prediction at submission or local launch, keeping the
  exact bytes, digest and time with that attempt.
  Show notes separately in `trace` and `show`, and check the copies in
  `verify`. Never pass them to the program or count them for reuse. On
  reuse keep the original run's notes. Label later comments with their
  own dates so a new prediction cannot appear to predate an old result.
  A program that reads the text still needs an ordinary input. A judgment
  about whether a prediction held needs that exact text as evidence.
  Before adding this feature, decide how to show a new note on a request
  that reused an older run.
- **Portable study copy** (2026-12-28). A flight judge needed a sibling
  folder as well as the study. Could a single snapshot include external
  sources and preserve their visible names? Decide how to distinguish
  missing sources from older stored bytes before automating this. For now,
  inspect `sources` in `praxic --json verify`, copy the study and its sources
  together, then run `verify` and `check` on the copy.
- **Import one result** (2026-12-28). A solver agent wanted one binary
  from a 229-item study. Should `import --only RESULT` bring in a frozen
  snapshot, or refresh its producers and supporting claims each time?
  Prefer refresh under the same prefix, propagating withdrawals and
  preserving local withdrawals. A frozen copy could silently keep relying
  on a withdrawn claim. Until we decide how to handle changed dependencies
  on refresh, import the whole study, or save the file and its trace as
  separate inputs when a human will check the evidence.
- **Reviewing a run** (2026-12-28). Judges want command lines and digests
  in traces and an easier way to audit a batch. A current template can
  differ from the one used. Replacing a program with a later build of
  identical bytes also changes where a trace leads. Decide whether to
  keep the original input names alongside the contents for each run.
  Until then keep scripts in Git, copy the study before editing and inspect
  `show RESULT`, `show OPERATION` and `collect BATCH` together.
- **Repeated CLI startup** (2026-12-28). Eleven short invocations took
  about 40 seconds on shared storage. Measure startup and file access on
  comparable declarations before optimizing. Use one Python study and
  group declarations in `with study.edit():` in the meantime. Outside the
  edit, [collect, check and save in one process](../praxic/guide.md#keep-a-pool-or-collector-running-after-an-agent-exits).
- **Literal text in Python** (2026-12-28). A solver agent expected a
  string bound to a value argument to pass through as text. Consider a
  hint on missing inputs to `use` and `clone`. The same lookup error can
  mean a typo elsewhere. Until we can target the hint, pass literal
  strings as `praxic.Text(value)`.
- **Checking saved files** (2026-12-28). The tracer and solver agents both
  expected `save(check=True)` to write and verify in one call. They suggested
  `verify_saved`, `check_only` or `dry_run`. Prefer `check_only` if we keep
  a flag. A dry run could suggest a preview of what would be written.
  Revisit the name at the next Python API revision. Both steps already work
  separately, as shown in the [guide](../praxic/guide.md#storage).
- **Partition memory limits** (2026-12-28). Requests above the site's
  per-CPU limit left unconfirmed batches. Consider checking the rounded
  request against a limit supplied for the partition before calling Slurm.
  Limits vary by site, and guessing from unfamiliar error messages risks
  releasing work that Slurm accepted. Until we have a reliable source for
  the limit, inspect `submit --dry-run` before submitting and
  [recover a refused batch](../praxic/guide.md#revising-a-memory-request)
  before retrying.
- **Check the queue after a refusal** (2026-12-28). Three agents hit
  a memory limit. Could `submit` immediately look up the unique job name
  in `squeue` and `sacct` and show what it found? An empty answer can
  precede an accounting record. Decide how to explain that delay before
  shortening recovery. For now `collect` looks up the name and keeps the
  reservation until the job is accounted for or the researcher confirms
  that it cannot run.
- **Combined memory use** (2026-12-27). Several compiler processes can exceed a
  reservation based on a single process. Revisit when workers can reliably
  isolate each operation in its own memory accounting group on the cluster.
  Until then size from a representative job run alone, with headroom.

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
- **Warnings for runs that contradict a claim** (2026-12-27). If two runs differ only in
  an ignored input and give other results, Praxic does not point it out. The researcher
  wants a warning, and the claim keeps counting. How it should work is open. A limit for
  the difference is rejected, because files cannot be compared that way in general. Until
  then, compare with `praxic run NAME --fresh`.
- **Which input is the program** (2026-12-27). Praxic has to ask what a claim was
  made for. A template could name its program and make that the default.
- **Who confirmed** (2026-12-27). Confirming a claim without a judgment, after its
  program changed, leaves no name.
- **Imported withdrawals stay** (2026-12-27). If a claim is restored in the original
  study, importing again does not restore it here. Nothing records whether the
  withdrawal came from there or was made here. Until then, call `praxic restore`.
- **An error caught inside a larger edit** (2026-12-27). In Python, a failed step inside
  `with study.edit():` that you catch can leave half of its changes, and an identical
  retry of a refused cycle can then appear unchanged and slip through. Let the error
  end the block.
- **Confirming a claim after an operation changed its program** (2026-12-27). If a rule was
  made for one program and a clone uses another, `confirm` does not renew it,
  because it looks at the data named in the rule. Say the rule again with
  the new program.
- **A preview needs write access** (2026-12-27). `--preview` locks the study for a moment, so
  it fails if you may only read. Copy the study.
