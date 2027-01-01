# What agents found using Praxic

## Integration checks, 31 December 2026

While adding run history the implementation agent reproduced an interrupt
between creating a batch folder and recording its owner. The new line in
the launcher made the interruption test hit the separate `try` line. The
handler now covers the first line after creation too. All 68 interruption
cases passed. A second check caught the risk of upgrading a numbered study
with earlier workers still active. The first change now checks for them
inside the transaction.

A reviewer found that an older import could keep a failed attempt to follow
a decision even after the source succeeded. The implementation agent checked
that the steps now arrive. Removing a tag during a run also used to hide
completed rounds. The report now shows them even when nothing still matches.

An import reviewer found that importing the same study reset a decision
followed only here. The implementation agent reproduced it with a template
available only here and checked both keeping the steps and replacing them
after a change there.

A reviewer found that an unrelated waiting pool could make a retry skip
selected work or start excluded work after reuse. The implementation agent
compared every state word across retries for `run`, `submit` and `add`.
A later round now also counts hidden matches and sees newly tagged data.

A reviewer ran `run --select "stale and paper"` and saw success without the
steps the decision chose. The implementation agent checked two and three
rounds, reuse and tag edits during preparation. A waiting worker also stalled
on repeated cluster lookups. With one lookup per lease, twelve independent
steps finished after one timeout. Restart tests covered an unread interruption
and a missing report for a pool with an addition.

During the random machine check, another machine finished an upgrade while
the implementation agent's process checked for old pools. A test now
causes that exact order and checks that both edits survive.

An import reviewer found that discarding changes kept obsolete names in a
whole copy and lost tags on omitted data from a nested import. The
implementation agent reproduced both and checked the corrected imports,
including local hiding choices and decisions followed only here.

The implementation agent checked the two ways to revisit an imported
experiment. An ordinary import kept a locally chosen refinement. Discarding
the changes removed it, and outside work that still needed it prevented
the removal. A trial import checks that the suggested option can work.

In a second review, a short queue outage let a later command cancel a job
on a different cluster. A busy collector also forgot a conflicting job name.
The implementation agent reproduced both with stand-ins, then checked recovery
and cancellation from separate processes. Tests also caught stale tag selections,
equivalent work under a different name, a retry that needed no new job and
reports that counted unfinished work as read without showing it.

Reviewers found that edits could starve a submission and that a queue outage
could erase a conflicting job name. The implementation agent reproduced both
between planning and reservation and between a preliminary poll and collection.
Tests now cover those intervals, older clients submitting during an upgrade,
and a follower reporting failures from several pools.

A real login node timed out checking an adapter's options. The implementation
agent tried a check that takes more than two seconds. Planning now allows
30 seconds and a timeout tells the caller whether a job could have started.
The implementation agent reproduced two more races. A collector reused an
older queue answer after another machine had seen a conflicting name for
the same job. It now asks again. An import skipped a copy already here,
then a concurrent cleanup deleted it. It now checks again under the claim.
In the shared study simulation, one machine submitted a waiting decision
through an installed adapter, a second followed it and all imported the result.

The implementation agent reproduced a cancellation failure with seed 104
under load. The test scheduler tried to stop a worker after it had already
read the marker and left. The stand-in now accepts that exit. All 15 runs
under the same load passed.

The implementation agent ran a waiting worker on a test adapter while a
Slurm stand-in held its input. Both machines issued ticket 1. The worker
waited for the right pool. An extracted study described the wait, and a
later copy brought the completed result, machine and log. An upgrade from
format 9 through main's format 12 kept the tag used to select the work.

A broken `jobs.json` could stop `--set-aside` itself. The recovery tests now
cover unreadable files, directories and JSON with the wrong shape. The
originals stay with the pool and the rebuilt record keeps disputed IDs.

An independent reviewer found that plain `collect` archived a solution without
its mesh while the mesh machine was unreachable. The implementation agent
reproduced this with and without `--set-aside`. Both results now stay current.
A missing supplier manifest also went unnoticed in named collection. Tests
now cover restoring that manifest or a missing or damaged result and retrying.
A Slurm worker started with only `HOME` and `PATH` found the configured
adapter directory and reported the end of a supplier that never started.
Extracting from an older study with an unread failure no longer reports
an archived pool as unfinished. The original study still needs the old
version to deliver that failure before an upgrade.

A reviewer found that removing or changing the first step of a shared failed
command made `check` lose the reason for the second step's failure. The
implementation agent reproduced this and checked that the second step now
shows the error, its log and the work it blocked. Tests with stand-ins also
covered an unattended decision on an installed adapter, cancellation and
correction of a supplier, and a disputed job number.

## History storage, 1 January 2027

The implementation agent repeated five commands with a 10 MB input.
Making it executable used 50 MB in history before the fix and zero after.
Copying it to an extra file went from 50 MB to five names for the same
10 MB input. Reading it alone used zero in both cases.

## Third adapter review, 31 December 2026

All three reviewers wrote working adapters. The DelftBlue trial passed
all six parts with CPU, A100 and V100 jobs. Praxic left a renamed job
alone and its worker stopped through the study folder. The implementation
agent reproduced a pool that stayed open after that worker signed off,
a live job missed on a second check, two ways to forget a conflicting
name and an addition that skipped an unread warning. Local stand-ins now
cover those cases and cancellation with an unwritable marker.

The final checker found that stale accounting could undo a name conflict
during an outage. The implementation agent reproduced this and verified
that installed adapters now keep conflicts too. An interrupted worker
check leaves unchecked slots unknown. Library errors point to the call
in the adapter.

## Second adapter review, 31 December 2026

Three reviewers each wrote a working adapter from the example alone.
One ran a real user service through systemd. The implementation agent
reproduced a missing warning on an automatic retry, a slot that accepted
work after startup had been blocked and a copied Slurm script that could
not wait for shared storage. The new tests cover all three. Checking every
accounting name also exposed placeholder names in the tests. With the
researcher's approval, the implementation agent corrected five names in
the promise fixtures. A foreign job with the same number now blocks
cancellation and automatic release, even if a matching row appears too.

## Machine adapter trials, 30 December 2026

The implementation agent ran two disposable studies through one workstation
adapter. A missing reply was recovered from a process receipt after the
worker finished. Three reviewers tried a spool folder, an HTTP queue and
a PBS-like farm. The workstation hid a problem with remote workers. An
installed copy of Praxic's Slurm adapter could leave a lost worker's work
reserved forever. The implementation agent reproduced this with a simulated
compute node. Its result now survives a reported memory failure and a
waiting GPU worker can see the supplier ended.

The implementation agent also reproduced a cancellation that signalled a
different pool, a query that hung before workers were told to stop, and
an unavailable adapter blocking collection from other machines. Praxic now
checks ticket ownership, marks the stop before a bounded query and imports
independent results. A false end before startup prevents the delayed script
from running. A silent worker that already started still requires an accurate
terminal report. All tests used stand-ins.
## Shared study, 31 December 2026

A reviewer on two BeeGFS nodes saw an open copy refuse a move between folders.
In a separate probe, less than a millisecond after Praxic refused change 572,
the same machine read all 444 bytes with the expected id. The probe could not tell
which system call failed. The implementation agent reproduced both kinds of failure
with test doubles and checked recovery after interruptions. The reviewer then ran
`4dcc353` on two real BeeGFS nodes. All 16 checks passed twice. Two other runs stopped
when the test itself could not read a new link. Each machine now reports how often
it retried a read and how long it waited. All five runs on `8237733` passed, three
between compute nodes and two between a login node and a compute node. The test
retried one read in all, after 0.02 seconds.

A further review found that interrupting Python's context manager cleanup could leave
all later reads stale. Interrupting every line of a value change reproduced this at
12 of 722 points. After the fix the same sweep found none on Python 3.11 and 3.14.
Keeping the exception alive at a Python prompt exposed a second problem. Releasing it
during the next edit could roll back that edit's transaction. Praxic now finishes cleanup
before returning control to the prompt, even if the traceback stays alive.
The review also found that Linux could refuse to restore another user's read-only
copy by hard link. A test now simulates that refusal and interrupts the fallback copy.

## Graph access, 29 December 2026

An audit found that listing a GPU study took 2,445 lines. On a read-only
copy with 2,410 data items and 544 operations, the implementation agent
found one named result in two lines and tabulated 209 operations of one
template. The rod study also showed why a sweep needs a state per output.
One operation had reused its solution while its timing was still missing.
After a failed local repeat the previous result remained current, with a
separate link to the log. A Slurm stand-in also kept the link usable when
a completed pool moved into its archive.

A reviewer reproduced a shallow check reading a distant file, a damaged
failure index blocking collection and a repeated Lean check switching
inputs. The implementation agent repeated the probes. The checks now
respect their depth and keep the exported source, and collection continues
with a warning. Refusing numbers that would round to a different value
also rejected ordinary 17-digit measurements. A second review caught this
and a shortcut through a judgment hiding a longer computational path.
Tables now keep the original digits and limited forward walks classify
changes using every path.

## Workflow review, 29 December 2026

A reviewer found false failures when a command trapped a job signal and
found CPU work waiting behind another study's GPU use. Local probes now
hand back interrupted commands and let independent work start. Killing
the runner alone also left two Open MPI ranks alive. Signalling the
launcher first stopped them in the repeated probe.

## Workflow execution audit, 29 December 2026

**Implementation agent, local probes.** A successful local run lost its logs.
A failed command lost its timing and usage. Both now keep execution details
and full logs. Killing a worker left its command running during the retry.
The new runner stops its process group. Local Open MPI needed a termination
signal before a forced kill to stop ranks in separate groups. Two workers
offered the same device identifier ran together until local reservations
were added. The probes used temporary studies, simulated device identifiers
and a Slurm stand-in. Real cluster placement still needs checking.

## Workflow audit, 29 December 2026

A maintainer running simultaneous CLI clients in temporary studies saw a
delayed submission block unrelated work. A second client could not tell
which local commands were running. With the new locks and progress report,
the second client collected a result while the Slurm stand-in still owed the
first client a job ID. After a later reuse and another input edit, polling an
older batch also restored the older result. Equal matches now keep the later
graph record.

An independent reviewer saw status fail when a launcher disappeared
between listing and reading its file. The maintainer reproduced that
ordering and verified that status now skips the vanished file. A delayed
queue reply still held the study lock long enough to make unrelated work
return `Busy` after two seconds. Retrying after the poll succeeded.

## GPU solver and electron tracing, 27 and 28 December 2026

**Still open.** A parallel build can use much more memory than the figure in
`show`. Eleven short commands took about 40 seconds on shared storage.
Judges want the exact command and digests in a trace. Agents also want to
carry just one result into a new study with its evidence.

**The most expensive surprises came after waiting for a worker.** Seven
jobs stopped when an input occupied a directory name. Five commands expected
shell syntax. Six roles missed the local GPU setting on eight runs.

**What helped most** was being able to check somebody else's numbers without
spending another GPU allocation. Judges traced the inputs, read the exact
bytes, checked what actually ran and caught gaps between a binary and the
source it was said to come from. On a retry, Praxic kept finished work.
The hexahedra study reused one verified executable and saved a 220-second build.

Dates below are local to the study. **Report** means an agent described it in
a message or report. **Log** means we inferred the expectation from a command,
its output and the next attempt. **Probe** means a reviewer or maintainer
tested a case in a temporary study, on a copy or with a stand-in scheduler. Counts
refer to distinct attempts, excluding repeated polls and forwarded messages.
Fixes name the first relevant commit on the study branch. A failure in a probe alone
does not show that a live study was affected.

Entries describe Praxic as it was at the time. Afterwards we removed the
support for earlier workers and batches. See [R33](decisions.md#r33-read-earlier-study-formats-write-the-current-one-2026-12-27).

### Files in the work directory

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 Dec, solver study, report and log | Expected to unpack the driver into a new directory. The first CPU build failed at `mkdir src driver` because `{driver:path}` was already a file. | Fixed for new templates in `ec66d16`. Renamed the directory to `suite`. |
| 27 Dec, tracer study, report | Expected to unpack the sources before building. The staged `source` file blocked `mkdir source`. | Fixed for new templates in `ec66d16`. Changed the directory to `src`. |
| 28 Dec, direct solver and workflow judges, log and report | Two independent GPU jobs unpacked `inputs/` over the staged archive `inputs`. The later checksum saw a directory. One wrapper redirected the diagnostic away from the empty command log. | Fixed for new templates in `ec66d16`. Both extracted separately and tested the wrapper locally. Guide updated in `b09b43d`. |
| 28 Dec, workflow judge, report and log | Expected CMake to create `build/`. Its error about a private directory looked like a permissions issue. `{build:path}` was the build script. | Fixed for new templates in `ec66d16`. Used `cmake-out`. |
| 28 Dec, solver study, report | A second driver build failed at `mkdir driver` before extraction. Even an archive without a `driver/` member triggered it. | Fixed for new templates in `ec66d16`. Changed the directory again. An explicit `{driver:path=driver.tgz}` passed a local replay. |
| 28 Dec, hexahedra solver study, report and log | A GPU profile needed `trace/`. The plain plan `h1-trace.plan` occupied `trace`. Slurm said completed, named collection exited 1 and exposed the failing `mkdir`. | Fixed for new templates in `ec66d16`. Use a private temporary directory. An archive warning would miss this and the CMake case. |
| 28 Dec, manager and maintainer, report and probe | Wanted source names or extensions by default, or an early hint. Two copied studies had duplicate basenames, `binary` and `table.bin`. Even changing only a suffix changed checksum output for identical bytes. | Works as intended. A visible source name must count for reuse. See [R14](decisions.md#r14-a-file-name-counts-only-if-the-template-asks-for-it-2026-12-27). |
| 28 Dec, field update judge, log | Two explicit ports would have produced `original.txt`. Praxic caught that before any job and suggested a different name. | Works as intended. Renamed one to `unmoved-launches.txt`. |
| 28 Dec, rollout judge, probe | With inputs `x` and `in-x`, a script opening `in-x` read the wrong bytes in a fresh study on the first candidate. Both checks passed. The old study still read the right bytes. | Fixed in `7c4bc26`. Require an explicit name when a new automatic name matches another port. |
| 28 Dec, rollout judge, probe | A script created `y` but the failure said it had not. The expected file was actually `out-y`. An explicit `report.csv` had the same problem. | Fixed in `7c4bc26`. The error gives both the output port and the expected file. |
| 28 Dec, rollout judge, probe | Prefixes pushed a 253-byte input and a 252-byte output name over the file system limit. Both declarations succeeded and failed later on the worker. | Fixed in `7c4bc26`. Check the 255-byte limit up front and choose shorter file names explicitly. |
| 28 Dec, hexahedra solver, report | After the switch, `plan` showed every work file for a new scoring step, including `in-script`, `in-evidence` and `out-out`. Earlier trials stayed current and the saved score matched the laptop result byte for byte. | The agent found the new names in `work_files` helpful. |
| 28 Dec, hexahedra solver, report | For the H1 to H6 metric check on `7c4bc26`, the agent passed `bash -ec` and its arguments as a list. `plan` showed `prediction.md` alongside `in-exe`, `in-sources` and `out-result`. | Both `run` and `save` succeeded. The agent liked the explicit argument list and the `work_files` map. |
| 28 Dec, hexahedra solver, report | On the laptop the new sensitivity driver and reducer used `in-` and `out-` names. One edit and plan took 0.081 seconds. The run took 8.889 seconds and `save` succeeded. | Worked as intended. Both templates were new. |
| 28 Dec, hexahedra solver, report | On the cluster a new target using the older `hex-build` template still showed `script`, `tree`, `driver`, `binary` and `log` in the plan. | Worked as intended. The template retains those names for new targets too. The wrapper already used a separate scratch directory. |
| 28 Dec, hexahedra tracer, report | The existing H2 to H4 build wrapper ran on `7c4bc26` without a separate work directory. `plan` showed `in-entry` and `in-source` alongside the explicit names `resolution` and `compile.log`. | The build, `collect`, `check` and `verify` passed. Six GPU operations share the executable. Registering them took about 15 seconds including SSH. |
| 28 Dec, rollout judge, probe | Fresh declarations from all seven failed manifests left the needed directories free. Small reproductions of the seven failures passed with the installed release. One original log was empty. | Fixed for new templates. The judge tested the failure mechanisms without repeating the full workloads. Old templates keep their paths. |
| 28 Dec, rollout judge, probe | The new checks accepted 255-byte names and rejected oversized UTF-8 names and nested files `a` and `a/b`. A script could still try to create `in-x/` over `in-x`, or silently substitute a default for a missing file. | Outside the declaration checks. Use the actual arguments, choose explicit names and extract in a private directory. |
| 28 Dec, hexahedra samples, report | Two templates on `7c4bc26` used a private temporary directory and pinned the script, program, materials, plan and predictions. The agent wanted to see the generated archive among the staged inputs. | `plan` showed every `in-` name. Geometry was current and nine copies were intact. A local GPU trial ran with `CUDA_VISIBLE_DEVICES=0` and one CPU. |
| 28 Dec, hexahedra samples, report | A fitted-radius check failed in the local R3 study. Praxic kept the failure and work file names, but the archived command log was empty. | A shell trap inherited a redirect and removed the temporary file. The agent will capture the diagnostic before cleanup. Open request for a hint and a direct log path. See the [guide](../praxic/guide.md#slurm). |

### Describing a command

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 and 28 Dec, field updates and mesh studies, log and report | Twice a command starting with `cp` expected `&&` to start another program. Instead `cp` received a profiling option or the intended output path. The mesh agent liked the per-target log and archive path and wanted a hint before running. | Fixed in `f65cba6` for command strings. Use a script or `bash -c` with positional arguments. |
| 28 Dec, tracer and integration studies, log | Two commands expected `>` to save stdout. One printed CSV into the log and missed `out`. The other also used `&&` and `>>` and missed `report.txt`. | Fixed in `f65cba6` for command strings. The first program now writes the output itself. The second uses a wrapper. |
| 28 Dec, field updates, report | On `4c1c9d9`, a curvature script printed CSV to stdout and no file appeared. Expected `>` to redirect, or a hint with an example. | A direct file argument worked. The declaration check in `f65cba6` gives a shell example. |
| 28 Dec, rollout judge, probe | All 14 listed operators and their literal forms worked as documented, but `1>`, `1>>`, `&>>` and `<<<` still slipped through as arguments. | Fixed in `7c4bc26`. Quote literal redirects or pass an argument list. |
| 28 Dec, rollout judge, probe | All 14,280 combinations of 34 tokens and 5,000 argument-list round trips passed. All 236 templates could be declared afresh, three after restoring quotes. | Works as intended. The check is limited. Parentheses, `;;` and attached text like `a>b` still pass literally. |
| 27 and 28 Dec, field updates and integration, log | Both wrapper fixes added an input to a template already in use. The old operations lacked that input so redeclaration failed. | Works as intended. One used a new template and result, the other a new study. |
| 27 Dec, tracer and field updates, report and log | Both expected `-i port:=JSON` to accept text, for a device and a refinement level. Both had to declare a separate value first. | Fixed in `5be4c05`. Use `port:="text"` or Python `Text`. |
| 27 Dec, Praxic reviewer, probe | Cloning a named input spelled like an inline value detached it from future edits. A second clone silently replaced an existing file declaration. | Fixed in `11df1df`. Record ownership and refuse name conflicts. |
| 27 Dec, solver and coarse solver, log | Help probes guessed `note` and `op`. Neither is a command in this CLI. | Works as intended. Use `--about` for notes and `template` plus `use` for commands. |
| 27 and 28 Dec, field updates and hexahedra solver, log and report | Two attempts at `inspect.signature(Study.edit)` failed. Both expected to find the method on the class. | Works as intended. Inspect `s.edit` on an open study. |
| 27 Dec, history judge, log | Expected `Study.list` to mirror the CLI and `s.path(name)` to return a Path. Got an attribute error in each case. | Works as intended. Use `s.names()` or `s.listing()`, and `s.read(name)` for bytes. |
| 27 and 28 Dec, tracer, solver, coarse solver, field updates and integration, reports | Five agents considering the field studies skill found it describes Praxic's example suite. They needed to run their own experiments. | Outside Praxic. Used the study environment and CLI directly. |
| 28 Dec, hexahedra solver, report | Eight file declarations, a template, a use and a plan took about 40 seconds on the cluster. Expected a few seconds. The plan was right. | Open. One Python process with `s.edit()` took 1.94 seconds for one file, template, use and plan. Different workload. The cause remains unmeasured. |
| 28 Dec, hexahedra solver, report | One study context and `s.edit()` worked well. Opening, declaring and planning took 0.741 seconds on the cluster with three files. On the laptop a new declaration took 0.077 seconds and a repeat 0.025. | Works as intended. The agent preferred this to one CLI call per change. |
| 28 Dec, hexahedra solver, report | For the H1s and H2 to H5 tolerance study, the agent declared the operations in one process with `s.edit()`. Planning took 4.68 seconds while the build was running and 2.45 seconds after collection. | As expected, `collect` reported the active build and exited nonzero. Both cluster reductions produced CSV files identical byte for byte to the local results. |
| 28 Dec, hexahedra solver and maintainer, report and probe | Planning the H3 and H4 test on the cluster listed the CPU build and the test while the build was running. The agent wanted a pending marker to make the next step clear. | Resolved. Plans now distinguish the collected basis from pending operations and flag unknown pools. Praxic refused a duplicate submission. |
| 28 Dec, hexahedra solver, reports | After collecting the CPU build, the agent saved and traced the executable, repeated the declaration and planned `cap-c1.tgz`. Only `hex-run-420` remained. | Collection reported one GPU run. Saving and tracing worked. Local scoring produced two outputs in 22.921 seconds and `verify` found all 71 stored copies intact. |
| 28 Dec, hexahedra solver and maintainer, report and probe | Both local H3 to H4e archives passed scoring. Each run wrote two new CSVs and reported `unchanged: 1`. The agent wanted to know what it counted. | Reproduced on `7c4bc26`. The archive producer counted once and `ran` listed the scorer. Repeating the request counted two unchanged operations. Added the example to the [guide](../praxic/guide.md#check-trace-and-compare). |
| 28 Dec, hexahedra solver, report | For a local H2 to H6 study with seven input files, two outputs and one CPU, `plan` showed the exact work file names. | Worked as intended. The run finished in 10.49 seconds. |
| 28 Dec, hexahedra tracer, report | The H2 analysis on `7c4bc26` combined a folder of inputs, a nested path, a quoted Python command containing semicolons and three named CSV outputs. It ran in 0.382 seconds without a wrapper or extra temporary directory. | Worked as intended. All 25 stored copies were intact, sources present and saved files matched. |
| 28 Dec, independent landing judge, report | On `7c4bc26`, adding named inputs to a template in use raised `uses other inputs or outputs`. The judge expected the extra inputs to work or the error to suggest a new name. | A new template and target worked. All 48 copies verified. The error suggests fresh names in `16fcb82`. |
| 28 Dec, rollout judge and maintainer, probe | Following the hint in `16fcb82` with a new template and output but the same `--name` replaced the old operation. Its earlier output could no longer be read by name. | In `c2fc8ae` the hint says to choose a new operation name too. Both results remained readable with distinct names. Whether to warn on replacement remains open. |
| 28 Dec, hexahedra solver, report | In an H3 and H4 study on `7c4bc26`, a plain string for `{group:value}` raised `There is no data named`. The agent expected literal text and found `praxic.Text(group)` in the `use` docstring. | That worked. Three CPU audits shared one GPU run with three outputs. Saving, checking and verifying all 16 records succeeded. An error hint remains open. |

### Resources, scheduling and measurements

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 Dec, cluster scout, report | Default submission omitted the explicit task count and memory per CPU required by the site. Raw flags got the first job through. | Fixed in `d85cd92`. |
| 27 Dec, cluster scout, report | Setting host RAM emitted a disallowed per-node flag. Adding memory per CPU as well gave conflicting flags. Omitting reservations lost local accounting. | Fixed in `d85cd92`. Round the node budget up per CPU. |
| 27 Dec, cluster scout, report | Free slices suggested a second job could start. The partition ran one job at a time even across separate studies. | Outside Praxic. Group commands and plan for a queue. |
| 28 Dec, direct solver judge, log | A request for 8192 MiB per CPU exceeded the site's 8000 limit. Even with a rejection message the batch stayed unconfirmed. | Site limit. Checked queue and accounting, used `collect --confirm-ended` and reduced the request to 6144. |
| 28 Dec, hexahedra tracer, report | Slurm refused 9500 MiB per CPU for two H4 targets on a partition capped at 8000. Praxic reported `Submission uncertain`. The agent wanted a check before submission or a definite rejection. | Open. The agent checked `squeue` and `sacct`, confirmed no job existed and archived the batch with `collect BATCH --confirm-ended`. |
| 28 Dec, hexahedra tracer and maintainer, report and probe | Retrying with a renamed template gave `already produced by` for the same output. The agent asked how to revise the request. | The original `study.template()` call with revised resources worked. `template_spec()` showed 7950 MiB. Reproduced the refusal and retry with simulated Slurm on `7c4bc26`. Added [retry instructions](../praxic/guide.md#revising-a-memory-request). |
| 28 Dec, field updates and maintainer, report and probe | Slurm rejected an 8192 MiB request on a partition capped at 8000 MiB per CPU. The agent found the job name and the instructions for `squeue`, `sacct` and `--confirm-ended` clear. Changing templates led to `already produced by`. | A new output name worked. The agent wanted the recovery message to explain [how to revise the request](../praxic/guide.md#revising-a-memory-request). Repeating `praxic template` with the original name and lower memory kept the same output in a local test. |
| 28 Dec, field updates, report | The CPU build and the static field calculation ran concurrently in the same study on `7c4bc26`. | Both collections succeeded. |
| 28 Dec, maintainer, probe | Three agents hit the 8000 MiB per CPU limit. With simulated Slurm, a site refusal kept the batch open. A later template edit could have made the retry advice misleading. | In `70a94bc`, the error and the final report both showed the original division and how to revise the same template. A recovered job ID prevented a retry hint in the final report. Checking the site limit before submission remains open. |
| 27 Dec, scout, solver and tracer, reports | Wanted CPU work isolated from GPU work, and serial, paired measurements in one allocation. The CPU saw no GPU. The CUDA probe, clean solver build and CUDA test passed on a slice. | Works as intended. Reserve GPUs per command and check the actual slice inside it. |
| 27 Dec, maintainer and reviewer, probe | Several ranks could be charged only one rank's cores. Two ranks of two should need four. Three now fail, four fit, and 101 MiB becomes 26 per CPU. | Fixed in `712ccc1`. Step arguments tested in `217744f`. |
| 28 Dec, solver and tracer, log and report | Two local MPI tests expected separate physical cores. The solver rejected the placement and two tracer ranks shared cores. | Open. Restrict affinity to distinct cores and check the rank bindings. Use the laptop run for correctness only if they overlap. |
| 27 Dec, solver, report | Expected combined peak memory. A four-core build showed 832 MiB while batch accounting showed about 1851 MiB including the worker. | Label fixed in `4be0903`. Total still open. Size from an isolated job with headroom. |
| 27 Dec, cluster scout and coarse solver, reports | Expected loaded module paths and feature switches to reach the command. Library and job variables were absent. Scripts reloaded modules or set flags. | Fixed for selected settings in `442e3d3`. Use `template --env` and declare tool versions. |
| 27 Dec, field update judge, log | Tried to capture BLAS and OpenMP thread counts. Praxic refused the worker-controlled setting. | Works as intended. Removed both captures and used the core reservation. |
| 28 Dec, hexahedra solver judge, report | A wrapper recorded a GPU job as local because it did not see `SLURM_JOB_ID`. Expected the ID or instructions for opting in. | Works as intended. Single-rank commands on one node have no Slurm variables. The guide now points to `run.job_id` in `show`. |
| 28 Dec, hexahedra solver, report | The H3 to H4e GPU run printed `local` because its wrapper used that fallback when `SLURM_JOB_ID` was absent. | The agent kept the JSON collection report and `sacct` records to identify the job. The run and its outputs were unaffected. |
| 28 Dec, independent cap judge, report | On a solver copy, 78 items were current and 71 stored copies intact. Both scores traced to the GPU command and build. The wrapper's `local` label surprised the judge, who wanted an easier way to find the job. | The worker record, collector and accounting agreed on the job. The GPU slice ID also matched. Added the [job lookup](../praxic/guide.md#check-trace-and-compare) beside `trace`. Use `show` on the raw GPU output. |
| 28 Dec, hexahedra tracer and maintainer, report and probe | A single-rank H2 job on `7c4bc26` failed after one second with `libcublas.so.12` missing. The wrapper only loaded modules if it saw `SLURM_JOB_ID`. The tracer found the log and `work_files` in `collect` helpful. | The environment worked as intended. Reproduced the failure. The [guide wrapper](../praxic/guide.md#using-modules) checks for module setup and uses `OMP_NUM_THREADS` for cores per rank. It passed on both machines. |
| 27 Dec, cluster scout, report | Expected the full Python test set. The solver's CMake skipped it because the selected interpreter lacked pytest. | Outside Praxic. Choose a solver test environment. |
| 27 and 28 Dec, coarse solver, field updates, integration, field update judge and hexahedra solver, reports and logs | Six local runs saw zero GPUs despite a visible device. Field updates hit this twice. The hexahedra solver found the message actionable and ran with `CUDA_VISIBLE_DEVICES=0`. | Diagnostic fixed in `22b3c04`. Local devices remain opt-in on a shared machine. |
| 28 Dec, hexahedra tracer, report | On `7c4bc26` the local H3 trial stopped before the command ran because the agent forgot to offer a GPU. The message explained how to set `CUDA_VISIBLE_DEVICES=0` and `work_files` listed `in-entry` and `in-exe`. | Worked as intended. The agent found the recovery instructions helpful. |
| 28 Dec, hexahedra solver, reports | The local H3, H4 and H4e CUDA trial reported that the worker had zero GPUs. The agent had omitted `CUDA_VISIBLE_DEVICES=0`. | Following the example in the error message, the agent set the variable and retried `cap-smoke` on the laptop. It succeeded in 16.124 seconds. The agent verified the output and plan and confirmed both local studies passed with the device set. |
| 28 Dec, solver and field updates, log | Expected the submission GPU option on local runs too. CLI `run --gpus` and Python `run(gpus=...)` both failed. | Works as intended. Offer devices through the environment and reserve them on the template. |
| 27 Dec, cluster scout, report | A different requested GPU partition returned nothing to run and no warning. Expected a new measurement or a warning. | Fixed in `b3892f5`. Warn on reuse with a different or unknown previous partition. |
| 27 Dec, Praxic reviewer, probe | Two ways to miss that warning were automatic collection and a raw partition flag. No explicit destination also means no comparison. | Fixed in `22b3c04` for the two bypasses. Still declare model, slice and repeat as inputs. |
| 27 Dec, scout and tracer, reports | A submitted duplicate looked like another measurement. Collection distinguished six executions from one reuse. Changing the model invalidated all seven targets, restoring it reused them. The tracer confirmed fresh timings the same way. | Works as intended. Count `ran`. Use `compare` for dependencies and read the data for numerical comparisons. |
| 27 Dec, reviewer and rollout judge, probes | A named fresh benchmark merged with an equivalent cached dependency. Even two fresh targets could run once. | Fixed in `66b25ed`. Sixteen variants passed. Check older reports and repeat missing measurements explicitly. |
| 28 Dec, rollout judge and maintainer, probe | With both template and output called `solve`, the retry hint in `70a94bc` recommended `show solve`, which showed the output and no resources. | The job used the revised allocation. In `fbdf7cb` the hint points to the operation, in this case `show solve:solve`. Python's `template_spec("solve")` also worked. |
| 28 Dec, hexahedra solver, report | In the composite H2 to H4 study on `7c4bc26`, a CPU build and a 31-second GPU job finished. After a time limit edit, submitting three CPU workers ran just the five audits with two operations unchanged. | The warning about reusing a 308 MiB field from a GPU partition was useful. The audits needed that exact field. Both reductions worked, 31 items were current and 30 copies were intact. |
| 28 Dec, hexahedra solver and composite judge, reports | A script recorded `local` on a cluster job because a single rank on one node received no `SLURM_JOB_ID`. A device check conditional on that variable never ran. | The solver found the job through `show`. Accounting and the GPU log identified the slice. The judge recommended passing the expected device explicitly. The [guide](../praxic/guide.md#using-modules) now warns against that condition. |
| 28 Dec, landing study, report | Two small GPU cases had a combined budget of 52 seconds. On `7c4bc26` the agent tried `submit --minutes 1` and learned from the refusal that the minimum was two minutes. | Retrying with two minutes. The agent would like to see the minimum in `submit --help`. |
| 28 Dec, field updates, report | A separate 30-second CPU operation on `7c4bc26` hit the same two-minute minimum. The agent also asked to see it in the help. | Retried with two minutes. The warning on a separate CPU submission using a GPU snapshot was correct and useful. |
| 28 Dec, R2 field solver, report | On `7c4bc26`, `plan` showed `in-plan` and `out-data`. The agent passed the device model as text and set `CUDA_VISIBLE_DEVICES=0`. | The local GPU run worked. The cluster build was easy to declare and the collection report clearly separated running, unfinished and failed work. |

### Submitting, collecting and recovering

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 Dec, cluster scout, report | Two clients starting 8 ms apart submitted one operation twice. Both ran. Ordering by batch directory selected the older timestamp silently. Two separate studies worked. | Fixed in `755cb27`. Reserve once and refuse conflicting old batches before binding either. |
| 27 Dec, Praxic reviewer and judge, probes | Expected contention to be retryable. Two real CLI clients at a scheduler barrier gave one job, one log and one graph run. Recollection was stable. | Works as intended. Added the requested public regression test in `217744f`. |
| 28 Dec, independent patches judge, reports | Separate processes made several independent one-core `Study.run()` calls on the same small trial on `7c4bc26`. | All calls succeeded, including those whose jobs overlapped. The judge's trial ended with 52 current items and 52 intact stored copies. |
| 28 Dec, curved fields judge, report | The judge needed an interim finding while two other targets were still running. | `save()` exported the selected results that had already been collected. |
| 28 Dec, tracer integrators, report | In the H3 cap study on `7c4bc26`, `plan` showed `in-runner`, `in-archive` and `expect.md` before submission. The first collection imported four finished operations and listed two unfinished ones. | The agent could check file names and inspect the mesh audit while CPU controls ran. After the second collection, 38 items were current, 33 copies intact and all sources present. |
| 27 Dec, cluster scout, report | Slurm completed and `collect` exited 0 with unfinished work after an early stop and after cancellation. Both preserved the finished step. A longer resubmission ran just the missing step. | Exit fixed in `0c5fa48`. Leave room for the worker's one-minute margin. |
| 27 Dec, cluster scout, report | An exit of 23 and a timeout blocked a dependent, while independent work finished. Collection returned success, then an empty object. Logs and reasons disappeared unless copied first. | Fixed in `0c5fa48`. Poll `running`, expect exit 1 for incomplete work and retrieve the report and full logs by batch. |
| 27 Dec, Praxic reviewer, probe | Interrupting submission after acceptance could erase completed files or archive a queued worker's directory. A second rejected worker hid the first accepted ID. | Fixed in `1802bba`. Keep intent, known IDs and uncertain work until reconciled. |
| 27 Dec, rollout judge, probe | An older two-worker submission lost the second reply. The saved first ID hid a still-queued worker under the original batch name. | Fixed in `1202040`. Match all live workers of the older batch. |
| 27 Dec, Praxic reviewer, probe | Raw Slurm arrays produced element IDs the collector missed. It archived a live batch. | Fixed in `2f54938`. Recognize older array elements and require `--jobs` for new workers. |
| 27 Dec, Praxic reviewer, probe | An unreaped local launcher or a recycled PID could block a retry even after cancellation. | Fixed in `ab39522` for new registrations. Check old PID-only records on the original machine. |
| 27 Dec, Praxic reviewer, probe | Collection inside an edit survived rollback as a successful report with no binding. In another probe, dropping old bytes erased identical pending output. | Fixed in `66b25ed` for edits and `1802bba` for pending bytes. Collect before dropping files. |
| 27 Dec, Praxic reviewer, probe | A queue error on the second batch hid the first batch's failure. Retry silently reran it. | Fixed in `217744f`. Take one queue snapshot before archiving. |
| 27 Dec, rollout judge, probes | An uncertain submission hid a different failure. Killing the client just after archiving also lost the notice. | Fixed in `4c1c9d9`. Report both and retain unread failures. All 20 crash and pipe trials passed. |
| 27 Dec, rollout judge, report | A failure while other workers run can delay independent submissions. Flushing a report cannot prove a downstream reader consumed it. A crash can repeat a notice. | Works as intended. Save IDs and poll by name after a broken pipeline. |
| 27 Dec, tracer and solver, reports | A 150-second sweep lost its partial table. A 210-second CUDA build hit its limit. Another tracer build ran out of allocation time after slow CMake setup. | Limits worked. Reduced the sweep and allowed longer builds. No partial result became current. |
| 27 and 28 Dec, history and field update judges, reports | Six packing commands exceeded 15 seconds. Eight generation tasks exceeded 75 seconds. Expected to keep finished work. | Works as intended. Replacement packs matched. A longer retry kept 15 files and produced the remaining eight. |
| 27 and 28 Dec, tracer, solver and field update judge, logs | Three study checks rejected a boundary image, launch order and analytic continuation respectively. Praxic returned the failing command and diagnostic. | Outside Praxic. Corrected the study code or inputs before retrying. |
| 28 Dec, tracer, report | A missing library left an MPI rank waiting at cleanup. On retry launcher diagnostics mixed with CSV. | Outside Praxic. Checked the library at build time, fixed cleanup and had rank zero write the file. |
| 28 Dec, hexahedra solver, log | A summary assumed every trial used the same number of bytes. The archived traceback showed two different values. | Outside Praxic. After the script changed, the plan and run covered just the summary. Two earlier steps stayed unchanged and the export matched. |
| 28 Dec, rollout judge and manager, probe and report | On a copy, two collections of a pending GPU batch preserved all six recipes and path maps. A duplicate request was refused. An older running build also stayed reserved and its two outputs bound once. | After the switch the manager reported that all six stages of the full GPU job ran and were collected and scored. The scripts still point to `4c1c9d9`. |
| 28 Dec, rollout judge, probe | Interrupted an old private worker after one of two steps finished. The new collector kept that result and two polls agreed. Replaying a separate failed profile showed the old `trace=trace` mapping and preserved the successful result. | Worked as intended. Only the unfinished step ran on retry. Older archived reports can lack the work file map. |
| 28 Dec, rollout judge, probe | Both ranks of a real CPU job received the new paths on the first candidate. The allocation timed out during a later copy. | Finished copying separately. The release passed a two-process replay with a stand-in launcher. No second allocation was used. |
| 28 Dec, rollout judge and maintainer, probe | On `7c4bc26` and `0fe22f2` a simulated wrapper printed an ID and then failed its own option check. Praxic discarded the batch. Retrying queued a second job. | In `fbdf7cb`, failed stdout is visible in the error and collection report. Only a matching job name confirmed the ID. Retrying queued nothing more. No duplicate was reported on the cluster. |
| 28 Dec, rollout judge and maintainer, probe | On `8d7c543`, a warning mentioning an invalid account and a timeout together released a simulated job. Quoted advice and a wrapper's own diagnostic also allowed duplicates. | In `862e42c`, all three retries kept one submission. The five known refusals still released the batch with a site warning before them. |
| 28 Dec, rollout judge and maintainer, probe | A simulated successful exit printed an ID and a site notice. `8d7c543` kept the reservation but lost the reply during collection. | In `862e42c` both lines remained in `sbatch_stdout` through repeated collection. Accounting by name could confirm a different ID. |
| 28 Dec, rollout judge and maintainer, probe | In `862e42c` a fatal timeout or an explicit acceptance next to a known refusal let a simulated retry queue two jobs. | In `d73a15e` every substantive `sbatch:` line must agree on refusal. All six conflicting replies kept one submission. A wrapper that reports only a known refusal after accepting a job cannot be detected from that reply. |
| 28 Dec, landing study, report | On `7c4bc26`, planning before collection listed the pinned archive build again. After collection and checking, two CPU workers ran the four planned operations with one unchanged. | No extra build. All 35 copies verified, saved files and transfer digests matched, and staging names were clear. The agent asked to combine collection, checking and saving to avoid repeated startup. |
| 28 Dec, maintainer, probe | Tried the one-process example then in the guide on `7c4bc26` and the branch with simulated Slurm. | It stopped while the job was pending, exported both results after collection, read the archived report on a repeat and left the export untouched after an input edit. |
| 28 Dec, landing study, report | On `7c4bc26` one edit declared 20 operations. Collection combined batches from several workers while another job was live. | An eight-target export took about 35 seconds including checks, verification of 129 copies, saving and comparing 16 files and transfer. The agent found it workable. Individual costs were not measured. |
| 28 Dec, landing study, report | A later export on `7c4bc26` timed seven targets and 14 files separately. Collection took 3.02 seconds, checking took 0.62 and verifying 163 copies took 6.93. | Writing took 0.80 seconds and checking the saved files took 0.024. The agent found the two calls fast enough. The cause of the variation is unknown. |
| 28 Dec, hexahedra samples, report | In the R1 to R3 study on `7c4bc26`, separate submissions shared a study during the build, mesh generation, CPU comparison and GPU pilot. | All four succeeded. Collecting one while another ran worked. The agent checked the export digests, declared the slice archive as a local file and scored it. |
| 28 Dec, hexahedra target study, report | On `7c4bc26` a local three-core CUDA run with prescribed file names failed one of eight C++ tests. Sampling a log through `head` gave three correct lines and a traceback. | Praxic reported the right log and work names. The agent scored seven successful results while fixing the control. The closed pipe is covered by `8d7c543`. |
| 28 Dec, hexahedra target study, report | After moving the failed control into the final test build, the agent tried removing the operation on `7c4bc26`. Praxic listed the two affected outputs before proceeding. | Both had never been produced. `--cascade` removed just those bindings and the operation, leaving the failed log in history. The final test trace reached the archive, build script and environment. |
| 28 Dec, field updates, report | Passing two batch names to `collect` on `7c4bc26` raised `unrecognized arguments`. The agent expected a list like `check` or `plan`. | Open. Collecting each name separately worked. A still-running CPU batch exposed completed items for reuse. After transferring the study the agent verified 29 copies and 11 exports. |
| 28 Dec, hexahedra samples, report | A memory guard in the R2 benchmark failed, although Slurm reported `COMPLETED` for the worker. | `--json collect` identified the operation and showed the full 1.4 kB diagnostic. The agent separated the large runs so a failure in one would leave the other's results available. |
| 28 Dec, hexahedra solver, report | On `7c4bc26` a local H3 contact trial kept the diagnostic `invalid patch point`. With a repaired binary the same pair completed the GPU step, CPU audit and reduction. | `--json show` supplied the job record, partition and matching device identifier. The agent traced a summary difference to `sum()` on two Python versions and used explicit addition in the scorer. |
| 28 Dec, rollout judge, probe | Rechecked the final code at `c2fc8ae` on four study copies, with simulated Slurm and with readers closing pipes. | All 121 bound outputs stayed current. All 42 genuine refusal cases released the batch. Mixed replies kept a single submission. All 144 pipe cases passed. The judge recommended the reviewed commit for installation. |
| 28 Dec, maintainer, probe | Installed the reviewed `c2fc8ae` wheel alongside `7c4bc26`. Compared both versions on private copies of 47 local and 11 cluster studies with 1,252 bindings and one active batch. | All 58 pairs of `status` and `plan` reports matched. Both Python versions passed the 18 installed tests and all 19 package files matched the wheel. The checks used batch manifests without running copied scripts. |
| 28 Dec, hexahedra samples, report | On `c2fc8ae` one grid of a submission was collected while the next still ran. The exported archive copied with `cp` kept its read-only mode. | Praxic marked just the second as unfinished, so the agent could check the first early. The agent's export now compares hashes before copying. |
| 28 Dec, hexahedra samples, report | Wanted to pin the GPU model when combining cluster results on the laptop. | Works as intended. Passed the expected name as an argument and checked the model recorded in each archive. |
| 28 Dec, hexahedra tracer, report | Slurm refused four CPUs per task on a partition that allows two. Praxic showed the error and how to recover, but its extra hint was about memory. | Open. Used `collect --confirm-ended` and another partition. A hint about CPUs would help. |
| 28 Dec, hexahedra tracer, report | Continued a study made with `7c4bc26` on `c2fc8ae`. | Worked without migration. All 95 stored copies were intact. |
| 28 Dec, coarse solver, report | Cancelled one pending build after a local compile found an error. | Worked as intended. Only that batch stopped and earlier results stayed. |
| 28 Dec, coarse solver, report | The next submission after that cancellation stopped and asked to collect the cancelled batch first. | The hint was enough. Open request to mention `collect` in the reply to `cancel`. |

### Moving studies and checking evidence

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 Dec, cluster scout, report | The laptop launcher ran the previous CLI and rejected `submit`. A source checkout could also shadow the intended package. | Installation issue. Activated the study environment outside checkouts and matched all 19 package files on both machines. |
| 27 Dec, scout and reviewer, report and probe | A database-only transfer passed `verify` while two source files were missing. Restoring different bytes should still leave results stale. | Fixed in `1b78c93`. Check presence and stored integrity with `verify`, freshness with `check`. |
| 27 Dec, scout and reviewer, report and probe | Two imports under one prefix kept all six items current and traced a local summary to remote work. Imported settings survived. Changing one invalidated a claim and reverting it allowed reuse. | Works as intended. Import again for later changes. |
| 27 Dec, Praxic reviewer, probes | A new submission from an old checkout ran a worker that ignored settings. Wrong bytes passed both checks. An old collector also removed new logs. After an edit, the old setting was hard to recover. | Fixed in `11df1df` and `6090aab`. New writes require format 10, workers are pinned and runs retain applied settings. |
| 27 Dec, rollout judge and manager, probe and report | An already collected old result still passed silently. Importing an active old result warned only once. The audit found no affected live results or missing worker IDs in 11 batches. | Warning fixed in `fdf2a19`. Repeat the named producer with `--fresh` to establish its settings. |
| 27 Dec, rollout judge, probes | Expected read-only inspection to preserve format 9. A write upgraded it. Newly started old clients refused it, but a Python client left open could still write. | Works with a coordinated switch. Stop old clients, retain queued workers' installations and reactivate every shell. |
| 27 Dec, rollout judge, probe | Repeating identical inline declarations in two old copies failed because old bindings lack ownership information. | Intentional in `11df1df`. Bind the existing name or create a new operation with its own value. |
| 27 Dec, manager and rollout judge, report | Expected existing work to survive the switch. Seven laptop and two cluster copies kept 306 bindings. Two older jobs added 44 outputs with matching digests and no duplicate runs. A private run also finished during handover. | Works as intended. Switched both machines to `4c1c9d9` after review. |
| 27 Dec, rollout judge, probes | One live copy missed a later result. Another caught the batch twice during archival. Copied scripts and cancellation still targeted the original paths and jobs. | Open. Copy after writers finish. Inspect copies, cancel only from the original. |
| 27 and 28 Dec, field update and integration judges, reports and logs | A missing source archive and a deliberately partial snapshot prevented full verification. Many declared paths were outside the study. | Works as intended. Copy the sources too and state which targets and hashes were actually checked. |
| 27 and 28 Dec, tracer timing, projection, solver and field update judges, reports | Older failed or unused targets made whole-study checks fail even when the cited targets were current. All eight tracer studies verified. Seven timing studies had unrelated problems. | Works as intended. Check named targets, inspect their traces and account for the unused ones. |
| 27 and 28 Dec, history, field update, tracer timing and workflow judges, logs | Seven guessed data names failed, including three in one workflow check. One lookup confused data with an operation. Two reads asked for absent results. | Works as intended. Start with `list`, the target list or `show` and follow the producer. |
| 27 and 28 Dec, field update, solver and tracer judges, reports | Three early studies recorded executables as inputs. A current trace could not prove their build or cover later code. Judges rebuilt named revisions and checked the bytes or reran the relevant cases. | Open for external builds. Make compilation an operation and declare the exact source archive. |
| 27 and 28 Dec, solver timing, history and tracer timing judges, reports | Wanted to rule out silent repeats and missing trials. Seven traces survived the upgrade. Across 28 history reports and 16 timing batches the judges distinguished executions, failed attempts and shared raw data. | Works as intended. Match predictions and manifests against the recorded inputs and actual runs. |
| 28 Dec, field update and tracer timing judges, report and log | Two audits needed both old `tasks` and new `commands` keys. The field judge also expected JSON filenames for numbered results, a list of trace steps and a flat blob directory. | Private formats. Prefer `collect BATCH`, `show`, `trace` and `read`. Still open for auditing a whole batch through one interface. |
| 28 Dec, integration and workflow judges, reports | Three replays shared an allocation. Traces and readback let judges reproduce the comparisons, including all five workflow score exports. A separate numerical check still found a shared assumption. | Works as intended. Integrity checks complement independent scientific review. |
| 28 Dec, hexahedra solver, report | `save` exported one executable whose digest matched `show`. Wanted `import --only` to carry its producers without importing all 229 items. | Export worked. Selective import open. Kept the trace as a source pending a [decision](decisions.md#deferred). |
| 28 Dec, geometry judge, report | Eight current items and intact copies, three inputs and the shell fingerprint in a trace, and three byte-identical readbacks made review quick. Local history showed only an earlier failed copy command. | Works as intended. Successful local commands leave no batch archive. `show` on the operation identified the current template. |
| 28 Dec, geometry judge, report | Wanted the successful command and blob digests directly in `trace` to check binary provenance. | Open. Use `show` on the result for digests and on the operation for its present command. |
| 28 Dec, mesh study, report | Two names referred to identical Gmsh output. Praxic reused the conversion and ran only the check. Archived logs located failed Gmsh attempts and changing the geometry reran only affected work. | Works as intended. |
| 28 Dec, geometry judge, report | Wanted to tell pinned tetrahedra from the Gmsh rebuild despite identical bytes. Two traces distinguished the paths. All 13 items were current, 11 copies intact and the regenerated digest matched. | Works as intended. |
| 28 Dec, geometry judge, report | The mesh studies declared executables as inputs. Their digests alone could not establish the source revision. Independent rebuilds matched all 72 original rows and the separate import row from `read` byte for byte. | Readback worked. External builds still need separate evidence. |
| 28 Dec, mesh study, report | Added tag checks to the quality program for the junction fixture, declared the new binary by digest and kept the same result name. The run was current and `save` returned the expected four rows. | Works as intended. A private temporary directory also avoided work file collisions. |
| 28 Dec, tracer geometry judge, log | Looked for a study to copy and verify for the geometry claims. Found only build logs in the expected directory. | Outside Praxic. Asked the author what evidence was recorded and checked the code independently. |
| 28 Dec, hexahedra tracer, report | Three extractions and 19 paired GPU flights finished in 16.39 seconds with 61 intact copies. Adding scores left all 22 earlier steps unchanged. Only the 19 new jobs ran, in 2.219 seconds. | Worked smoothly. The second verification found 84 intact copies. |
| 28 Dec, hexahedra tracer, report | Expected `save(check=True)` to write and then verify. No files appeared and no exception was raised. Suggested `verify_saved` or `check_only`. | Works as documented. A separate `save` followed by `save(check=True)` matched all 57 outputs. Naming remains open. |
| 28 Dec, hexahedra tracer, report | For the H3 and H4 references and H2 control on `7c4bc26`, the agent used `verify()`, `save()` and `save(check=True)` across nine studies to restore 169 named exports from collected copies. | All digests matched, with no missing, different or out-of-date exports. Four summaries covering 3,318 data rows reproduced byte for byte in a separate directory. A small manifest let the agent share the results for review without committing raw exports to Git. |
| 28 Dec, curved fields judge, report | On a copy of `grade-h3`, `check` exited 1 with 188 current items and four unrelated H4 targets marked `not run`. `verify` found all 85 stored copies intact. `trace summary` showed that the summary was current and listed its inputs. | The judge found these distinctions useful. `save(check=True)` confirmed all 169 selected exports across nine studies, even though eight studies had unused targets. |
| 28 Dec, independent patches judge, report | On copies of the tracer studies, `check` named the unrelated targets marked `not run`. | The judge found it helpful to see exactly which targets were unused and confirm in `trace` that the results under review were current. |
| 28 Dec, curved fields judge and maintainer, report and probe | From outside the study, the judge expected `save()` to interpret a relative folder from the Python working directory. Reading there raised `FileNotFoundError` because the files were under the study directory. | Passing `folder.resolve()` worked. Reproduced both paths on `7c4bc26`. The [guide](../praxic/guide.md#storage) now explains the base directory and where to find the saved path in the report. |
| 28 Dec, field updates, report | On `7c4bc26` a second agent looked in `./export` after saving to `export` from a study in `cases`. The Python docstring omits the base directory. | The agent found `report["folder"]` helpful. The files were in `./cases/export` and the check passed. See [Storage](../praxic/guide.md#storage). |
| 28 Dec, hexahedra solver, report | A second agent expected `save(check=True)` to write and verify. The first call reported both files missing. Suggested `dry_run`, clearer help or a Python example. | Saving first and checking afterward worked. The [guide](../praxic/guide.md#storage) now shows both calls in Python. |
| 28 Dec, hexahedra solver, report | An edit to the export step of the H2 to H6 input script put both outputs out of date. `check` and `trace` identified the changed script and showed the old and new hashes. | Worked as intended. With frozen copies of the script and executable in a separate input folder, all nine items were current and all nine stored copies were intact. Both outputs matched the originals byte for byte. |
| 28 Dec, hexahedra solver judge, report | Wanted to separate pending work from results ready for review. Verification found 29 intact copies, `check` singled out the pending archive and three current traces gave useful input chains. | Works as intended. |
| 28 Dec, flight judge, report | The pilot copy had 85 current items and 84 intact stored copies. A score traced to the expected 12 assumptions, including the executable and scripts. All 57 saved files matched. | Useful as expected. The executable was an input, so tying it to a revision still needed a rebuild. |
| 28 Dec, tracer study and rollout judge, reports | The pilot used an absolute path to a predictions file in a Git checkout as an input to every flight. Appending the next study's predictions put 38 GPU results out of date and left 19 scores waiting. A plain run would have repeated the flights. | Praxic correctly noticed the edit. Pointing the input at the original frozen copy restored all 85 current items and 84 intact copies with no reruns. See the [proposal for run notes](decisions.md#deferred). |
| 28 Dec, field updates, report | Wanted to check the stored bytes of one expensive target and its inputs. `verify TARGET` rejected the name. | Open. Whole-study `verify` found 14 intact copies. Use `check TARGET` for freshness and `trace TARGET` to see the inputs. |
| 28 Dec, field updates, report | For the hexahedra CPU control on `7c4bc26`, the agent added ten NumPy scoring operations in one `Study`, using named raw results and frozen input files. | `verify` found all 150 stored copies intact. `check` found all four primary scores current. The result names made it easy to trace each sweep and solver variant and distinguish the two executable hashes. |
| 28 Dec, independent patches judge, reports | Read-only checks on a copy of `cases` on `7c4bc26` found 190 current items, 150 intact stored copies and all sources present. | `trace` and `path` made it easy to match all 40 untracked exports. The judge found no stale or damaged input behind any reported number. |
| 28 Dec, independent patches judge and maintainer, reports and probe | `trace sem20-coupled-bump-scores` showed the grading factor and listed the locally built executable as an assumption. The judge had to rebuild from source and replay the endpoints to check the link. The judge wanted the build in the graph. | The installed guide showed a build script without its source input. The new [build example](../praxic/guide.md#build-the-executable-from-source) ran on `7c4bc26`. The trace reached the source and a second case reused the binary. |
| 28 Dec, rollout judge, probe | Checked for unwanted repeats or changes to older commands. All 236 templates in 34 copies retained their specifications and recipes on redeclaration. All 1,793 bindings stayed unchanged. Fresh declarations found no collision in this sample. | Worked as intended on the first candidate. |
| 28 Dec, rollout judge, probe | A two-rank CPU check passed and an older build yielded both outputs on a copy. Collecting another old GPU batch on separate copies gave the same report, trace and digest in both clients. | Worked as intended. Each copy gained one run without duplicates. |
| 28 Dec, rollout judge, probe | After freezing the predictions, the old and new clients agreed across 34 copied studies on 1,793 bound results, 3,137 checked copies and 843 current GPU outputs. Several outputs can come from one run. | No reruns. The reviewer cleared `7c4bc26` with limits on all five claims. |
| 28 Dec, rollout judge, probe | All 34 studies had intact stored bytes. Four laptop copies already lacked eight source references in total. Five GPU outputs were waiting and four were out of date before the switch. | Unchanged. Check freshness and carry the source files separately. The largest field study kept 639 current GPU outputs and 1,416 intact copies. |
| 28 Dec, rollout judge, probe | A clone and an equal source under a new name reused the result. A fresh request ran once. Changing the visible output name put a consumer using `:own` out of date. | Worked as intended. Recreating a template with different file arguments can require a new run. |
| 28 Dec, rollout judge and maintainer, probes | The new tests exposed 25 failures including subtests on the first candidate. The release suite passed with eight Lean checks skipped by the reviewer. | The maintainer ran all 297 tests and 39 subtests with Lean. The installed release also passed 17 focused tests on both machines. |
| 28 Dec, manager and maintainer, report and probe | The manager switched both machines to `7c4bc26` after review. Read-only checks through the new links found nine current items on the laptop and four on the cluster. | Both installations matched all 19 package files. Kept `4c1c9d9` for a queued GPU job. |
| 28 Dec, hexahedra solver judge, report | After the switch, four named results stayed current, all 33 stored copies were intact and a trace was unchanged. `show` gave the expected job IDs and partitions. Files located with `path` matched the raw exports. | Worked as expected, including the job lookup for commands that could not see Slurm variables. |
| 28 Dec, hexahedra solver judge, report | The metric study copy had four current items, four intact copies and all sources present. `trace distortion.csv` identified all three assumptions, including the prediction outside the study. | Worked as expected. The judge could compare the CSV byte for byte with an independent rebuild and distinguish the Praxic result from the separate CTest log. |
| 28 Dec, charge judge, report | On `7c4bc26` the junction and cases copies had 4 and 40 current items, with 3 and 33 intact copies respectively. The judge found the program digest and original input paths useful in `trace`. | Worked as intended. All eight CSV files matched `read` byte for byte. |
| 28 Dec, charge judge, report | Guessed `trace mesh-h6` from the saved file `mesh-h6.csv`. No such data existed. | Works as intended. `list` made it easy to find the study name `junction`. |
| 28 Dec, flight judge, report | Copying the pilot alone left 12 items current, 13 missing and 60 out of date. `verify` identified the missing files in a sibling input folder. The judge wanted a single self-contained snapshot. | Copying the folder alongside the study restored all 85 current items and 57 matching exports. The diagnostic helped. Portable snapshots remain open. |
| 28 Dec, curved fields judge, report | On a separate copy of the pilot, `verify` listed all 13 missing paths under `../inputs/locked-pilot` and explained how to restore them. | The judge found the instructions helpful. After copying the sibling directory, all 84 stored copies passed verification. |
| 28 Dec, H2 high-k judge, report | On `7c4bc26`, standalone copies of `tilt` and `sources` had 25 and 61 current items, respectively. All 25 and 38 stored copies were intact, with sources present. | Neither study needed path repairs. `trace summary` followed all six traces back to the binary build. `path` let the judge compare all 18 exports byte for byte. |
| 28 Dec, solver tolerance judge, report | On `7c4bc26`, a private copy of the cluster study had 66 current items and 61 intact stored copies. The summary trace showed all 11 assumptions back through the executable. | No path changes were needed. `path` and `cmp` confirmed byte-identical raw, detail and summary files. The command log said `local`, but `collect` and batch history identified the Slurm job. |
| 28 Dec, hexahedra tracer, report | The H3 nested field study on `7c4bc26` built the binary once on a CPU worker, reused it on a GPU worker and planned only `score-nested` on the local copy. | Both collections worked. The agent checked two Q6 controls and a reviewer's CSV with `save(check=True)`. Local verification checked 24 objects and all five exports matched. |
| 28 Dec, independent landing judge, report | On H3 copies with `7c4bc26`, the local score was current and 182 stored copies were intact. Two cluster results were current, 29 copies intact and the trace reached the build archive. | As expected, the two Q6 CSVs brought over as files were local assumptions. Connecting them to the cluster results still took a manual digest comparison. |
| 28 Dec, independent nested tracer judge, report | `check`, `verify` and `trace` worked immediately on three study copies on `7c4bc26`. | The judge found it easy to compare five assumed inputs with the original results using `read` and `cmp`. |
| 28 Dec, independent nested tracer judge and maintainer, report and probe | Sampling a large field with `praxic read` piped to `head -c 1600` printed a Python traceback. The judge used a file or `path` without losing data. Reproduced on `7c4bc26`. | In `bb53b23` all 1600 bytes matched and the traceback disappeared. A later probe found a worker regression. Superseded by `8d7c543`. |
| 28 Dec, rollout judge and maintainer, probe | At `0fe22f2` closing a shared output pipe during the first step made a Python encoding warning kill the worker. Both steps stayed unfinished. On `7c4bc26` both finished. | In `8d7c543` both results were current. Collection, saving and import also finished. The child kept its signal setting. `show`, `trace` and `read` each delivered 1600 bytes and exited quietly with status 141. An undelivered failure appeared on the next collection. |
| 28 Dec, independent landing judge and maintainer, report and probe | The review on `7c4bc26` used 42 inputs and verified 43 stored copies. From the parent directory the judge looked for a relative export next to the study and found no file. | It was under the study. Rechecked relative and absolute folders in both modes. The `Study.save` docstring in `c2fc8ae` points to `report["folder"]`. |
| 28 Dec, independent step-cap judge, report | The judge opened two copies without path edits. One had 54 current items and 49 intact copies, the other 52 current and intact. | The traces reached both build archives, frozen fields and job records. Prior launch and CPU reference exports matched byte for byte. |

### Finding the source from a result

Before reading the handoff, the maintainer used only the guide printed by
`4be39ba` and command help. The commands ran in temporary studies on the
installed `7c4bc26`. Times below are approximate seconds since opening the guide.

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 28 Dec, maintainer as fresh reader, probe | The introduction pointed straight to the build. Searching for `compil`, `executable`, `binary` and `trace` found the [C example](../praxic/guide.md#build-the-executable-from-source) in 6 seconds. | At 10 seconds the first run printed 49 and `trace square-7` led through `square` to `square.c` and `compiler.txt`. At 14 seconds `trace square` reached the same files. |
| 28 Dec, maintainer as fresh reader, probe | Why did the trace list `in-program` under undeclared inputs? Searched for `recorded`, `digest` and `history`, then tried `show` on each name. | By 25 seconds the binary digest matched the program that ran. `show square` gave the source digest prefix and `show compile:square` gave the current flags. Added the [review steps](../praxic/guide.md#build-the-executable-from-source). |
| 28 Dec, maintainer as fresh reader, probe | No match for `C++` or `g++`. Capturing stdout first failed on quoting, then with `Permission denied`. Searching for `chmod` and `stdout` found a wrapper under Using modules at 43 seconds. Adding a script input to a template in use failed. | At 55 seconds a new template and result with a [wrapper](../praxic/guide.md#build-the-executable-from-source) gave 14. The trace reached the script, `energy.cpp` and the compiler report. A separate C++ run traced 81 back to `main.cpp` and `stats.hpp`. |
| 28 Dec, maintainer as fresh reader, probe | At 65 seconds, after editing `square.c` in a copy, `verify` passed, `read` still printed 49 and the trace still named the source. | `check square square-7` identified the changed file, the outdated binary and the waiting result. Pointing the study at the saved source restored both without a run. |
| 28 Dec, maintainer as fresh reader, probe | Declared a prebuilt binary and its source separately as a control. The result was also 49. | As documented, the trace stopped at the binary. Only the study with a build step connected it to the source. |
| 28 Dec, maintainer, probe | Repeated the C example on the branch after the fresh reader test. After changing the square to a cube and rebuilding only the binary, the old result still read 49. | In `f1cd064`, the trace showed only the machine for a matching build and both digest prefixes for the mismatch. Running the result again gave 343 and cleared the mismatch. The prebuilt control and the shortened trace still showed the executable. |
| 28 Dec, rollout judge and maintainer, probe | At `0fe22f2` swapping the work paths of two inputs in a template could hide an old executable digest or blame the spare program. The result still showed as out of date. | In `ea2ace7` the trace keeps the recorded path and digest when the recipe changes. Changing the spare no longer changes the account of the program that ran. |
| 28 Dec, rollout judge and maintainer, probe | Replaced the prebuilt input of an existing result with a later build of identical bytes. On `8d7c543` the trace led to the later source, and the original run was still current. | Expected under [R16](../praxic/graph/decisions.md#r16-three-kinds-of-records-data-operations-and-rules-2026-12-27). The port and contents match. The [guide](../praxic/guide.md#build-the-executable-from-source) now explains why identifying the original build requires keeping the original declarations. |

### Adding work to a pool

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, workflow implementer, probe | An early version refused to use a collected parent while unrelated work in its batch was running. | Partial collection now records the finished names. A second command used the parent before the unrelated command finished. |
| 29 Dec, workflow implementer, probe | A simulated missing entry hid an addition at archival. A separate interrupted submission released its names after early import. | Collection now rejects a missing entry with a staged manifest. An unresolved submission keeps its reservation even after import. |
| 29 Dec, workflow implementer, probe | Changed the input of the same operation between rounds in the guide example. | One local Slurm stand-in job produced 16 and 64. Real Slurm and network storage remain untested for additions. |
| 29 Dec, independent workflow reviewer and implementer, probes | A reported failure kept blocking a corrected parent. A fast case could not be corrected until the slowest sibling finished. | Imported names now release individually. Reuse, a local rerun and replanning the corrected parent with its child all worked. Old failures stay in explicit reports. |
| 29 Dec, independent workflow reviewer and implementer, probes | Copying an addition without preserving hard links blocked unrelated work in the same study. A broken entry could interrupt final collection of a local run. | Equal bytes recover after copying. Damaged admission records keep their reservations while unrelated named work and local collection continue. |
| 29 Dec, independent workflow reviewer and implementer, probes | One large batch delayed additions. The text of a poll with 200 successful additions was too long to scan. | Rotating queues let the added command take the second slot on one core. The 200-addition report fit in fewer than 20 lines, with individual reports available by ID. |
| 29 Dec, independent workflow reviewer and implementer, recheck | Collecting a parent changed how a retry described its input. Old archives interrupted collection and blocked children repeated a failure notice. | Retries compare the published bytes. Archives without a pool use their batch name. Each independent failure gets one notice. Queued additions now fit in a short summary. |

### Different workers in one pool

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, workflow implementer, probe | An idle CPU worker closed admission while a pending GPU job could still take an addition. A CPU worker waiting to post-process stayed after the GPU job timed out. | Jobs now retire individually. Collection shares terminal scheduler outcomes with waiting workers. Both controlled interleavings passed with Slurm stand-ins. |
| 29 Dec, workflow implementer, guide example | The mesh, solve and post-processing commands recorded their visible devices. | One submission printed `-1`, `7`, `-1` for the steps with simulated device 7. No cluster or real GPU was used. |
| 29 Dec, workflow implementer, stale listing probe | Hiding a departure at entry 1 hid the accepted addition at entry 2 from collection. | Collection checks for additions beyond a missing entry and stops before archival. A retry recovered the unfinished operation. |
| 29 Dec, independent reviewer and implementer, probes | A requeued slot looked dead, an absence probe could turn success into failure, and short CPU work starved GPU solves. | Prefer live registrations, retry publication and let cores drain for ready GPU work. Controlled regressions passed. |
| 29 Dec, workflow implementer, CLI probe | 200 pending commands repeated the same advice. | Text groups the cause once. JSON still explains each command. The shortened guide example printed `mesh` and `7` with Slurm stand-ins. |
| 29 Dec, independent reviewer and implementer, recheck | A dead incarnation hid a requeued worker. A probe left behind crashed takeover. A peer's GPU claim kept spare cores idle. | Each worker ID now has its own lease. Takeover tolerates probe directories and only unclaimed GPU requests hold capacity. A retry after GPU timeout reused the finished mesh. |
| 29 Dec, independent reviewer and implementer, timing probe | One GPU job held back 60 short commands behind a long one. At ten seconds 32 commands lacked results in the local reproduction. | With holds limited to CPU work another live kind can run, all results arrived in 8.49 seconds on one job, versus 8.45 seconds on main. |
| 30 Dec, cluster operator | Wanted to know if a mixed worker could check the queue. | A compute job ran `squeue` in 6 ms. Testing a full mixed pool on the cluster remains open. |

## Poisson studies, 29 December 2026

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, landings worker | Expected the guide's Python check to cover added work. It missed a failed addition, and reading `running` on that addition raised `KeyError`. | Reproduced both locally. The guide and CLI now use the pool's `succeeded` flag. Additions report their own `running` and `succeeded`. |
| 29 Dec, refinement worker | Tried to collect finished parents in a waiting local pool from another host. Collection archived the live pool, so the worker crashed and the next addition was refused. | Reproduced locally. A visible local run elsewhere now blocks edits and batch changes, names its host and explains explicit recovery. |
| 29 Dec, refinement worker | Checked a failed allocation against the graph. The worker lost its heartbeat directory, but all 72 results were current, 55 copies intact and the job provenance visible. | Kept the evidence. The launcher now stays visible through archival. |
| 29 Dec, study manager | Expected a study lock to protect two hosts. Both obtained the same locks in a shared filesystem probe. | Documented the single-writer-host limit and proposed how to enforce it across all writes. |
| 29 Dec, refinement worker | Expected remote status to show progress. It reported 18 unfinished operations in a live local pool, even as the finished count grew. | Read-only status now names the host and distinguishes finished results, recent claims and queued work. A stale heartbeat cannot release the pool. |
| 29 Dec, refinement worker | Status counted one queued and one running operation but called the compiler output unrun and advised another run. | Reproduced with a blocked compiler and dependent command. Status advises collection. Plans and checks identify pending work by operation and batch. |
| 29 Dec, landings worker | Expected to follow a live build. JSON showed the running operation and three outputs with no recorded run. | Kept progress separate from freshness and linked the outputs to the pending operation. |
| 29 Dec, landings worker | Wanted the allocation and exact Slurm options before paying for a job. Had to combine a plan with a hand-built test request. | Added `submit --dry-run`. Compared both previewed requests with the arguments received by a Slurm stand-in. |
| 29 Dec, speed worker | Found memory units and the partition option in help but no way to inspect the job request. | Help now points to the dry run. Python and JSON return the allocation and arguments for each job. |
| 29 Dec, landings worker | Needed to size one worker for many independent references. Had to read scheduler code to learn whether spare cores would be used. | Verified the parallel execution test and showed four one-core operations sharing one job in the guide. |
| 29 Dec, maintainer, probe | At first publication a second host saw a local pool without an owner. Confirming one stranded pool also failed during acknowledgment if another remained. | Publish the owner first. Acknowledge only delivered reports without trying to recover unrelated pools. |
| 29 Dec, maintainer, probe | A simulated stale listing hid a completed local result during recovery from another host. | Final collection now checks missing publications for local runs too. After a retry, the recorded bytes were available. |
| 29 Dec, landings manager | Needed to preserve evidence for judges. The guide distinguished tracing current inputs from checking the recorded run. | Asked judges to use copies and both checks. |
| 29 Dec, landings worker | Looked for separate build and run steps. The guide explained fresh directories, executable handling and folder inputs. | Chose source snapshots and immutable plans. |
| 29 Dec, landings worker | Expected initialization to leave handover files alone. It succeeded in place and printed one path. | Kept the handover in the study directory. |
| 29 Dec, landings worker | Expected a copied study to record the build. Python showed the staged inputs and submission returned pool and job IDs together. | Saved the submission report with the audit. |
| 29 Dec, landings worker | Needed to distinguish a successful build from a finished allocation. Collection showed what ran, empty problem lists, the finished job and archive. | Saved the collection report. |
| 29 Dec, landings worker | Expected dependencies in a plan. It also named staged files for all 19 operations and submission kept the build current. | Checked the wrapper interface and saved the plan and submission. |
| 29 Dec, landings worker | Needed a parent while other work ran. Collection exited 1 for unfinished work and the parent was readable immediately. | Kept the partial report. |
| 29 Dec, landings worker | Wanted to use a spare core while two operations ran. After partial collection, the first addition recognized ten current operations and accepted fourteen more. | Kept the ID and report. This exercised additions on a real cluster. |
| 29 Dec, landings worker | Wanted to attach related plans together. One addition accepted sixteen dependent operations and the pool acknowledged closure. | Avoided another submission. |
| 29 Dec, landings worker | Wanted to keep reference and build work off GPU workers. Plans showed four GPU and 29 CPU tasks. | Checked counts before submitting each set of targets. |
| 29 Dec, refinement manager | Needed a handover for independent review. The guide explained how declarations affect traces and which checks cover the underlying bytes. | Requested portable inputs and review on a copy. |
| 29 Dec, refinement worker | Wanted to avoid hidden working-directory dependencies. The guide clarified path and value arguments and compiler handling. | Used relative source paths and frozen compiler records. |
| 29 Dec, refinement worker | Expected to initialize a study from another directory. Global `--root` worked with initialization and status. | Confirmed the empty study without writing to the working directory. |
| 29 Dec, refinement worker | Needed four archives in a folder and an input with a specific suffix. Python file ports worked and the plan showed the names. | Checked the recipe and ran the mesh operation. |
| 29 Dec, refinement worker | Needed the results of a local allocation to survive transfer. After keeping all changes on one host, 166 entries were current and 106 stored copies intact. | Confirmed the single-host workaround. |
| 29 Dec, simulation manager | Needed to prepare a study for fresh judges. Handover instructions explained that declared sources travel with the graph. | Requested a portable study. |
| 29 Dec, simulation merge worker | Looked for build provenance. The compiler example and explanation of current declarations showed why to retain old sources and name new replays separately. | Kept integration checks separate from the replay graph. |
| 29 Dec, speed manager | Expected setup and cluster instructions. The guide also described distinct repeats, GPU provenance and preserving build evidence. | Passed these points to the worker. |
| 29 Dec, speed worker | Looked for run and submit syntax. Learned how to handle wrapped binaries, copied graphs and additions. | Chose an archived source, a binary output and distinct repeat inputs. |

### Independent checks and recovery

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, simulation judge | Moved the study and traced three results back to the build. | All 81 names were current and the score trace matched byte for byte. |
| 29 Dec, simulation judge | Checked renamed evidence without replacing files. | All 13 exports matched. |
| 29 Dec, workflow judge | Compared a study and four archived reports across versions. | The answers matched and reads preserved the archives. |
| 29 Dec, workflow judge | Observed a remote chain and recovered a killed pool despite delayed result listings. | Kept the finished result and reported both gaps. Remote status now warns that progress can lag. |
| 29 Dec, workflow judge | A new addition failed under older workers despite scheduler success. | The pool reported failure, the child was blocked and independent work survived. |
| 29 Dec, workflow judge | A shortened override archived a live copy. Direct graph edits bypassed study checks. | Require full option names and use `open_study` to edit during a run. Reject read-only changes before writing blobs. |
| 29 Dec, simulation judge | Changed one folder member and intent for two fresh replays. | Both ran without recompiling. Earlier material stayed intact. |
| 29 Dec, speed code judge | Reviewed a transferred study without cluster access. | All 20 exports matched and traces identified historical assumptions. |
| 29 Dec, workflow judge | Delayed launcher and directory lookups let collection report success and archive a live pool. | Reproduced at startup and while idle. Publish ownership in the manifest and require positive evidence before recovery. |
| 29 Dec, workflow judge | Locks worked only on one host. Editing during execution kept a successful result stale. Verification created an absent cache. | Retained one-host guidance and separate freshness checks. Verified that inspection leaves the cache absent. |
| 29 Dec, speed design judge | Wanted to distinguish jobs from devices on a copy. | Job, host and slice records remained visible. |
| 29 Dec, simulation judge | Changed one population file for a fresh replay. | Only that replay ran and the prior field stayed stable. |
| 29 Dec, workflow judge | A preview proposed a job that auto-collection skipped. Settled requests matched both actual calls. | Plans and inspections identify finished work awaiting collection. Preview explains why actual submission can differ. |

## Poisson studies, second round, 29 and 30 December 2026

### Landings

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, controls worker | A CPU addition used collected GPU fields but warned about the partition. | Kept the device records. CPU readers now skip that warning. |
| 29 Dec, controls worker | Four GPU parents finished. An accepted follow-up still showed as unrun and could not be read. | `show` now names the pending batch. Reading still requires collection. |
| 29 Dec, controls worker | Wanted to separate scoring from new fields. | Added just 11 scores and submitted two GPU banks separately. |
| 29 Dec, controls worker | Three 2400 MiB controls named first waited behind 1700 MiB cases. An extension was accepted. | Longer and larger ready requests go first. All three started in the first wave in a replay. |
| 29 Dec, controls worker | Four separate score additions kept workers busy but repeated the same GPU warning. | Kept admission and removed the repeated warning for earlier inputs. |
| 29 Dec, controls worker | Wanted more time for two controls after the diagnostic trial. | Collected its inputs and submitted just those two commands. |
| 29 Dec, controls worker | Named one diagnostic and expected the full branch. | One addition accepted preparation, two controls, a trial and scoring. |
| 29 Dec, controls worker | Expected one archive for the original work and nine additions. | All appeared. A second pool took only the final score. |
| 29 Dec, controls worker | The pool closed before the last score could be added. | Submitted it with another escalation. Proposed waiting across additions. |
| 29 Dec, controls worker | Wanted to queue a follow-up despite two busy cores. | Seven operations joined the existing pool. |
| 29 Dec, controls worker | Two additions looked unrun despite measured CPU use. Timing and memory appeared after collection. | Linked pending additions to `show` without changing the last recorded run. |
| 29 Dec, controls worker | Expected an added scorer failure to matter even when Slurm completed. | Exit 1 and the nested log identified the bad key. Other work survived. |
| 29 Dec, build worker | Wanted an archive and compiler manifest to determine a clean build. | Checked staged names in the plan and saved job and pool identifiers together. |
| 29 Dec, controls worker | A helper with incompatible arguments interrupted an edit. | No stray work remained. Correcting the helper scheduled only the comparison. |
| 29 Dec, build worker | Polled during a compiler run and saw unfinished work. | The next poll archived the build and verification found five intact copies. |
| 29 Dec, controls worker | Wanted to check source and header locations before adding a build and census. | The plan named both paths. Nine new operations used 126 earlier ones. |
| 29 Dec, census worker | Expected two independent commands at once on two CPUs. | Fourteen operations shared one job. Four census results were readable. |
| 29 Dec, replay worker | CPU replay kept the GPU fields and warned about the earlier partition. | Kept reuse and limited partition warnings to measurements and worker reuse. |
| 29 Dec, controls worker | A geometry check needed only CPU summaries but warned about distant GPU ancestors. | Four small operations sufficed. Earlier inputs alone no longer trigger warnings. |
| 29 Dec, controls worker | Wanted to use a new executable on spare cores. The earlier plan included linking. | Collecting the build first left only data preparation and measurements. |
| 29 Dec, controls worker | A request for controls listed a preparation step named after its trial output. | The plan confirmed shared preparation and no GPU work. |
| 29 Dec, census worker | Collected a parent and added scoring while four sites were pending. The old example missed additions. | The guide checks success across the whole pool. |
| 29 Dec, controls worker | Needed to share only closed cases during other runs. | Saved and checked 145 files, about 150 MiB in six seconds. |
| 29 Dec, reach worker | Found staging and addition advice, but the Python poll checked only the original batch. | Used exit status. The example now covers additions. |
| 29 Dec, controls worker | Wanted wide checks first after four fresh parents. | Submitted them separately and added short work later. Workers now prefer larger equal-time requests. |
| 30 Dec, census worker | Expected hundreds of declarations to be slow on shared storage. | Grouped edits for 388 and 192 targets took about 2.6 and 2 seconds and retained pilot results. |
| 29 Dec, controls worker | Wanted to share older census files while a pool ran. | Saved and checked 14 files in a separate directory. |
| 29 Dec, controls worker | Expected build evidence alongside an exported binary. The saved file lacked execute permission. | Kept source digests and logs and used a private executable copy. |
| 29 Dec, controls worker | Wanted a negative control without a GPU rerun. | Added seven operations using an earlier score and protocol as evidence. |
| 29 Dec, reach worker | Imported 145 files and supporting inputs in one transaction. | A staged folder and three local checks worked independently of the live study. |
| 29 Dec, controls worker | Needed a recount while unrelated controls ran. | Added 40 panel operations without rescheduling any fields. |
| 29 Dec, reach worker | Wanted the same selection in two isolated studies. | Read both plans and submitted the two parents in one job. |
| 29 Dec, controls worker | Wanted to decide each comparison after inspecting earlier results. | Three successive additions shared the live allocation. |
| 29 Dec, controls worker | A preparation name reflected a different output of the same command. | The plan confirmed the correct input and only the missing control ran. |
| 30 Dec, census worker | An addition waited over 80 seconds despite a free core. There was too little memory. | Allow memory headroom. Status does not measure free memory per worker. |
| 29 Dec, reach worker | Expected the earlier queue report to turn into a complete parent report. | Both parents finished, all four files verified and hyphenated output names worked. |
| 29 Dec, controls worker | Wanted one more marginal comparison near walltime. | Checked the plan, added six operations and reused 17. |
| 29 Dec, reach worker | Expected a tracked mesh exporter to run as the program itself. | It ran without a permission change. The script, compiler and archive remained visible. |
| 29 Dec, reach worker | Wanted to inspect a few cases before adding the rest. | Reused the mesh and read small CSV results directly. |
| 30 Dec, census worker | Status briefly counted 15 running on 14 cores. Collection then counted 14. | Polls span changes. Use execution logs and accounting to measure concurrency. |
| 30 Dec, census worker | Expected wider commands to start as lighter tasks freed memory. | Collection showed the smaller of the two wide requests running first. |

### Refinement

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, reference worker | Needed separate memory figures for compilation and solving. | `show` gave executable digests and peaks of 602.6 and 69.8 MiB. |
| 29 Dec, reference worker | One core and `cpus: 0` looked inconsistent. | Text now says `CPU IDs: 0`. JSON keeps the assigned list. |
| 29 Dec, reference worker | Expected relative sources and CSV archives to move with the graph. | All 44 copies verified and 53 names were current without edits. |
| 29 Dec, reference worker | Wanted to transfer results after an interrupted pool. | Verified 55 copies and 72 current names after transfer and kept the reports. |
| 29 Dec, reference worker | Nineteen separate declarations on shared storage took about 50 seconds. | Switched to the guide's grouped transaction. |
| 29 Dec, reference worker | Expected grouping to save startup time. | Fourteen declarations in one edit took 1.74 seconds. |
| 29 Dec, reference worker | Changed the mesh and expected to retain builds and classification. | Fourteen solves, integrations and comparisons ran without rebuilding. |
| 29 Dec, replay researcher | Wanted a portable build with tracked compiler inputs. | Initialized a separate study and froze sources using the guide. |
| 29 Dec, build worker | Wanted library compilation independent of later driver edits. | A preview confirmed the separate core build. |
| 29 Dec, build worker | A live remote compiler appeared unfinished with advice to collect. | Avoided remote collection. Status now names the owner and warns of delayed progress. |
| 29 Dec, reference worker | Called `read_text` on the string from `study.path`. | Documented `open` and wrapping the string in `pathlib.Path`. |
| 29 Dec, replay researcher | Wanted local inputs without the cluster compiler. | Eight operations finished in six seconds with executable and memory evidence. |
| 29 Dec, build worker | Compiler diagnostics went to a failed output and the command log was empty. | Mirror diagnostics to stderr. Proposed retaining selected failed files. |
| 29 Dec, reference worker | Needed a portable pair of fields and their inputs under nested paths. | A dictionary of export names worked for all 27 files, including results and sources. |
| 29 Dec, reference worker | Added one local recount after a CPU allocation. | Only that command ran. Verified 334 current names and 195 stored copies. |
| 29 Dec, replay researcher | A healthy remote GPU build looked unfinished and invited collection. | Used accounting instead. Remote progress now identifies the original host. |
| 29 Dec, reference worker | A fresh extraction also refreshed sibling outputs needed by expensive work. | Split the plans. All four commands now explain sibling outputs and downstream work in help. |
| 29 Dec, replay researcher | Expected an archived build to survive transfer and run again with a GPU. | Reused the binary and recorded the device. Initially looked outside Praxic for job details. |
| 29 Dec, replay researcher | Checked whether the stripped environment also hid allocation details. | Confirmed job and partition in the execution record. |
| 29 Dec, replay researcher | One trace failed. Eleven independent commands survived and the aborted output was unavailable. | Used the log and added per-case diagnostics. Proposed retaining selected failed files. |
| 29 Dec, reference worker | Expected a separate supplementary replay to leave frozen evidence intact. | All 334 names and 195 copies still checked without original paths. |
| 29 Dec, build worker | Fixed a failed link and expected earlier steps to survive. | Only compilation and the solve ran. All 35 names were current. |

### Simulation

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, numerical worker | Wanted an independent build example. The guide covered compiler inputs and wrapped programs. | Pinned the toolchain and used relative sources. |
| 29 Dec, numerical worker | Initialization kept handover files. A list of template inputs caused an attribute error. | Validate input mappings and show an example with a hidden input. |
| 29 Dec, numerical worker | Expected the failed edit to roll back. A corrected mapping worked and five build outputs looked unrun. | Confirmed rollback. Reports now identify the pending build. |
| 29 Dec, numerical worker | Wanted to stage more work during compilation. | One edit added eight replays, with all nine operations visible and folders staged separately. |
| 29 Dec, numerical worker | Expected three operations and a particular C++ file suffix. | The plan confirmed both. Finished the CPU build before starting GPU work. |
| 29 Dec, numerical worker | Expected one pool to respect memory limits. | Twelve operations finished two at a time, all 71 names were current and compiler warnings survived. |
| 29 Dec, numerical worker | Needed a header with a fixed file name outside the command arguments. | The build and replay worked, both exports verified and warnings stayed separate from output. |
| 29 Dec, numerical worker | Wanted a folder reduction with three outputs and negative controls. | Saw expected control failures separately from command success. |
| 29 Dec, numerical worker | Checked three renamed exports and their origins. | All matched. Reports distinguished 81 names from 77 copies and recorded the interpreter. |
| 29 Dec, numerical worker | Changed the interpretation of a control after exporting. | The plan selected only the reduction. |
| 29 Dec, numerical worker | Wanted earlier data preserved after rescoring. | Only scoring ran and the compressed pairs matched the earlier export byte for byte. |
| 29 Dec, reference worker | Needed an isolated graph in an existing subdirectory. | Confirmed an empty study and followed guidance on portable source files. |
| 29 Dec, candidate worker | Wanted an independent graph with build evidence. | Confirmed zero data and operations and planned changes from one host. |
| 29 Dec, numerical worker | Rebuilt a 16-operation plan and moved only sources, inputs and stored data. | Verified 77 copies, 81 current names and three identical exports. |
| 29 Dec, reference worker | Moved the empty study before declaring its build. | Relative files resolved and one JSON report identified the pool, batch and job. |
| 29 Dec, candidate worker | Used the plan to preview a transferred library build. | Checked four file inputs and two outputs before submitting one job. |
| 29 Dec, reference worker | Expected CPU build collection to match job accounting. | Exit 0, the archive and job outcome agreed. No GPU was requested. |
| 29 Dec, candidate worker | A finished build still looked unrun before import. Expected a report after automatic collection. | Named collection recovered it. Reports now identify work awaiting collection. |
| 30 Dec, reference worker | Wanted fixed CSV and log names alongside a separate library. | Confirmed the planned paths and reuse of the library. |
| 30 Dec, reference worker | A link failed even though the scheduler reported completion. | Exit 1, logs and a blocked child identified the missing library. The fix reused the earlier build. |
| 30 Dec, reference worker | Wanted to inspect two finished operations while a worker remained available. | Read their results and added two commands reusing two others with no new job. |
| 30 Dec, candidate worker | Changed five driver files while keeping expensive libraries. | Folder bindings isolated the change and only linking was submitted. |
| 30 Dec, reference worker | Closed admission after adding a three-step chain. A finished operation still looked unrun. | Accepted work continued and collection made the output readable. Pending state now explains the gap. |
| 30 Dec, scoring worker | Needed a Python reduction with many inputs and a frozen prediction. | The guide covered folders, stable paths and unused dependencies. Used a separate study. |
| 30 Dec, candidate worker | Expected running and final polls to differ and the build trace to identify all sources. | Exit 1 became 0. Logs explained setup time and a separate status file preserved solver failures. |
| 30 Dec, reference worker | Expected a complete report after two additions. | All problem lists were empty, the pool ended and the selection remained readable. |
| 30 Dec, candidate worker | Wanted one recording before its sibling finished. | Read it early and later exported eight files, with 42 names current and 39 copies intact. |
| 30 Dec, candidate worker | Changed a forecast program while retaining a shared header and earlier pilots. | The folder binding reused libraries and submitted only two operations. |
| 30 Dec, candidate worker | Wanted to account for low CPU use in a short two-step job. | The saved link log attributed most of the time to configuration. No GPU was allocated. |
| 30 Dec, reference worker | Wanted a deliberate rejection retained while dropping a never-run unpack. | Read status during execution. The removal warning named eight outputs and the raw evidence survived. |
| 30 Dec, reference worker | Tried to add probes before their executable was collected. | The error named the parent. Submitted independent probes first and proposed waiting across additions. |

### Speed

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, timing worker | Checked optional API arguments after reading the guide. | Declared a build in one edit. |
| 29 Dec, timing worker | Needed an unused toolchain dependency in the build. | The plan showed it and submission returned job and pool identifiers together. |
| 29 Dec, timing worker | A live build appeared in status while its two outputs looked unrun. | Pending metadata links progress to collected freshness. |
| 29 Dec, timing worker | Added children during compilation. Plans still included the active build. | Checked repeat differences and the executable edge before execution. Plans now distinguish pending work. |
| 29 Dec, timing worker | Saw all ten consumers of an uncollected program but checked the queue to learn if it was running. | `show` now includes the pending operation and batch. |
| 29 Dec, timing worker | A running build was also unfinished. | Used operation state to avoid resubmission. The guide explains the overlap. |
| 29 Dec, timing worker | Expected the compiled digest to match and the next plan to omit the build. | Both held. Distinguished process memory from job accounting. |
| 29 Dec, timing worker | Wanted one GPU measurement with a shared executable. | Only that command entered the queue. |
| 29 Dec, timing worker | Checked a live GPU job with a 90-second wait for additions. | The job matched the queue and the unfinished result stayed uncollected. |
| 29 Dec, timing worker | Wanted one host for remote changes and reliable checks for additions. | Added a host guard. Use the pool's success flag or final exit status. |
| 29 Dec, timing worker | Collection returned 1 for an idle open pool despite ten readable rows. | Added a profile, closed admission and planned only the CPU consumer. Exit 0 requires the pool to end. |
| 29 Dec, timing worker | A CPU coefficient replay warned about the original GPU partition. | Kept the GPU timing warning and removed it for ordinary readers. |
| 29 Dec, timing worker | Collection returned 1 with no unfinished original work. Only an addition was pending. | The pool success flag covers additions and the text summarizes them. |
| 29 Dec, timing worker | Expected the added profile to share the original job. Polling large archives took seconds. | Confirmed the job and final success. Use a single Python process for repeated calls. |
| 29 Dec, timing worker | Wanted two small archives while leaving large fields on the cluster. Log paths were relative. | Exported just those files and resolved logs inside their own batch directories. |
| 29 Dec, timing worker | Added a CPU replay to an existing export and saw a count of one. | Kept separate reports because counts cover the latest save. |
| 29 Dec, timing worker | A status call took about three seconds on shared storage. | It correctly separated a running measurement and queued profile. Used accounting for resources. |
| 29 Dec, timing worker | Wanted independent submissions in the same second. | Received distinct pool identifiers. The earlier warning identified all three shared inputs. |
| 29 Dec, timing worker | Wanted one finished audit while two others waited or ran. | Partial collection imported it, distinguished both states and returned 1. |
| 29 Dec, timing worker | Expected a later poll to avoid repeating the imported audit. | All three finished exactly once and collection returned 0. |
| 29 Dec, timing worker | A three-minute job was accepted despite a 250-second command limit. | Checked that the plan contained only the CPU audit. A limit is a ceiling. |
| 29 Dec, timing worker | Wanted to know whether that smaller allocation would start. | The next poll showed the audit running with exit 1. |
| 29 Dec, timing worker | Expected the audit to finish in time. | It finished in 54 seconds. Verified 29 copies and 53 current names. |
| 29 Dec, timing worker | Moved the closed study to another host. | The same 29 copies and 53 names checked without path edits. |
| 29 Dec, timing worker | Wanted original job records and a fixed helper name after transfer. | Retrieved both and confirmed only three local reductions in the plan. |
| 29 Dec, timing worker | Expected staged helpers and profile databases to work locally. | The chart ran immediately and checks found 45 copies and 69 current names. |
| 29 Dec, timing worker | Checked ten renamed archives and traced numerical gates. | All ten matched. Successful execution stayed distinct from failed scientific checks. |
| 29 Dec, timing worker | Edited only chart formatting and wanted to verify the export safely. | The plan selected just the chart and help explained read-only checking. |
| 29 Dec, timing worker | Regenerated the chart and retained the earlier version. | Export verification, 45 copies and 69 current names all checked. |
| 29 Dec, timing worker | Expected the recorded device to distinguish a GPU slice from its parent. | Identified the same slice across all five jobs despite the program reporting the parent. |
| 29 Dec, timing worker | Wanted to isolate the repeat input and verify the source behind a chart. | Comparison, trace and result details identified the changed input, 41 assumptions and chart digest. |
| 29 Dec, timing worker | Wanted a streaming check without exporting another gigabyte. | Found the one-result `path` method. |
| 29 Dec, timing worker | Streamed five result triples directly from a copy. | All 32 distinct hashes agreed with both sets of records and grid lengths matched. |
| 30 Dec, replay researcher | Needed independent repeats with a tracked build. | Used the guide's hidden inputs, toolchain and environment advice in a new graph. |

### Independent checks

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, speed code judge | Needed full input hashes. Short prefixes required a separate audit of five archives and 32 files. | `show` now exposes saved input digests by port in JSON and Python. |
| 30 Dec, speed design judge | Comparison isolated the repeat but job and device required additional lookups. | Use `show` and the archived pool report to distinguish processes from jobs. Deferred combined comparisons. |
| 30 Dec, refinement code judge | Needed a portable audit with executable assumptions and the full mesh dependency. | Verified 334 current names and 195 copies. Used the trace and checked files for a separate count. |

### Evidence that a pool ended, 30 December 2026

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, workflow judge | A delayed empty job list let collection archive a live mixed pool and exit successfully. | Count every planned slot. The original probe now keeps the pool and reports both missing IDs. |
| 30 Dec, workflow judge | Two equal jobs had the same bug. The hidden local launcher was already protected. | Tested equal jobs, partial registration and the local probe. A live job found by name also blocks forced collection. |
| 30 Dec, workflow judge | A CPU and GPU chain completed on a cluster. A failure in an addition blocked its child despite scheduler success. | Confirmed exit 1 and preserved logs. Separate cancellation retained completed results. |
| 30 Dec, workflow judge | An old live pool elicited advice to retry. Old failures were absent from the current failure index. | Status directs collection with the submitting version. Save pool IDs and read old reports by name. |
| 30 Dec, workflow judge | A finished retry still showed “last attempt failed”. Neither list view showed the earlier failure. | Label the last collected attempt. Use `check` alongside `list`. |
| 30 Dec, workflow judge | A tied child followed a ready peer. Seven smaller additions kept a wide command waiting. | Clarified readiness and GPU priority. Tried reserving cores, then removed the rule after it lost short work at walltime. |
| 30 Dec, workflow judge | The guide example worked but gave little help during an upgrade. | Added checks for draining, backup and comparison on a copy. |
| 29 Dec, refinement researcher | Remote status on the installed version suggested collecting a live local run. | Current status identifies the host. The delayed listing test protects the same case. |
| 30 Dec, refinement worker | Finished operations looked unrun until the launcher collected them. | Use pending activity alongside collected state. |
| 29 Dec, refinement researcher | A definite memory refusal required manual confirmation. | Recognize the controller's reason. Keep ambiguous replies reserved. |
| 30 Dec, workflow maintainer | The archived rejection lacked the original explanation. | Preserve the diagnostic in `submission_error`. Tested recorded memory, partition and time refusals. |
| 29 Dec, refinement researcher | A worker interpreter died before registration. The operation failure map was empty. | Check `unfinished`, `stopped` and `job_outcomes`. Tested a failed job with no command attempt and a named archive read. |
| 29 Dec, refinement researcher | The default interpreter used instructions unavailable on a compute node. | The researcher selected a compatible interpreter through `--python`. |
| 29 Dec, landings worker | An operation looked unrun in the installed version while collection reported it running. | Use pending activity in the current `show`. |
| 30 Dec, speed researcher | An earlier Python example missed a failed addition even though collection exited 1. | The guide now checks `succeeded` for the whole pool. Inspect each addition for details. |
| 30 Dec, speed researcher | A timed-out test appeared unrun after a separate successful retry. | Consult collected failures and read the earlier archive by name. |
| 30 Dec, simulation worker | Two failed comparisons looked unrun in status on the installed version. | Current status and check identify collected failures separately from result freshness. |
| 30 Dec, simulation worker | After an independent diagnostic, the failed comparisons still lacked results. | Named checks and failure logs distinguished the expected rejections. |
| 30 Dec, workflow judge | A second worker ran under the same ID. With its registration hidden and only accounting showing RUNNING, collection archived its pool. | A nonterminal accounting state keeps the pool active. Tested both workers through the job script with three views of the second registration and queue. |
| 30 Dec, workflow judge | Silent or unavailable accounting also let the first worker's exit hide a replacement. | New job scripts allow one launch. Earlier format 6 jobs need a current scheduler outcome or independent confirmation. |
| 30 Dec, workflow maintainer | Forced collection ignored a failed queue query or a live candidate among several matching submissions. Conflicting replies could lose a running state. | Require a successful queue check and preserve evidence of activity across rows. |
| 30 Dec, landings worker | Two failed computations and a blocked aggregation counted as unrun after collection. Named checks and traces still identified the usable results. | Count failed and blocked results separately and name the failure that blocked a step. |
| 30 Dec, simulation worker | Two rejected comparisons still counted as unrun after independent diagnostics. | Use the collected outcomes in counts, individual reports and list filters. |
| 30 Dec, workflow judge | A listing of current results hid a failed repeat. | Keep current values and show the last outcome alongside them in listings, tables and CSV. |

## Poisson studies, round 5, 30 December 2026

### Pool discovery and execution

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, workflow judge | Hiding one manifest from a listing let a second run execute an operation already running. | Replayed with a real worker. Register pool IDs before launch and check them directly. The replay now leaves one worker. |
| 30 Dec, workflow maintainer | A pending pool disappeared from a fresh client's view when the listing missed it and a read of the active list was short. | Refuse a hidden, damaged or incomplete list on update. |
| 30 Dec, workflow maintainer | A real cluster command and its addition succeeded. A directory link count briefly suggested more pools after archive. | Dropped the count check. Use registered IDs and named archives. |
| 30 Dec, workflow judge | Three cluster job types honored the single-start request. A conflicting flag failed in dry run. The first two completed jobs collected immediately. | Kept the scheduler request, repeated a CPU run with an addition and verified its archive. |
| 30 Dec, workflow judge | The third job passed too, but a shell directory guard reported several winners on one Linux installation. A direct call elected one every time. | Claim the slot in Python. Repeated the race locally and across a login and compute node. |
| 30 Dec, workflow judge | Commands overlapped in a one-core slot even without a wrapper. A replay, age checks and format recovery worked. A missing parent lost a first launch. | Retry a missing parent, distinguish other errors from a replay and surface conflicting registrations in status and collection. Replays now leave one worker. |
| 30 Dec, workflow judge | Concurrent starts elected one worker. A brief delay in seeing the manifest, capacity file or worker directory could still consume the only start without running work. | Keep the claim while retrying required startup files. Replayed all six delays with one start and one successful collection each. |
| 30 Dec, workflow maintainer | A pool with two registrations for one single-use slot still took an addition. | Refuse additions to that pool. Keep close and collection available. |
| 30 Dec, workflow judge | Twelve copies retained all 1,342 operations and both older failure reports. A live format 5 pool required its original client. | Kept batch format 6. Replayed in-place recovery of older format 6 jobs and refusal of format 5. |
| 30 Dec, workflow judge | Nineteen small GPU steps passed two wide CPU steps. A reservation left three cores idle and three short additions unfinished. Random graphs respected resource limits. | Removed the reservation. Three additions now finish before walltime. Replayed 480 commands with simulated GPUs and checked per-worker peaks. Start wide work first or separately. |
| 30 Dec, workflow judge | A reservation let two wide CPU steps through a continuous stream. Two earlier versions finished short work in the gap. Requeue flags were refused, but a local program used twice its memory request. | Kept the earlier fit rule and the requeue checks. Documented that local memory is a scheduling estimate and a wide request can wait indefinitely. |
| 30 Dec, workflow judge | Failed repeats preserved stored results and addition logs, but trace omitted the failure. A rewired child stayed blocked while repairing one of two parents cleared another child too early. | Trace now shows the attempt alongside freshness. Follow missing inputs to a surviving cause. Replayed both repairs and archive reads. |
| 30 Dec, workflow judge | An explicitly invalid QoS left a job unconfirmed and suggested changing memory. Manual recovery preserved the diagnostic. | Recognize invalid request fields, archive the refusal immediately and point to `--qos`. Replayed the recorded error alongside timeouts and conflicting replies. |
| 30 Dec, workflow maintainer | A rejection could hide a receipt on an informational line. | A job receipt or worker claim overrides a refusal. A later refusal still leaves earlier jobs live. |
| 30 Dec, ordinary worker | A mix of three kinds of commands appeared to occupy 21 cores on a 16-core worker. | Reproduced the transition with a command and an addition sharing one core. |
| 30 Dec, ordinary worker | Another ten-second scan counted 17 operations. Accounting suggested spare capacity. | Read claims across a pool before results, so later starts cannot join the earlier count during that read. |
| 30 Dec, ordinary worker | An eleven-second scan spanned a shift to short scoring commands and counted 38 running operations. | Label live progress as sampled in text and JSON. |
| 30 Dec, ordinary worker | The 301 recorded intervals showed a peak of 16 and no overlap on any individual core. | Point to start times and durations for concurrency checks on one host. |
| 30 Dec, ordinary validation judge | Four archived scans included counts of 17 and 38. Independent timing confirmed the peak of 16. | The one-core regression now sees one running command, then its successor on the next poll. |
| 30 Dec, workflow judge | A worker-loss test expected to retry after one of two manual workers signed off and the queue fell silent. Idle work, rewiring and failed repeats passed. | Keep the reservation until the scheduler confirms both stopped. The test now checks the unknown interval, terminal recovery and both unfinished additions. |
| 30 Dec, workflow judge | Startup failures recovered on resubmission and 1,361 operations stayed reusable. Visible pools repaired an older list, but a stale list and listing together lost a reservation. Moving a duplicate aside blocked recovery. A second failed retry hid the block. | Named confirmation now releases only a verified missing folder. Documented recovery and the combined visibility limit. A failed retry now keeps both descendants blocked and names both batches. |
| 30 Dec, workflow judge | Two tests running shell commands waited for a real GPU reservation. The maintainer reproduced waits of 306 and 293 seconds. | Give ordinary tests private simulated device IDs. Proposed the same one-line fixture change in the protected test. Leave MPI on the normal network. |
| 30 Dec, sample build worker | An older plan offered to run a build that status showed running. An independent check joined the pool and waited for cores. | Replayed both versions. Plans and dry runs show pending work by name and flag unknown pools in text and JSON, without polling Slurm. |
| 30 Dec, workflow judge | Three real job types accepted additions and collected both values. Lean and five isolated failures passed natively. On an older graph a missed first listing allowed a duplicate. | Replayed the duplicate. Closing and collecting with each old client first left one execution. Documented that handover for every version. |
| 30 Dec, workflow maintainer | A damaged pool list stopped collection. Recovery needed a backup of that list. | Tested a single shell command that preserves the damage and rebuilds from stopped, visible folders. Two pools recovered for each of three damaged files. |
| 30 Dec, study coordinator | Two collectors in terminal sessions ended with their agent. The pool continued, leaving results waiting for two and a half hours. | Tested the guide's one-host user services after both launching shells exited. The collector waited, checked and saved the base and added results. |

### Landing studies and exports

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, reach worker | Wanted to add scores and two reference checks while a calculation continued. | Collected names showed which parents were ready. The addition left 25 operations unchanged. |
| 30 Dec, ordinary worker | A separate screen needed two outputs from the existing graph. | Reused all 1,032 ancestors and verified both saved files. |
| 30 Dec, reach worker | A pool without idle time closed after 58 operations and six additions, before the final CSV work could join. | Released the allocation and ran only the remaining analyses on one core. |
| 30 Dec, gap worker | Saving an extensionless input called origin produced origin.sha256. Opening origin failed. | An explicit mapping kept the desired name. Documented the default and the returned file map. |
| 30 Dec, reach worker | Expected four final analyses after collection. | Ran those four in sequence, left 205 ancestors unchanged and checked 19 saved reports. |
| 30 Dec, gap worker | Expected a collected pilot to be reused in the full submission. | The request queued just 23 remaining solves and five scores. |
| 30 Dec, reach worker | Needed a complete study before transfer to review. | All three decisions and audits were current. Verified 627 files and copied the sources too. |
| 30 Dec, reach worker | Wanted to package a transferred study without executing remote dependencies. | The same checks passed. Saved and verified 570 files and traces. |
| 30 Dec, gap worker | Needed a mid-run intervention check without replacing the pilot export. | Collected ten completed fields. Added two explicitly named files to the existing export. |
| 30 Dec, ordinary worker | Expected a stable development graph to transfer intact. | Seeding with copied blobs reduced transfer to 16 MB. Verified 2,756 files and 3,962 current items. |
| 30 Dec, ordinary worker | Expected 20 new operations with separate GPU targets. | Submission reused the solver and two immutable packs. |
| 30 Dec, ordinary worker | Wanted every unfinished operation accounted for during collection. | Exit 1 accompanied 12 finished, two running and six queued. Kept the intermediate report. |
| 30 Dec, reach worker | A reviewer found 12 absent artifacts despite a successful check of the named set. | Corrected the export selection. Used the returned file map to check names with suffixes. |
| 30 Dec, ordinary worker | All 20 operations finished. One command took 25.5 seconds while the tracer measured 2.4. | Compared recorded duration with the command log to isolate overhead. Saved the assignments and census. |
| 30 Dec, gap worker | Expected shorter cases to score while long solves continued on the same allocation. | All 23 solves and five scores finished after partial collections. Checked 231 current items. |
| 30 Dec, reach worker | Wanted all 28 comparison groups and full hashes. Trace separated constants from files but run inputs were abbreviated. | Used the digest on each result. Current JSON also gives full input digests by port. |
| 30 Dec, gap worker | Expected explicit names for both sources and generated results. | Checked 97 files against independent digests in one Python session and verified 132 stored copies. |
| 30 Dec, gap worker | Expected the graph and relative inputs to move between cluster and laptop. | The copy retained 132 intact files and 231 current items. |
| 30 Dec, reach worker | Expected every review name to resolve before export. | Using exact old and new routes resolved 602 names with no pending work. |
| 30 Dec, ordinary worker | Wanted four GPU projections from completed contact selections. | All four ran. No additional CPU ancestors or blocked steps. |
| 30 Dec, reach worker | Needed full hashes and coverage for the repaired export. | All 602 files checked. Trace covered 306 direct inputs and 539 including audits without new runs. |
| 30 Dec, law worker | Wanted seven current targets in a partial study copy with missing historical results. | All seven passed and all 1,554 files were intact without the surrounding studies. |
| 30 Dec, reach worker | Wanted an independent check of both the original subset and the repaired review. | All 113 originals matched. The review rejected an omission, a changed hash and swapped triples. |
| 30 Dec, ordinary worker | Expected 301 operations covering 50 sites and one final aggregate. | The plan matched. The reuse warning named all four GPU results used in a CPU accuracy study. |
| 30 Dec, ordinary worker | Reversing the export map made Praxic look for a datum called geometry. | Swapped the keys and values. The guide now shows data names as keys. |
| 30 Dec, law worker | Needed identical exports and traceable imported ancestry. | All 45 exports matched. Imported 1,947 declarations and retained the original relative sources. |
| 30 Dec, ordinary worker | Retried a preflight export with the data name first. | All 13 files matched, including imported reference fields. |
| 30 Dec, ordinary worker | After 50 successors finished, shorter traces appeared ahead of a longer estimate on the installed version. | Allowed the run to finish. Priority applies to ready work that fits, without a global start order. |
| 30 Dec, law worker | A join guard caught a legacy case even though the cohort excluded it. | Only the join ran. Two dependents were blocked. Kept the failed source and archived traceback. |
| 30 Dec, law worker | A scoring call used the wrong statistics option. | Kept the failed log, corrected the option and reran only the two affected steps. All eight results checked. |
| 30 Dec, ordinary worker | Needed independent hashes and confirmation of the device used on the cluster. | All ten exports checked. The parent log confirmed the GPU slice and residuals. |
| 30 Dec, law worker | An added section comparison failed a byte equality check across runtimes. | Compared identical inputs and found tiny numerical differences. Kept the archive and changed only the comparison tolerance. |
| 30 Dec, law worker | Wanted to run an imported helper under a chosen filename. | Only the new check ran and all eleven outputs were current. The original study stayed intact. |
| 30 Dec, ordinary worker | Expected the entire validation graph to finish without additions or score repair. | All 301 operations completed. Four exported tables matched with no stale files. |
| 30 Dec, law worker | Needed to add an audit of site counts and missed walls. | Ran one summary, retained 578 prior operations and checked twelve exports. |
| 30 Dec, law worker | Wanted to recount pairs from imported evidence without launching the solver. | Traced both results, verified 1,573 files and saved 58 pairs under explicit CSV names. |
| 30 Dec, law worker | Wanted a smaller portable review with the imported sources but no duplicate graph. | All 1,573 files verified. Twelve review targets were current with an empty plan. |
| 30 Dec, ordinary worker | Expected two laptop audits of transferred CPU and GPU data. | Ran just the two checks and left 329 dependencies unchanged. |
| 30 Dec, ordinary worker | Expected the transferred graph to include all raw artifacts and both local checks. | Preserving relative inputs gave 4,897 current items and 3,606 intact copies. |
| 30 Dec, ordinary worker | Wanted to recover timing, device use and input hashes from the copy. | Exported 36 tables and logs and recovered 325 run records. Four serial GPU projections and the CPU peak agreed with the logs. |
| 30 Dec, ordinary worker | Wanted to verify committed outputs after moving the graph. | All three ledgers, 36 exports and the review table matched independently. |

### Detector audits

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, rule audit worker | Reading a half-copied study initialized a cache file before the copy reached it. | Kept the first copy aside. Waiting for the new copy to finish left all 1,554 files intact. |
| 30 Dec, rule audit worker | A scorer alone reran against 569 unchanged operations and failed a grouping assertion. | The archived traceback identified an overwritten column. Renamed it and kept the failed source. |
| 30 Dec, rule audit worker | Three named traces needed to include flights and the physical audit despite eight other missing results. | All three checked and exported under explicit names. Verified 1,559 copies. |
| 30 Dec, frequency audit worker | Needed the full build and scores in an isolated graph without rerunning the solver. | Imported the private copy with 2,731 intact files and 3,937 current data items. |
| 30 Dec, frequency audit worker | Expected one new operation using imported endpoints and the original helper directory. | Ran just the rescore on one core. No solver launch. |
| 30 Dec, frequency audit worker | A copy with the local graph and sources still lacked 21 imported source paths. Four exports matched in bytes but were stale. | Restored the original relative source layout. Clarified what travels with an import in the guide. |
| 30 Dec, frequency audit worker | After restoring the inputs and compiler file, expected to repeat the offline check. | Verified 2,737 files, 3,943 current items and four exports covering 393,216 launches. |
| 30 Dec, workflow maintainer | Checking a freshly exported claim with a Lean statement reported a different file. The graph digest included the formal statement, while the written file held just the text. | Save now compares the bytes it writes and reports the expected SHA-256 by name. The graph still counts the formal statement. |
| 30 Dec, workflow maintainer | A Python list export gave a file its source suffix. The CLI with the same bare data name expected no suffix. | Documented both conventions. An explicit mapping and the returned filename map work across both interfaces. |

### Independent reviews

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, speed design judge | Transferred receipts and relative paths worked for 80 current items and 26 exports. A timed-out build looked untouched. | Trace and the archive separated the retry. Current checks point to matching collected failures. |
| 30 Dec, speed code judge | Wanted raw data and execution identity on a laptop. | Verified 61 copies and 80 current items. Exported 24 files and recalculated from source and repeat records. |
| 30 Dec, speed code judge | A 180-second timeout appeared unrun next to a separate successful target. | Found the failure in the named report. New attempts retain the batch and log in check. |
| 30 Dec, rule judge | Expected both rollups and their builds to survive transfer. | All 25 targets checked. A 738-step trace and run digests identified 284 logs. |
| 30 Dec, rule judge | Eight absent outputs hid two failed producers and a blocked step in the installed version. | Recovered causes from audit logs. Current checks distinguish these outcomes for additions too. |
| 30 Dec, distance judge | Needed to check a moved graph and nested replay independently. | Both passed with 1,772 and 825 current items. Listings identified the imports. |
| 30 Dec, displacement judge | Expected the moved study to resolve old runs and two new flight callers. | Verified 412 copies and 801 current items. Trace separated the probes from the compiled regression and exposed unsuccessful variants. |
| 30 Dec, workflow judge | Accounting protected three live replacements but a hidden registration and silent scheduler still lost a pool. Delayed accounting kept another open. | Require terminal evidence for older pools and use a single start for new slots. A killed worker kept the finished result and unfinished child. |
| 30 Dec, workflow judge | A CPU job expired before GPU startup. A second request was refused even though the first could finish all work. | Preserved finished outputs and the refusal. Staggered starts worked. A failed addition failed the pool and cancellation retained completed work. |
| 30 Dec, workflow judge | Four closed copies kept identical checks, plans, traces and database hashes. Status returned 0 for an incompatible active pool. | Inspect unreadable pools and the proposed next action. Named reports retained failures after later success. |
| 30 Dec, distance judge | A thousand-line trace needed a depth limit. The current score did not require a separate event audit to pass. | Used shallow trace and show for provenance. Document how to make an audit a required input. |
| 30 Dec, ordinary development judge | Expected ten CSVs to match without the nested study database. | All matched with explicit mappings. Verified 3,962 current items and 2,756 copies. |
| 30 Dec, reach judge | A full check included 32 untouched outputs beside 762 current ones. | All eight frozen targets passed separately. Trace identified inherited CSV assumptions. |
| 30 Dec, reach judge | Sixteen of 570 export names gained suffixes. The bundle omitted twelve fresh point files. | Resolved names, verified both subsets and restored the omissions offline. Keep the export map with the files. |
| 30 Dec, validation judge | Needed portable final files and the number of commands run in each pool. | Verified all 15 exports, 119 current items and 88 copies. Reports recorded five and three commands. |
| 30 Dec, validation judge | Trace gave input names but the substitution and error text depended on exact folder names. | Show identified the bindings. Replaying under the original working name reproduced seven files byte for byte. |
| 30 Dec, simulation reference judge | A closed export had hashes and 68 traces but lacked commands and full port digests for offline review. | Verified 389 files and replayed the calculations. Proposed a portable evidence subset. |
| 30 Dec, reach judge | Wanted the repaired export to identify files, names and hashes explicitly. | The separate map let all 602 data files check against the unchanged graph, including twelve recovered files. |
| 30 Dec, simulation candidate judge | A pilot had 153 intact files. Two failed comparisons looked unrun and the error excerpt missed the beginning. | Matched the complete archived logs to diagnostic inputs. Trace now shows matching collected failures. |
| 30 Dec, ordinary development judge | A read-only audit needed checked paths and evidence that contacts were independent of successors. | Read 693 paths and 19 exports. Following each dependency proved the separation without a rerun. |
| 30 Dec, reach export judge | Matching stems and short hashes made old and new inputs hard to distinguish. A low-level digest lookup required a row. | Used named ports from list and full hashes. Current show returns full input digests directly. |
| 30 Dec, gap judge | Wanted to check seven tables and identify the method and slot without running jobs. | The 231 current items and 132 verified files retained imported inputs and new solver traces. Show and wrapper hashes identified the runs. |
| 30 Dec, reach export judge | Needed to link 1,551 executed input hashes to named ports. Saved traces alone lacked that map. | Joined list with run data. Nine traces and 570 original paths matched and 23 outputs reproduced offline. |
| 30 Dec, speed timing judge | Needed linked builds, predictions and pilot archive provenance offline. | Verified 114 current items and 89 files. Compared the pilot assumptions separately and exported 17 files. |
| 30 Dec, rim width judge | Expected both solver generations to move together. One guessed input name broke a batch export. | Both graphs passed. Trace matched byte for byte and list supplied the correct name for a 63-file export. |
| 30 Dec, gap judge | Wanted hashes for 97 exports and execution counts for 38 operations. | Show and the archives agreed. Save can now return the expected hashes in that same call. |
| 30 Dec, speed timing judge | Different jobs with the same bindings were identifiable. The scientific test failed despite current traces. | Recounted raw records. Clarified that freshness alone says nothing about a scientific threshold. |
| 30 Dec, rule code judge | Needed to trace sealed solves to executables and references to their starts. | Verified 2,753 current items and 1,458 copies, followed eleven traces and exported claims with tables. |
| 30 Dec, rule code judge | An empty top-level failure map hid a development assertion in the third addition. The sixth held its repair. | Read both addition reports. Check pool success and enumerate additions for earlier failures. |
| 30 Dec, speed timing judge | Expected two follow-up operations to remain separate from earlier runs. | Verified 129 current items and 104 files. Restored execute permission on a saved program to compare archives. |
| 30 Dec, rim path judge | Needed portable traces and random access to large results. | Both traces matched exactly. Used checked paths for 82 files and memory-mapped additional steps. |
| 30 Dec, inclination judge | A diagnostic wrapper succeeded despite a failing numerical test. | The saved log carried the diagnostic exit. All 987 items and 519 copies checked after relocation. |
| 30 Dec, speed code judge | Wanted build and device provenance without moving a large study. Run input hashes were short. | Extracted a 13 MB solution by path and followed producer records. Show now includes full hashes by port. |
| 30 Dec, law judge | Expected a child graph and only the imported sources to suffice. | Verified 1,573 files. Eight historical gaps remained distinct from the twelve current review targets. |
| 30 Dec, ordinary validation judge | Expected both the import and three new targets to travel. | Verified 3,606 copies and 4,897 current items. Read both failed rays and four controls directly. |
| 30 Dec, speed contact judge | Wanted traces to separate raw assumptions from imported jobs. | Matched hashes and job IDs across two private copies. Full input digests now accompany the short display. |
| 30 Dec, speed design judge | Needed job identities, builds and hashes for many results without copying 4.6 GB. | Compared receipts and the prior export separately. Use one read-only session for multiple show calls. |
| 30 Dec, speed design judge | A selector failed and blocked a GPU run in an addition despite no top-level failure. | The saved log matched the corrected plan. Review the addition reports and whole-pool outcome. |
| 30 Dec, approach development judge | Expected nested imports and nine tables to remain traceable after relocation. | All checks passed. One aliased export supplied 67 inputs for independent scoring. |
| 30 Dec, rule scope judge | Wanted to distinguish the actual early driver from later source. Plain trace shortened the reasoning. | Checked 21 raw files, followed the build and saved each full reasoning text. |
| 30 Dec, structure judge | A trace failed when the requested name omitted its JSON suffix. | Exact names reproduced four traces and files. Checked 126 current items, 102 copies and 73 exports. |
| 30 Dec, replay judge | A replay ended at file assumptions while the pilot retained four absent strict outputs. | Verified 18 exports and checked successful targets separately. Replay alone cannot attest to the producer. |
| 30 Dec, rim width judge | Needed direct comparison of imported and original inputs. | Save retained the prefix directory. Common files matched and the archive distinguished a failed build from 21 completed steps. |
| 30 Dec, rule code judge | Wanted to separate reused tests from 96 fresh trajectories. | The archived reuse matched identical bytes. Trace identified the threshold through a real dependency. A prose link alone would omit it. |
| 30 Dec, simulation review judge | Nine receipts established a closed result without its live graph. Missing build logs prevented a full independent check. | Rebuilt a launch digest and followed the retry. Proposed a review copy with the selected graph and logs. |
| 30 Dec, simulation reference judge | Needed executed inputs and outputs alongside traces for the pilot. | The supplemental show records matched, three exports checked and the file map explained a CSV suffix. |
| 30 Dec, ordinary validation judge | Wanted decision order and exact identities for 50 sites. | Run intervals and independent hashes separated assignments from draws. Verified 36 exports and 300 solver records. |
| 30 Dec, law judge | Needed complete historical input hashes by port. The installed client required a database query. | Recounted the decision on a private copy. Current JSON show exposes the hashes directly. |
| 30 Dec, inclination judge | Wanted to distinguish fresh starts from renamed tables. | Cached show calls linked 96 tables to 24 starts and logs. Full result digests agreed with the abbreviated inputs. |
| 30 Dec, indicator judge | A large moved study kept two review rounds and the lock. A chronology audit needed SQL for times and input hashes. | Verified 1,495 items and 793 copies. Current show returns times and full hashes. Proposed including them in portable reviews. |
| 30 Dec, approach development judge | Expected manual comparison between an external export and a nested import. | One check with explicit aliases matched all seven files without writing. |
| 30 Dec, rule scope judge | A failed third addition and later repair were missing from the base failure map. | Pool totals now count both attempts. Explicit links to retries remain deferred. |
| 30 Dec, rule detector judge | Eight older gaps remained beside three usable targets. | The three targeted checks, traces and released files agreed. Verified 1,559 copies. |
| 30 Dec, blind approach judge | Expected a nested study to retain forecast and selection revisions. | Checked 5,340 current items and 1,440 copies. Explicit names isolated raw files for a recount. |
| 30 Dec, frequency detector judge | Wanted an independent recount from the copied import. | Verified 3,943 current items and 2,737 files. Read trials and controls directly, avoiding a large export. |
| 30 Dec, blind approach judge | Wanted a read-only comparison across imports and a portable report. | The three shared fields matched by full digest and all 19 saved files checked. |
| 30 Dec, speed score judge | Expected to verify archived pairs without rerunning. | All 14 items checked. Traces named ten assumptions and the interpreter. Earlier provenance required separate receipts. |
| 30 Dec, speed preparation judge | All five exports matched and the copied note was current, but the repository held later edits. | Checked the final prose separately. Freshness covered the declared snapshot. |
| 30 Dec, batch design judge | Two ready files appeared as assumptions, but their names alone did not identify candidate and reference roles. | Verified 189 files and 210 current items. Matched hashes to the role map and kept producer traces. |
| 30 Dec, paired reference judge | Needed a detached CSV check against a moved graph. | All 17 exports matched. Trace retained both binaries and frozen expectations. |
| 30 Dec, paired code judge | Expected to hash exported vectors separately. | The 17 files checked locally without cluster modules. Compared the four external assumptions upstream. |
| 30 Dec, sample joint judge | Wanted to distinguish the test build from the run build without a fresh comparison. | All 28 review and twelve run files matched. Traces separated the builds. Checked the producer source separately. |
| 30 Dec, batch controls judge | An omitted checkpoint seemed to require the original workspace. | The copy retained 436 intact files and nine current targets. Both checkpoint traces reached the original build. |
| 30 Dec, paired growth judge | Needed receipts and device identity off cluster. | All 117 items and 100 stored copies checked. Show supplied job, times, CPU and device details. |
| 30 Dec, paired growth judge | A 33-file export succeeded, but the third operation was absent at the top level and unfinished in an earlier receipt. | The final addition and logs confirmed all three executions. The Python example checks the whole pool. |
| 30 Dec, full speed code judge | Expected to audit a transferred Slurm graph offline. | All 388 items and 195 copies checked. Trace exposed ordering, clipping choices and file assumptions. |
| 30 Dec, sample input judge | Needed evidence that two later checks shared one frozen input. | Ten items and copies checked. Traces included the runtime and all four exports matched without writing. |
| 30 Dec, full speed code judge | An incorrect suffix stopped a save before writing. Five additions accounted for 45 of 73 operations. | List supplied the correct names when fuzzy matching found none. Checked all 68 files and both levels of six reports. |
| 30 Dec, full speed method judge | Needed a large offline binary audit and a way to distinguish local reductions. | Checked 120 exports and 205 outputs through Python. Job metadata identified local work. Verified administration files and upstream archives separately. |
| 30 Dec, sample geometry judge | Wanted to distinguish a declared extra input from a program actually run. | Verified 24 items and eight exports. Traces separated CAD replay from the mesh build. Inspected the actual script and source archive. |
| 30 Dec, metal cause judge | Expected relative sources, profiles and archived flights to remain identifiable. | Verified 507 current items, 358 copies and 17 exports. Traces exposed archived files as external assumptions. |
| 30 Dec, sample geometry judge | A fresh plan without targets failed despite optional names in help. Naming two results refreshed their producers only. | A new private graph reproduced the eight-step plan. Clarified required names and scope in help. |

### Simulation and replay

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, validation worker | Expected invalid inputs to stay readable beside primary data in a CPU-only run. | Five commands finished. The plan separated the ports and an assertion confirmed the deliberate invalid case. |
| 30 Dec, validation worker | Needed independently readable evidence without rerunning. | Verified 86 files, 102 current items and 16 exports. Traces and separate assertions agreed. |
| 30 Dec, reference worker | Adding a port to an unrun review produced the same protection as editing a used template. | Removed only the never-run review before declaring it again. Keep new names if results or dependents matter. |
| 30 Dec, validation worker | Needed tighter checks without losing the first reductions. | Cloned with whole folder substitutions. Three steps ran with all original fixtures still available. |
| 30 Dec, validation worker | Expected the new reductions to trace the revised code and keep the original numbers. | All 15 files matched both versions. Verified 88 copies and 119 current items. |
| 30 Dec, candidate worker | Needed full review ancestry while a parser was still building. | Trace included builds, checkpoints, failed checks imported as text, the contract and predictions. Status separated running and queued work. |
| 30 Dec, comparison worker | Wanted exact producer bytes in an audit without opening a live study. | Combined trace for ancestry with show for output hashes and execution status. |
| 30 Dec, candidate worker | Expected a list of steps and a mapping in the producer field. Steps were keyed by data name and the producer was a string. | Iterated the keys and attached show records to the overnight export. |
| 30 Dec, independent simulation worker | A wrapper assumed a folder had the same prefix as a single input and tried to copy it into itself. | The work file map located the collision. Changed the private destination and requested only the failed build. |
| 30 Dec, candidate worker | Expected a real reader to consume all ten world files on one CPU. | Built from source and read 1,045 rows without allocating a GPU. The isolated build repeated library work. |
| 30 Dec, candidate worker | Wanted 80 operations across eight paths in a detached local run. | A user service started one segment and queued seven successors. An idle copy verified all 153 files. |
| 30 Dec, comparison worker | A postcheck appeared unfinished only under additions. The run announcement shared a log with JSON. | Waited for completion, retained both report levels and used Python for structured collection. |
| 30 Dec, reference worker | Needed a closed set of earlier results while another job continued. | Exported and checked 389 files. Added per-result show records beside the lineage trace without promoting pilot results. |
| 30 Dec, comparison worker | Wanted early scores to survive invalid later controls in a detached pool. | Four additions shared an admission step. Verified 142 files and 161 current items with old reports retained. |
| 30 Dec, comparison worker | A finished addition appeared unrun until collection. Unpaired comparisons stayed blocked. | Collected and saved all ten outputs. Use the pending state while a result awaits import. |
| 30 Dec, candidate replay worker | Needed independent checkpoint reconstruction from sealed inputs alone. | Both maps agreed. Replayed one 128-row export and checked 37 copies and 47 current items. |
| 30 Dec, comparison worker | Expected restarting after pool completion to preserve all 16 reviews. | Only the forced protocol check ran. All other additions were current and the new export path preserved the originals. |
| 30 Dec, reference worker | The live jobs map was empty in the archive. Two last checks missed the closing pool. | Used job IDs and outcomes for accounting. Submitted just the two checks and retained 93 unchanged operations. |
| 30 Dec, independent simulation worker | Needed a closed replay while another study shared the GPU. | Verified six operations from the archive and blobs. Proposed a review copy with the full execution records. |
| 30 Dec, structure worker | A production reader rejected an audited pilot despite passing structural checks. | Kept six successes and the traceback. Repeated only the corrected pilot reader. |
| 30 Dec, candidate replay worker | Wanted additional audits without replacing the earlier source or ports. | Independent targets preserved the earlier checks. Verified 67 files and 97 current items. |
| 30 Dec, candidate replay worker | Expected incremental declarations to preserve existing results. | Only two pilot checks and one later history ran. Eight files matched with 139 current items. |
| 30 Dec, independent simulation worker | Waiting for a shared GPU took over four minutes without consuming a command deadline. | All four GPU histories closed. Replacements triggered targeted work and a separate recount checked 512 launches. Eight CPU comparisons still awaited inputs. |

### Refinement, transfer and resource use

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 29 Dec, distance researcher | Expected 17 operations but saw no pool or archive. A scheduler signal stopped the shell before Praxic started. | Added an early signal handler to a private script. All 123 copies stayed intact. |
| 29 Dec, event worker | Twenty-four traces ran, yet three tally outputs were reused. | The input bytes and recipe matched. Planned an explicit fresh tally for the review. |
| 29 Dec, event worker | Wanted to force only the cheap scorer and audit. | Both ran. Checked 56 exports and 24 distinct operation records against the guarded binary. |
| 29 Dec, distance researcher | Expected the startup handler to allow the remaining sweep to finish. | All 17 flights ran and 342 items checked after transfer. |
| 29 Dec, rule worker | The guide explained relative sources but the installed Python example missed failures in additions. | Started a new graph. The current example checks whole-pool success and walks additions. |
| 29 Dec, distance researcher | A field split should preserve earlier mesh work. | Only new builds, solves and traces ran. Verified 490 current items and 270 files. |
| 29 Dec, indicator worker | A portable plan correctly separated controls. A second host needed completed outputs while the local launcher still ran. | The worker checked immutable bytes separately. Proposed a read-only export of specific publications. |
| 29 Dec, rule worker | The one-operation plan matched after transfer but its first load took over ten seconds. | Grouped setup in transactions to reduce repeated starts. |
| 29 Dec, rule worker | Wanted job details inside an allocation and separate process and job memory peaks. | Show retained the job and partition. The single process used less than three compilers together. |
| 30 Dec, exit repair worker | Wanted an independent copy including source and graph. | All 467 items and 231 files checked. New targets could use the archived inputs. |
| 30 Dec, exit repair worker | Expected two builds and two probes before executing them. | The plan matched. Successful diagnostic logs retained both expected numerical failures. |
| 30 Dec, exit repair worker | Wanted corrected probes without replacing baseline evidence. | Four builds and three tests used one core. The new log showed the restored exit. |
| 29 Dec, distance researcher | Expected a verified private replay to combine with earlier work. | Imported 825 items without missing copies. All 23 pairs were identical without concurrent changes across hosts. |
| 30 Dec, exit repair worker | Expected an amended audit to skip completed traces and solves. | Seven scores, a recount and an audit ran. The report separated execution from reuse. |
| 30 Dec, exit repair worker | Needed two attributed claims supported by old and new results. | Trace reached the original solves. Verified 308 copies and 626 current items before handover. |
| 29 Dec, distance researcher | Wanted a local GPU accuracy check with a separate executable. | The plan matched. The final 17 operations ran one at a time without claiming a speed comparison. |
| 29 Dec, distance researcher | A prefixed import still referenced sources inside the old replay directory. A guessed source listing required an operation. | Used show and listing to find paths. The guide now explains how to preserve imported sources. |
| 29 Dec, distance researcher | Wanted to move a closed sub-study and update its recorded paths. | Re-import changed the locations without running work. Both studies and 487 exports checked. |
| 29 Dec, indicator worker | Expected a finished allocation to transfer before adding local analysis. | All 532 items and 321 copies checked. Local work brought the totals to 539 and 327. |
| 29 Dec, indicator worker | An oversized mesh prompted cancellation after six completions. The worker wanted to stop before the next solve. | Cancelled on the original host and kept completed work. Reserve separate stages when a decision must precede launch. |
| 29 Dec, indicator worker | Expected a resized retry to keep the first solve and both meshes. | The plan kept all three and listed just seven missing steps. |
| 29 Dec, distance researcher | Expected a relocated graph and replay fork to remain current. | Both passed. A fresh request listed only two operations and reproduced all 27 checked files. |
| 29 Dec, rule worker | Two near-simultaneous collections on one host produced a busy error on the second. | Serialized the updates and saw both additions in the report. |
| 30 Dec, displacement worker | Wanted a fresh copy retaining the two earlier claims. | Verified all 626 current items and 308 files after copying. |
| 30 Dec, displacement worker | Expected numerical failures to remain readable independently of process success. | The existing compiler template and three saved diagnostics retained the exceptions and false hit. |
| 30 Dec, displacement worker | Wanted generated source and two compiler and probe pairs in order. | The graph ran all steps and kept generated inputs readable for review. |
| 29 Dec, rim width researcher | Expected a frozen copy to work without path changes. | Checked 608 items and 361 files. Used elapsed time and peak process memory for sizing. |
| 30 Dec, displacement worker | Wanted a synthetic regression and two comparisons sharing the upstream work. | Kept the test current and saw one shared build in the plan. |
| 29 Dec, rule worker | Needed CPU scoring over prior GPU results during later GPU work. | The installed client warned about reuse. The tests and two grades finished and 13 files exported. |
| 30 Dec, displacement worker | Expected no mesh or field solves for the replay. | All 35 operations ran serially. Show distinguished the data behind identical work filenames. |
| 30 Dec, displacement worker | Needed a row-level check and two traceable claims. | Both traces retained the old graph and new regression. Verified 412 copies and 801 current items. |
| 29 Dec, rule worker | Wanted a new executable in the same allocation and a large export. | The addition ran. Waited for save to return before using all 256 files. |
| 30 Dec, rule worker | Tried to add dependents before all parent results were collected. | The error named the dependencies. Collected ready parents and added two independent groups. |
| 30 Dec, rim width researcher | A running trace appeared active while 14 results still lacked collected values. | Used the operation map until the four serial traces finished. Pending state now explains the gap. |
| 30 Dec, indicator worker | Wanted to transfer a closed study without sending earlier immutable files again. | A copy seeded from local bytes verified 469 files and 826 current items. Timing and placement stayed available. |
| 30 Dec, indicator worker | A prediction had to be published before either held-out tracer started. | An input omitted from the command made both flight families depend on the prediction. |
| 30 Dec, rim width researcher | Two local drivers failed to link while independent geometry work remained ready. | Live states and linker logs identified the position-independent executable setting. Changed only the drivers. |
| 30 Dec, approach worker | Expected three nested copies to verify without the original host. | Each graph and its separate replay passed with the original relative paths. |
| 30 Dec, indicator worker | Passing a name to the internal digest lookup produced a type error. | Compared the run digest against the bytes read. The supported lookup is show by name. |
| 30 Dec, rule worker | Needed to transfer a frozen driver and inputs from CPU to GPU work. | Seven CPU additions completed without displacing reference work. Collected parents fed the GPU pool. |
| 30 Dec, inclination worker | Expected a fourth copy to retain supported claims and checksums. | All 801 current items and 412 intact files survived. |
| 30 Dec, approach worker | Needed two predecessor graphs under distinct prefixes. | Imported both without path edits. Verified 2,380 items and 927 stored copies. |
| 30 Dec, approach worker | A dependent addition was refused before its build was collected. The worker left without an idle wait. | Used a new one-core run for the two targets on the same graph. |
| 30 Dec, inclination worker | An output redirection in an argument list failed before editing the graph. | The error explained shell handling. Removed the redirection and kept stdout for debugging. |
| 30 Dec, inclination worker | Wanted both failed flights and repaired results in the local export. | Ten operations ran on one core. Saved the complete diagnostic logs with direct filenames. |
| 30 Dec, inclination worker | A regression, precision check and grid needed to retain an expected diagnostic failure. | The script saved the exit code as text. The next plan contained one build, 24 traces and eleven comparisons. |
| 30 Dec, rim width researcher | Expected a linker correction to preserve independent distances. | Reused all four distances and kept the old logs. The new monitor retained 4,096 records. |
| 30 Dec, rim width researcher | Needed remote solves and separate local analyses in the same graph. | Imported 725 items, ran downstream checks without solves and verified 1,509 current items and 529 copies. |
| 30 Dec, inclination worker | Wanted to check shared dependencies across 96 tables. | All 36 planned operations ran. Show confirmed pins and a separate crosscheck recalculated thresholds. |
| 30 Dec, rule worker | A staging mistake failed an assertion in the third addition. The sixth repaired only the report. | All 2,753 items were current while the older failure remained in the pool. Totals now include both. |
| 30 Dec, rule worker | The protocol was stored under a different declaration revision from the expected one. | Compared the copies, named the actual evidence and recorded three attributed judgments. |
| 30 Dec, rule worker | An incremental transfer omitted five claim blobs. A relative save landed inside the study. | Finished the copy and used an absolute export path. Verified 1,458 files, 2,753 current items and 1,433 exports. |
| 30 Dec, inclination worker | Wanted full and compact exports, an independent numerical check and two judgments. | Reconciled the extrema. Checked 987 current items and 519 intact files with both claims supported. |
| 30 Dec, indicator worker | Two temporary blob files vanished during a live transfer. | Excluded temporary files during staging and copied the authoritative study after closure. Verified 707 files and 1,317 items. |
| 30 Dec, approach worker | Needed to keep one frozen graph before importing a new predecessor. | The closed copy retained 2,478 current items and 980 files. The later import left it unchanged. |
| 30 Dec, indicator worker | Needed to show the prediction was a required input before held-out work. | Checked recorded dependencies, 15 published inputs and times. The closed copy verified 793 files and 1,495 items. All final tables matched. |
| 30 Dec, approach worker | A comparison exhausted a 60-second limit with only one CPU second and 55 seconds waiting on a busy pinned core. | The worker retried with taskset on an idle allowed core. Added the workaround to limitations. |
| 30 Dec, rim width researcher | Wanted a sibling recount without changing the original graph. | Recounted twelve pinned files, exported two tables and verified 19 items and their assumptions. |
| 30 Dec, approach worker | Expected the unchanged retry to finish on another allowed core. | It succeeded. Verified 5,340 current items, 1,440 files and all 19 reports. |
| 30 Dec, distance researcher | Needed a separate one-core supplemental recount. | Used 37 frozen exports without changing the closed graph. Checked 43 items and two CSVs. |
| 30 Dec, metal distance worker | Needed guidance on portable inputs and host ownership. | Retained relative source paths and recorded the one writer host. |
| 30 Dec, metal reference worker | Wanted a new graph separate from historical work. | Initialized a fresh study and used the guide to interpret nested additions. |
| 30 Dec, metal diagnosis worker | The installed guide explained traceable builds but its Python example missed failures in additions. | Checked the exit code and both report levels. The current guide uses whole-pool success. |
| 30 Dec, metal diagnosis worker | A copied build plan matched. Remote status labeled an active command unfinished. | Checked accounting before editing. Current status names the owner and warns of delayed progress. |
| 30 Dec, metal diagnosis worker | Expected the wrapper's allocation and actual CPU set to appear on the local run. | Show retained both. The 831 MiB process peak differed from the whole allocation as expected. |
| 30 Dec, metal reference worker | Needed mesh size while the final mesh was still being built. | Partial collection exposed the completed path. Final collection succeeded. |
| 30 Dec, metal distance worker | Wanted one older library with full build provenance. The import copied 1.6 GB for 2,753 items. | Trace reached the compiler and archive. Waited for all relative sources. Selective import remains deferred. |
| 30 Dec, metal diagnosis worker | Expected incremental reuse of geometry settings. | Ran just 15 missing settings, reused five and saved 40 files. |
| 30 Dec, metal reference worker | Two new launch inputs should leave the shared build alone. | Used the pilot record for sizing. The plan scheduled only new fields. |
| 30 Dec, metal reference worker | Three independent checks failed despite a completed Slurm job. Six results looked unrun on the installed client. | The archived logs identified the numerical defects. Current checks report the failed attempts. |
| 30 Dec, metal reference worker | Needed a parameter correction without losing setup history. | Retained failures and added the tracer build and both dependent runs together. |
| 30 Dec, metal distance worker | A later addition started within an earlier one. Status initially took 20 seconds for 2,825 data items. | Named collection took seconds. The portable interpreter worked. Use separate stages when order matters. |
| 30 Dec, metal reference worker | Wanted two completed additions while a six-core solve continued. | Collected both, then added nine targets with ready parents. Only immutable files were staged for transfer. |
| 30 Dec, metal diagnosis worker | A ten-target allocation included an existing pilot. | Ran the nine missing operations and verified 40 files with provenance retained. |
| 30 Dec, metal reference worker | A completed boundary table could not be read before collection. | It was available immediately after collection. Use pending activity to distinguish a publication awaiting import. |
| 30 Dec, metal reference worker | Two comparison additions failed against Python 3.9 while Praxic used 3.11. The base and six additions succeeded. | Exit 1 led to the nested exception. Kept field and flight data and corrected the scorer for its interpreter. |
| 30 Dec, metal distance worker | The initial unfinished list omitted added work. Eleven operations spanned four batches. | Checked every list and exit code. Pool totals now cover all four. The copy passed and 35 exports matched. |
| 30 Dec, metal reference worker | Wanted a cheap repair with a live pool for follow-up. | Just four reports ran. A further 33 operations joined the pool and two sets of 32 files verified during execution. |
| 30 Dec, metal diagnosis worker | An archive showed 7,079 active core-seconds of 11,040 allocated. The largest tasks started late. | Used a smaller homogeneous request. Compare per-command cores and durations with allocation accounting. |
| 30 Dec, metal distance worker | Needed new external inputs without changing existing controls. | Four scores reused all fields. Several operations shared one declared input within a transaction. |
| 30 Dec, metal distance worker | An additional audit script should preserve trajectories and grades. | Four reports reused 24 trajectories and earlier details. All eight exports matched. |
| 30 Dec, metal reference worker | Three diagnostic failures blocked only their descendants. Adding a template port failed without changing the graph. | Reused the controls port, collected and added replacement solves and a rebuild. Weak fields and original failures survived. |
| 30 Dec, metal distance worker | Wanted an independent recount with a targeted fresh report. | All 67,584 trials agreed. A fresh plan isolated one report. Exports matched with 2,984 current items. |
| 30 Dec, metal diagnosis worker | A smaller allocation should avoid a long idle tail while building two versions. | Ran 26 operations across three revisions, reported 70.7 percent utilization and verified 96 files. |
| 30 Dec, metal reference worker | A scanner confused an output with plan metadata. Two grades still needed six queued dependencies. | The declaration error led to a scanner fix. Ran independent work and waited to collect before adding grades. |
| 30 Dec, metal diagnosis worker | Expected a relocated graph to support a separate recount without builds. | Seven analyses ran. A second copy had 507 current items, 358 intact files and an empty plan. All 15 exports matched. |
| 30 Dec, metal distance worker | Wanted versioned analyses to keep earlier and replacement results current together. | Ran six steps per release and reused the signed and zero tests in distinct namespaces. |
| 30 Dec, metal diagnosis worker | A second versioned exchange needed only a new comparison. | One operation ran. All four tables matched without edits to earlier sources or reports. |
| 30 Dec, metal distance worker | Needed a new input for a reviewed control series without replacing earlier results. | Used distinct template and report names. Verified 71 compact tables in four directories. |

### Speed studies and repeated measurements

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, kernel researcher | Wanted portable builds and distinct repetitions. | Used the guide to start separate local and remote graphs with the required inputs. |
| 30 Dec, joint build researcher | Expected intermediate collections to leave a build running. | Saw exit 1 during work, then 0 with the correct job and a complete build log. |
| 30 Dec, joint build researcher | A fixture found an older Python without strict zip support. | The recorded interpreter explained the failure. Kept the archive and declared the environment's executable. |
| 30 Dec, kernel researcher | Wanted a new build from the archived source and exact toolchain. | Declared both in one edit. The plan and receipt identified one fresh compilation. |
| 30 Dec, kernel researcher | The old plan included a live build while status showed it running. | Plans now show pending operations. A separate local GPU test checked the executable bytes and kept the full log. |
| 30 Dec, joint build researcher | A cold build timed out and lost the diagnostics redirected to an output. | Verified source files and retried with a warm build. Kept the timeout and successful log. Mirror diagnostics to stderr. |
| 30 Dec, kernel researcher | Wanted to select follow-up measurements without copying a plan by hand. | The plan ordered the compiler, first probe, selector, second probe and audit with the protocol recorded. |
| 30 Dec, kernel researcher | Expected the imported compiler to disappear from the plan. Repeated CLI calls took several seconds. | The plan omitted the build. Used one process for declarations and kept the job receipt. |
| 30 Dec, joint build researcher | Needed candidate headers under their original relative names. | Nested folder inputs worked. Saved the exact raw result, log and status. |
| 30 Dec, kernel researcher | Wanted an idle pool for a new pilot with its compiler already built. | Recorded one fresh operation, one dependency and the pool and job IDs. |
| 30 Dec, kernel researcher | Collection still exited 1 with all 24 rows available in an idle pool. | Inspected them by path. Added the selector and next GPU probe together before closing. |
| 30 Dec, kernel researcher | An audit on a CPU worker warned about GPU reuse. | The original GPU coefficients were required. Only the CPU operation ran. |
| 30 Dec, kernel researcher | Wanted to check a selector fix against its failed output. | Reused two dependencies and recovered the same three rows from the corrected file. |
| 30 Dec, kernel researcher | Needed immediate scoring without copying the large fields. | Saved two small logs with matching manifests and kept the full inputs in the study. |
| 30 Dec, kernel researcher | Expected only the previously blocked GPU step after repairing its selector. | The plan kept all three completed dependencies and submitted that step. |
| 30 Dec, kernel researcher | Wanted a completed wider measurement and the original failure together. | The GPU run succeeded. The failed addition remained visible by pool ID. |
| 30 Dec, kernel researcher | The CPU replay warned about both GPU dependencies. | Both supplied the wider plan. Confirmed 20 intact copies and 29 current items with the old failure retained. |
| 30 Dec, joint build researcher | A six-minute job accepted a longer command timeout. Uncollected outputs looked unrun. | Recorded the running state and exact device identity. A timeout does not reserve job time. Use pending activity before collection. |
| 30 Dec, kernel researcher | Wanted a lower-core build, one slice and a replay for new source. | Distinct templates planned those steps. The local test ran only the new input. |
| 30 Dec, joint build researcher | Wanted to keep the raw held-out set without sending large files twice. | Checked the content path against its hash and used matching files as a transfer source. |
| 30 Dec, kernel researcher | Tried a directory option from Git and saw the documented root option in usage. | The named study worked. Confirmed the rebuild log and joined job, binary and file hashes in one Python pass. |
| 30 Dec, joint build researcher | Wanted proof that a repeat was still underway. | Collection returned 1 with the single unfinished step and no error. Kept the reservation. |
| 30 Dec, joint build researcher | Expected the second repeat to stay distinct from the first and the holdout. | Collection returned 0 with the expected job outcome. Saved all three outputs. |
| 30 Dec, kernel researcher | A smaller job memory request fell below the template reservation. | Submission stopped before the queue. Retried at the template size and reused only the required fields. |
| 30 Dec, joint build researcher | Wanted the last repeat with one large archive copy. | Saved the small files and inspected the raw path. The closed graph had 50 intact copies and 69 current names. |
| 30 Dec, joint build researcher | Expected a closed transfer to require only a single reduction. | All nine upstream operations remained current. Traced the result, checked 80 names and verified all eight exported tables. |
| 30 Dec, kernel researcher | Wanted one GPU for three linked tests and two independent remote pools. Checking a large path took seconds. | Folder bindings preserved the test bytes. Both pools appeared. Used the small timing archive for later inspections. |
| 30 Dec, replay worker | An import brought in 69 current names but still depended on external source folders. | Kept both directories beside the new graph. The guide now explains how those paths move. |
| 30 Dec, kernel researcher | A shortened assertion log hid the exact line. | The archive path led to the full failure. Kept that target and passed the corrected five tests separately. |
| 30 Dec, replay worker | Wanted a local driver linked against imported headers and libraries. | Two steps ran. Partial collection exposed the generated source and the next plan listed only the measurement. |
| 30 Dec, kernel researcher | The older client called an explicit per-CPU memory refusal uncertain. | Checked the queue and accounting before recovery. The current client recognizes the partition's limit diagnostic. |
| 30 Dec, kernel researcher | Expected a confirmed empty submission to archive as unsuccessful. | Collection exited 1. A smaller request kept the existing field and build. |
| 30 Dec, replay worker | Wanted to move the combined graph without duplicating its upstream database. | Reused most files, verified all 87 names and kept failed numerical gates in the final 114 current items. |
| 30 Dec, kernel worker | Needed independent CPU and GPU jobs with the same executable. | One host collected both. Pool names, device IDs and executable hashes distinguished three allocations. |
| 30 Dec, replay worker | A copied diagnostic lacked receipt inputs. Two additions waited for the build to release both cores. | Replaced the missing inputs. Status distinguished queued work and publications until collection. |
| 30 Dec, kernel worker | Wanted to reuse a Python helper unchanged on the cluster. | A named helper input worked. All 15 steps finished and the gates agreed across Python versions. |
| 30 Dec, kernel worker | Expected a closed graph to survive a different host and root. | Verified 115 files, 174 current names and byte matches for the six raw and six reduced exports. |
| 30 Dec, merge worker | Two pinned sibling CPUs spoiled a timing test. A second test required three visible CPUs. | Chose separate cores for the first check and enough visible CPUs for the second. Both passed. |
| 30 Dec, scoring worker | Wanted frozen controls, helper and archives without reopening an earlier graph. | Folder inputs traced ten files. Checked 14 intact and current items. |
| 30 Dec, preparation worker | Needed instructions for staging an export as inputs to a new study. | Used the guide for folder members and export checks. Kept the closed study untouched. |
| 30 Dec, preparation worker | Expected one CPU step and four files. | The run and export check passed with ten current and intact items. |
| 30 Dec, preparation worker | Wanted a decimal check of printed medians. | Ran only the new check. All 13 items passed. |
| 30 Dec, preparation worker | Wanted the counts linked to two archives and four code inputs. | Trace reached the original inputs and the first exports remained intact. |
| 30 Dec, preparation worker | Expected a replay from versioned exports to reproduce the tables. | Two independent steps ran together before the counts. Verified 19 items and five identical files. |
| 30 Dec, accuracy worker | Expected a new graph to start empty. | Confirmed zero data, operations and templates. Kept the guide for its distinction between live and collected states. |
| 30 Dec, growth timing researcher | Needed repeat keys, wrapper details and a single writer. | Started a fresh graph with a guard on the submitting host and kept closed studies separate. |
| 30 Dec, growth timing researcher | Expected only the library build to be submitted. | One job matched the plan with four inputs and two outputs. |
| 30 Dec, accuracy worker | A shell pattern missed four inputs. A finished local recount was unreadable before collection. | The edit rolled back with the missing path. Copied the inputs and collected before reading the recount. |
| 30 Dec, growth timing researcher | Wanted a small extraction during a separate compile. | Both folders preserved their member names. The result hash matched without disturbing the build. |
| 30 Dec, accuracy worker | Expected manual partial collection and later automatic collection to agree. | Both graphs passed check and verify with matching relative sources and distinct toolchains. |
| 30 Dec, growth timing researcher | Needed the library trace after the independent extraction. | Collected both current targets with compiler stages and archive digest intact. |
| 30 Dec, growth timing researcher | Expected a staged driver to reuse the library. | Only the link ran. |
| 30 Dec, growth timing researcher | The link finished before its worker exited. | Collected again after exit, recovered all input hashes and submitted only two trials. |
| 30 Dec, growth timing researcher | Wanted to inspect the first trial and choose another while the second ran. | Partial collection supplied three files. Added one trial to the same job and closed the pool. |
| 30 Dec, accuracy worker | Wanted ten probes after the first result arrived. | Partial collection allowed one addition. The closed copy verified locally with original and added rows intact. |
| 30 Dec, growth timing researcher | Expected all results from the first pair and its addition. | Archived three successful statuses, accounting, logs and outputs. |
| 30 Dec, growth timing researcher | Wanted the next three measurements on a fresh device allocation. | Recorded one new job, three operations and three unchanged dependencies. |
| 30 Dec, growth timing researcher | Expected no extra work for the second pair. | Collected three successful statuses with no additions and saved the logs. |
| 30 Dec, growth timing researcher | Wanted an independent allocation for two middle trials and a control. | Saved the queue and submission showing three new operations and three unchanged dependencies. |
| 30 Dec, growth timing researcher | Needed a CPU reduction during another GPU run. | A single reduction covered the earlier addition. Both exports matched for all 12 names. |
| 30 Dec, growth timing researcher | Expected the first middle trials to close together. | Archived three successful statuses, logs and outputs with no additions. |
| 30 Dec, growth timing researcher | Wanted a fresh allocation for the reversed trial order. | Recorded three operations and three unchanged dependencies on the new job. |
| 30 Dec, growth timing researcher | Expected a portable copy of the paired release including the joint solve. | The quiet copy had 100 intact files, 117 current names and 12 matching exports including the addition. |
| 30 Dec, growth timing researcher | Expected the second middle trials to close together. | Recorded all three successful statuses and the job accounting. |
| 30 Dec, growth timing researcher | Wanted a single older trial in its own allocation. | The submission kept three dependencies and queued one measurement. |
| 30 Dec, growth timing researcher | Needed a second release using the same raw names and four more trials. | One review produced 12 matching files while preserving the paired release. |
| 30 Dec, flight worker | Wanted a portable CPU study with known compiler and site limits. | The installed guide explained grouped declarations, installed libraries and worker sizing. Chose a fresh graph and pinned writer. |
| 30 Dec, accuracy worker | Expected new reference and adjoint runs in an active allocation. | Three partial collections allowed three additions. Another pool accepted two more tables and all reports survived transfer. |
| 30 Dec, growth timing researcher | Wanted the first older trial with its receipt. | Collected one successful operation and archived the job accounting. |
| 30 Dec, growth timing researcher | Wanted a fresh allocation for the wider older trial. | One operation used the same three dependencies on the new worker. |
| 30 Dec, flight worker | A cold local build timed out and a transfer overwrote the remote compiler text. | Kept the timeout and the successful cluster build. Restoring the identical compiler record returned it to current. |
| 30 Dec, growth timing researcher | Needed to test the reducer with changed copies during a GPU run. | A separate step confirmed all 24 controlled outcomes and the exported file without changing the original inputs. |
| 30 Dec, growth timing researcher | Expected one older wide measurement to finish. | Collected its successful status, accounting, logs and outputs. |
| 30 Dec, growth timing researcher | Needed an independent repeat of the older wide measurement. | Submitted one new operation with the same three dependencies. |
| 30 Dec, growth timing researcher | Wanted to use the remaining allocation for two more measurements. | Added both in one request and closed the pool without another job. |
| 30 Dec, flight worker | Status showed a finished link but adding consumers required collection. | Followed the error message, collected and repeated the request. |
| 30 Dec, large timing worker | Wanted to confirm which installed guide applied to staging. | Checked the selected version and used the instructions on executables, repeats and collection. |
| 30 Dec, accuracy worker | Needed separate reductions on two quiet copies. A first transfer check ran early. | Waited for the copy service. Reused 65 steps in one graph and matched 68 and 52 exports respectively. |
| 30 Dec, growth timing researcher | Expected the repeat and its two extra measurements in the archive. | Three successful results included the one addition. Preserved logs and accounting. |
| 30 Dec, growth timing researcher | A separate queue guard held three declarations before submission. | Saved the plan and queue. No Praxic call or new job occurred. |
| 30 Dec, growth timing researcher | Wanted a fresh worker after the guard cleared. | Saved the new allocation and its three operations with unchanged dependencies. |
| 30 Dec, flight worker | Two additions and 23 field operations survived, but 150 intact and 244 current counted different units. | Verify counts stored copies. Check covers named data. Clarified the distinction. |
| 30 Dec, large timing worker | An unused input given as a list caused an attribute error on the older client. | The edit rolled back and a mapping worked. The current client gives a named mapping example. |
| 30 Dec, flight worker | Wanted to resize time and memory without repeating a pilot. | Show gave CPU placement, time and memory. Only the new case was planned. Collected the finished pilot. |
| 30 Dec, accuracy worker | A diagnostic failed with an empty archive log. Its shell trap wrote to a discarded output. | Saved the original descriptor. The plan kept seven successful steps and listed the build and three blocked descendants. |
| 30 Dec, accuracy worker | The next failure exposed a local linker default incompatible with the archived objects. | An explicit option for those objects left only the same four operations to redo. |
| 30 Dec, large timing worker | Wanted an independent fixture while a worker compiled the library. | The fixture ran and checked. Plan filenames confirmed the hidden protocol inputs. |
| 30 Dec, growth timing researcher | Expected the final three older measurements without additions. | All three statuses were successful. Saved the accounting and outputs. |
| 30 Dec, growth timing researcher | Preparing 62 receipts took longer than reducing eight pools with two additions. Python versions differed. | Checked 12 exports and kept the summarizer separate until its rank calculation was portable. |
| 30 Dec, growth timing researcher | Wanted diagnostics traced to 20 raw sets, logs and a ledger. | All four outputs matched and the trace reached their inputs. |
| 30 Dec, growth timing researcher | Expected both Python versions to agree on the summary. | Checked 14 exports and independently confirmed the rankings for all 24 series. |
| 30 Dec, flight worker | Wanted local reductions using a closed remote study and folder scripts. | Checked 361 current items and 174 copies. Retained the original interpreter record and reused the completed jobs. |
| 30 Dec, accuracy timing worker | Wanted three independent review copies with their sources. | Each copy passed both checks. Kept them as read-only inputs without changing the parent. |
| 30 Dec, growth timing researcher | Expected a portable final release across two Python versions. | Verified 293 stored copies, 358 current names and 31 byte-identical reconstructed files with no open pools. |
| 30 Dec, accuracy worker | Wanted a local extension after correcting the link and a separate cluster control. | The idle pool took one addition. All 27 new steps succeeded and the two exports matched 35 and seven files. |
| 30 Dec, large timing worker | Partial collection reported one finished extraction and two unfinished steps. | Status distinguished publications awaiting import. Collection after job exit left 29 intact and current items. |
| 30 Dec, accuracy worker | Wanted a cross-study analysis on a private copy without opening the other graph. | Ten supplied exports and 20 unchanged operations supported four new steps. Traced and checked all seven outputs. |
| 30 Dec, flight worker | Wanted small controls linked to the remote library and a separate predictions view. | The local driver and nine controls worked. Existing large analyses remained unchanged. |
| 30 Dec, accuracy timing worker | Wanted sample exports on three copies and a record of a live build. | Matched 88 files and both samples. Collected the running and final job reports separately. |
| 30 Dec, large timing worker | Needed distinct allocations and independent device identification for three rotations. | Each pool finished and saved three outputs. The recorded slice ID matched the environment and remained distinct from the physical device. |
| 30 Dec, accuracy timing worker | Collection caught a failed link despite scheduler completion. The shell trap redirected its own diagnostics. | Kept the original descriptor for errors. Requested recovery of partial outputs, covered by the proposal on failed files. |

### Follow-up timing and refinement checks

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, accuracy timing worker | A failed build again had a completed scheduler state. | Routing diagnostics back to stderr exposed the build error directly in the structured failure. |
| 30 Dec, accuracy timing worker | Wanted to check only repaired build outputs while keeping failures and future targets. | The named check confirmed three current targets and 32 stored copies. Stopped before measuring. |
| 30 Dec, large timing worker | A reduction failed after assuming constant capacities. | Kept the report and earlier source. Changing the source under the same name ran only the review. The copy verified 90 stored files, eleven tables and the trace. |
| 30 Dec, large timing worker | Wanted a portable replay without a compiler or GPU. | Used the local interpreter and reconstructed the folder from individual input keys. All 13 hashes matched across Python versions, including eleven tables. |
| 30 Dec, metal diagnosis worker | Expected a portable dry declaration with a library, driver and eight CPU trials. | Verified five starting items and the exact planned dependencies without another allocation. A separate review confirmed source identity. |
| 30 Dec, metal reference worker | Wanted to reconstruct the graph using only the source and input directories. | All 207 operations resolved in a new graph. Kept the local interpreter and mesh generator distinct from those of the measured runs. |

### Portable sample builds and comparisons

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, sample build worker | Wanted the exact installed revision. The version command identified the release. | Checked the pinned executable path and used the guide for reserved devices, builds and wrapped binaries. |
| 30 Dec, sample build worker | Wanted to distinguish a fresh graph from a completed one. | Status explicitly reported an empty study with zero names and operations. |
| 30 Dec, sample build worker | Expected separate reports for the build and its independent check. | Both outputs became current. In a second pool three operations waited behind one GPU trial and a test joined. |
| 30 Dec, sample build worker | A long test addition passed the last waiting trial and held the GPU during compilation. | Collected and saved 12 files early. Split CPU builds from GPU tests to reduce contention. Ready work follows resources and priorities. |
| 30 Dec, sample build worker | Wanted to add two independent CPU builds while all four cores were reserved. | Both entered the same addition. Its report identified exactly what remained queued. |
| 30 Dec, sample build worker | Wanted a guard on a collected output during tests. | All eight steps across the pool and three additions succeeded. Checked intentional rejections and 93 tests before one new reduction. |
| 30 Dec, sample build worker | Needed independently reviewable checkpoints and test branches. | All 28 files matched with 62 intact copies, 78 current names, no planned work and separate traces. |
| 30 Dec, sample build worker | Wanted to restage the graph in a nonempty directory without executing it. | All 32 files and eleven operations matched. Trace distinguished interpreter assumptions from the tracked toolchain and source. |
| 30 Dec, geometry worker | Needed the installed version and an isolated study for the geometry work. | Confirmed the executable directly and used the build and dependency instructions. Status showed the new graph was empty. |
| 30 Dec, input worker | Wanted to trace the generator, tests and interpreter in a separate study. | Checked the pinned environment and initialized the intended graph with no other work. |
| 30 Dec, input worker | Needed to share an ordered input contract before its independent checks. | The plan showed the working filenames. Only generation ran and the exported archive matched. |
| 30 Dec, reference worker | Wanted the installed build and collection instructions before starting. | Confirmed the environment and planned to check both the base and each added batch. |
| 30 Dec, input worker | Wanted helper modules under exact filenames with generation still current. | The plan confirmed relative imports. Two checks passed and the early input exchange stayed separate. |
| 30 Dec, candidate worker | Needed the standalone graph and correct permissions for a wrapped program. | An explicit root selected it from another checkout. The guide confirmed the wrapper requirements. |
| 30 Dec, geometry worker | Expected two planned operations with exact source and compiler records. | The plan confirmed the filenames and a local CPU service started the build. |
| 30 Dec, reference worker | Wanted to build only CPU libraries and inspect progress separately. | Started one named target with a separate build log and used read-only status. |
| 30 Dec, input worker | Expected final verification and an explicit interpreter record. | All ten items passed with no planned work. Trace still distinguished the interpreter itself from its recorded version and hash. |
| 30 Dec, geometry worker | Wanted two additional geometry steps during a four-core build. | Added the independent build and replay without another allocation. The one-core compile waited for capacity. |
| 30 Dec, geometry worker | Wanted the build and replay in the same pool with separate reports. | All four operations ran once. Launched the exporter directly and verified the test record and four saved files. |
| 30 Dec, geometry worker | Expected only an independent audit on the completed exports. | Two dependencies stayed unchanged. Seven intended rejections remained in the data. The separate resolver was built for later use. |
| 30 Dec, candidate worker | Wanted to register the build, archive admission and CPU reader together. | One edit committed all three operations. The plan showed the masked executable and separate files. |
| 30 Dec, comparison worker | Needed to stage a pilot-only tree with the installed client. | Verified the environment and used the folder example. Planned to check additions separately. |
| 30 Dec, geometry worker | Wanted to run a saved resolver and a helper under a fixed filename. | Only three steps ran. All 11,565 requests passed. Checked eight files, 24 items and four independent traces. |
| 30 Dec, reference worker | A new driver used a different tag but byte-identical core libraries. | The plan offered library reuse and one new link after the original five copies checked. |
| 30 Dec, reference worker | Expected only the driver to compile. | The build reused the library. Verified the hash, 14 stored copies and host-only runtime in the log. |
| 30 Dec, reference worker | Reusing one library left its sibling log unrun despite matching bytes. | Requested the log and it became current without a compiler run. Reproduced the case and clarified how to select every output. |
| 30 Dec, comparison worker | Wanted a fresh scoring graph using only the frozen exchange. | Initialized an empty graph and staged 53 non-history inputs with the checksums. |
| 30 Dec, reference worker | Needed to stage 53 verified payloads plus scripts without production rows. | Nested folders worked. One reader ran and all five exported artifacts checked. |
| 30 Dec, geometry worker | Expected one edit and one run to reproduce an incremental graph. | A disposable plan matched all eight steps and the fixed helper name without executing commands. |
| 30 Dec, candidate worker | A cold build took over six minutes outside the configured compiler cache base. | The CPU reader succeeded with 12 current items and two verified files. Adjusted the cache base for later private builds. |
| 30 Dec, reference worker | Wanted a remote build and reader from the staged source alone. | The plan showed the expected file and folder ports. Submitted all three operations to one worker. |
| 30 Dec, comparison worker | A constructed scoring case failed after two successes. | Both run and collect exited 1. The log identified a missing expected change in the fixture. The reader counted correctly. |
| 30 Dec, reference worker | An older plan included three pending dependencies beside two new steps. | After collection only the new pair remained. Submitted both and traced the compiler through reused outputs. Current plans label pending work. |
| 30 Dec, reference worker | Wanted the next trial to reuse a finished parent. Its output log stayed private until completion. | Collected and saved the parent. Submitted only two steps and chose to mirror progress to stdout. |
| 30 Dec, candidate worker | Wanted faster rebuilds and a portable remote reader. | The adjusted cache base helped and the second pilot reused work. Both outputs matched. A remote plan and submission covered three operations. |
| 30 Dec, comparison worker | Changed shared controls after correcting a failed expectation. | Kept the earlier sources and failure. Three fresh operations ran on one core and all three exported summaries matched. |
| 30 Dec, reference worker | Needed progress before the slow cases published their results. | Declared eight operations on frozen sources. After collecting the parent, mirrored progress appeared in the live job log. |
| 30 Dec, candidate worker | An earlier client showed eight operations including three live prerequisites. | Verified four exports and traced the reader. Collection left five new operations for the next submission. |
| 30 Dec, comparison worker | New controls needed to keep additional retraces in the review. | Kept the earlier source, ran all three groups serially and confirmed matching exports with no active or planned work. |

### Batch builds, audits, scoring and costs

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, batch merge worker | Wanted separate build and test steps on the same frozen source. | The plan showed two new steps. Show confirmed four cores, a GPU and both hidden documents for the test. |
| 30 Dec, batch merge worker | Status immediately after asynchronous service launch suggested starting work. | Checked the service and repeated only status. The build appeared with the test queued. No duplicate launch. |
| 30 Dec, batch driver | Wanted a separate graph beside the merge study. | Used the guide for additions, device reservations and failure history before starting work. |
| 30 Dec, batch merge worker | Status showed a finished build but the older check and show still said unrun during tests. | Tracked the live operation until collection. Current show includes pending activity beside the collected state. |
| 30 Dec, batch audit worker | Wanted to design the audit commands without touching another graph. | Initialized a separate study and used the guide's folder and source examples. |
| 30 Dec, batch scoring worker | Needed synthetic tests and archive admission in an isolated graph. | Initialized it and retained the installed guide without opening any other study. |
| 30 Dec, batch driver | Expected a build before the prefix with all seven ports retained. | The saved plan and declaration showed folder inputs, numeric argument order, GPU request and outputs. |
| 30 Dec, batch scoring worker | Wanted source checks before constructed cases. | Both CPU steps ran in order. Traced the test log to the committed archive. |
| 30 Dec, batch cost worker | Wanted to review a closed analysis independently of the original. | Started a CPU graph and copied the release before opening it. Distinguished archive evidence from the current trace. |
| 30 Dec, batch cost worker | Wanted the upstream build trace without another GPU run. | Verified 100 copies, 117 current names and 12 exports. The import retained every name with an empty plan. |
| 30 Dec, batch scoring worker | Needed flat filenames inside three separate folders. | The run preserved the original exports. The trace identified each staged file. |
| 30 Dec, batch cost worker | Expected only one clock calculation and original CSV names. | One CPU operation ran. Outputs omitted from the command kept their declared filenames. |
| 30 Dec, batch driver | Replacing a planned build required explicit removal of its log and program. | Rebound the consumer first. Reviewed the listed unused outputs before cascading removal. Kept the archive. |
| 30 Dec, batch merge worker | Expected one build and one test with the GPU used only during tests. | Both ran once. Verified the test allocation, 13 current items, 13 stored copies, five files and an empty plan. |
| 30 Dec, batch audit worker | Wanted a helper tied to the compiler, source and protocol before capacity opened. | Confirmed one planned step and no active jobs. |
| 30 Dec, batch audit worker | Expected a clean native build without reused binaries. | One operation succeeded and its trace included the build and plan. |
| 30 Dec, batch driver | A smaller CPU allowance required cancelling a build without losing two finished helpers. | Collected after cancellation to preserve the log. The three-core retry kept both helpers and ran only the remaining work. |
| 30 Dec, batch audit worker | Needed eleven modules and three read-only inputs under fixed names. | The CPU check traced every file, the helper build and both checkpoint hashes. |
| 30 Dec, batch scoring worker | Wanted to reuse templates with a new source and test identifier. | Distinct names preserved both the old trace and the new result. |
| 30 Dec, batch cost worker | Wanted to add receipt, timing and membership checks after saving the first tables. | Only the revised calculation ran. The earlier screening result stayed identical. |
| 30 Dec, batch cost worker | Expected a new downstream schedule calculation. | Only that CPU operation ran. All imported GPU work stayed current. |
| 30 Dec, batch driver | The first status after user service launch showed no pool. | Repeated status after startup and saw the pool. Check the service before retrying a launch. |
| 30 Dec, batch audit worker | Expected focused tests on a copy of the archived source. | Saved and traced the test log with its depth limitation. |
| 30 Dec, batch cost worker | Wanted a small dependent calculation with six ordinary CSV names. | One step ran and the named export kept all requested filenames. |
| 30 Dec, batch driver | An earlier client listed active parents alongside three new operations in the plan. | Checked status before collecting. Current plans identify pending names in both text and JSON. |
| 30 Dec, batch audit worker | Wanted independent byte replay tests without replacing the earlier suite. | Only the new operation ran and all 20 controls passed. |
| 30 Dec, batch driver | Tracing one port omitted its siblings. A reduction failed only in an addition. | Saved traces and receipts for each port. Use the operation name to trace all. The whole-pool counts include the failed reduction. |
| 30 Dec, batch cost worker | Wanted a new topology binary from existing source and a replay on an imported fixture. | Recorded the compiler and ran just the build and replay in sequence. |
| 30 Dec, batch scoring worker | Expected multi-stage synthetic tests to fit a single CPU allocation. | Ran and traced them on one core with no GPU inputs. |
| 30 Dec, batch audit worker | A damaged input was rejected earlier than the test expected. | Kept the failed assertion log in the report. Planned a narrower test that preserves the final newline. |
| 30 Dec, batch cost worker | Giving an operation and its only output the same name stopped declaration. | Kept the failed declaration for review and renamed the operation. Clarified the shared namespace. |
| 30 Dec, batch audit worker | Needed to retain a prefix excluded from scoring. | The staged script under its folder path checked all six rows. The export preserved their ineligible state. |
| 30 Dec, batch audit worker | Wanted only the failed hash diagnostic to rerun. | The narrowed case passed with 31 deselected. The old attempt remained archived. |
| 30 Dec, batch cost worker | Expected a corrected operation name to leave the graph clean. | Only the audit ran. Nine intentional rejections remained in the table and the failed edit left no extra operation. |
| 30 Dec, batch scoring worker | Wanted a header check without staging three large files twice. | A separate hashing operation supplied a small summary. The earlier scoring and audit stayed current. |
| 30 Dec, batch audit worker | Wanted two additional checks to use one helper serially. | Both finished one at a time with the earlier outputs intact. |
| 30 Dec, batch cost worker | Adding one scenario should leave topology and raw clocks untouched. | Only scale and audit ran. Kept the smaller grid and original plans. |
| 30 Dec, batch driver | An addition failed and its same-name repair succeeded. The base showed no failure and all requested results were current. | Collection still exited 1. Both attempts remain visible in the new pool counts. Used named targets to exclude cancelled outputs. |
| 30 Dec, batch cost worker | Wanted a closed review with every table traced to its upstream evidence. | All 16 exports matched with 160 current names, 143 copies and an empty plan. The binary trace ended at its build inputs. |
| 30 Dec, batch scoring worker | Needed new tests for withheld diagnostics with earlier attempts preserved. | Ran and traced the new source separately. Prior attempts kept their names. |
| 30 Dec, batch driver | Wanted a negative check on the immutable first prefix after pool closure. | One CPU step ran with 13 unchanged dependencies including the earlier guard. The exported supplement matched. |
| 30 Dec, batch workflow worker | The old guide's collection example skipped additions. | Checked both levels and required every output receipt. The updated example checks pool success and reports failed additions. |
| 30 Dec, batch workflow worker | Wanted distinct execution and dependency records in one Python process. | The hidden repetition key, keyed pool archive, show and trace supplied separate records for the private example. |
| 30 Dec, batch audit worker | Needed an archived prefix and earlier audit as inputs to a new check. | The plan included only the additional fault tests. |
| 30 Dec, batch audit worker | Expected each negative control to keep both expected and observed rejection. | The export retained both with two unchanged operations. |
| 30 Dec, batch scoring worker | Wanted the existing build template with a larger source archive. | It accepted the new archive. A new test template exercised only the changed paths. |
| 30 Dec, batch scoring worker | Wanted an independent comparison without repeating admission and source checks. | Both stayed current. Only the new work comparison ran. |
| 30 Dec, batch cost worker | Expected a portable copy and fresh plan excluding upstream work. | The copy retained 160 names, 143 stored copies and 16 exports. The fresh plan listed six CPU operations. |
| 30 Dec, batch audit worker | A deep-input test failed for a different reason on the installed interpreter. | Collection separated two usable successes from the failure and retained its assertion log. |
| 30 Dec, batch scoring worker | Wanted ten named products and a quiet graph. | The same alias map verified all files. Confirmed 111 current names, 81 copies and no pending work. |
| 30 Dec, batch audit worker | Wanted an isolated repair for the deep-input rejection. | Saved and traced the repaired test separately. The original failure remained. |
| 30 Dec, batch workflow worker | Two CPU targets and the pinned program checked out. Passing Text to value silently stored a one-element array. | Plain strings worked. Reproduced the error in stored values and filters. Text now preserves literal bytes in both. |
| 30 Dec, batch audit worker | Needed a constructed control that used two sibling scripts. | The folder preserved imports. Ran one step with two unchanged dependencies. |
| 30 Dec, batch audit worker | Wanted to verify 13 selected files despite two earlier failed tests. | All exports checked with no planned work for them. The global plan identified just those old attempts. |
| 30 Dec, batch workflow worker | Wanted to record rejected data despite two successful exits. | The audit, hashes and scoring saved the declared filenames. The invalid prefix received no credit. |
| 30 Dec, batch scoring worker | Expected the raw read command to preserve the exported JSON exactly. | A direct byte comparison passed. Retained the checked export and trace. |
| 30 Dec, batch audit worker | Wanted a few additional tests without changing earlier receipts. | Only five new cases and a syntax check ran. Saved all four requested files. |
| 30 Dec, batch audit worker | Expected a closed review with both failed assertions preserved. | Verified 99 copies and 17 current exports. The two old outputs remained missing alongside 177 current items. |
| 30 Dec, batch workflow worker | Wanted a one-core rehearsal with the sealed helper and independently planned devices. | The six-row replay stayed ineligible. Scoring preserved zero credit and 14 missing slots. All 78 copies checked. |

### Later independent reviews

| Date and role | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 30 Dec, growth release judge | Wanted a closed review without access to the scheduler. | Checked 358 names and 293 copies. Four traces distinguished frozen assumptions from the built program and identified the release used by the reader tests. |
| 30 Dec, batch driver judge | Eight requested outputs were current but two cancelled build outputs were incomplete and only an addition showed a repaired failure. | Named checks and the archived traceback distinguished all three cases. The new guide inspects additions. |
| 30 Dec, refinement cause judge | Expected manual comparison between source and diagnostic graphs. | Export checks matched 21 sources and eleven derived files without rerunning the expensive work. The trace identified the earlier driver. |
| 30 Dec, accuracy extension judge | Wanted two independent copies with both old link failures visible. | Verified both sets of exports. The traces distinguished frozen input bytes from built code. Only the second failure retained diagnostics sent to stderr. |
| 30 Dec, growth release judge | An incorrect name stopped an export and base reports alone omitted three good trials. | Recovered 95 files including 31 tables. Checked the program and fixture for 20 runs from both report levels. Current JSON show includes full input digests. |
| 30 Dec, refinement scope judge | Expected separate lookups for crossed runs and physical controls. | Three traces linked both sets of starts to their parameters. Seven files matched and 38 inputs supported an independent recount. |
| 30 Dec, flight methods judge | Wanted to distinguish repeats from reuse. A count of base operations missed 20 of 23 fields. | Repeat inputs and two additions supplied the evidence. Verified 103 files. Pool counts now cover all operations. |
| 30 Dec, batch cost judge | Wanted a declared receipt distinguished from original timing data. | Sixteen traces reached the raw inputs and every table matched. Exported 19 files for a recount without rerunning GPU jobs. |
| 30 Dec, batch scoring judge | An abbreviated filename failed as a trace target. | Used the named export mapping for ten traces. The separate snapshots and limited rerun were clear with 111 current items. |
| 30 Dec, flight code judge | Expected relocation to preserve both additions and a local follow-up. | Verified 103 exports with original host and job records intact. Used one Python session for repeat inputs and receipts. |
| 30 Dec, batch cost judge | A direct lookup failed on a report without additions. | Used `pool.get("additions", {})` to check every batch. The guide now uses the same lookup. |
| 30 Dec, sample scoring judge | Needed to distinguish corrected synthetic tests from the earlier failure. | All 70 items and three exports checked. Separate history reports preserved both source revisions and their outcomes. |
| 30 Dec, batch cost judge | Expected to match repetitions in a second release by job ID alone. | The exported fixture and all four shared trials matched byte for byte. Additional measurements remained distinct. |
| 30 Dec, batch audit judge | Seventeen selected exports matched. An older global check described two failed tests as unrun. | Read the archives to verify both attempts. Current checks report collected failures with batch and log details. |
| 30 Dec, DelftBlue tester, cluster study | Wanted to know if pools kept in the study database hold on real Slurm. | Six parts passed on `43863fb` with CPU, A100 and V100 jobs. Killed the client after Slurm accepted the second job. The next `collect` found its ID, the same work was refused meanwhile and nothing was sent twice. Hid the manifest of an ended pool. Only its own work waited, and its result was imported once the file was back. |
| 31 Dec, unattended workflow reviewer | A shared failure ran again after reuse. Cancellation stopped a different command, an unused template hid a withdrawn claim, and a failed restoration lost its cause. | Recorded limits with the failed command and checked final reports against the work still needed. Added histories for all four cases. |
| 31 Dec, unattended workflow reviewer | Changing or removing one step repeated a shared failure. A pool from main failed collection when a shared step lacked limits. | Each step now remembers its own request. Checked both orders of limits and collected pools from both versions of main with the Slurm stand-ins. |
