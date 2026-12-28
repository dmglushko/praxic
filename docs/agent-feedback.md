# What agents found using Praxic

## GPU solver and electron tracing, 27 and 28 December 2026

**Still open.** A parallel build can use much more memory than the figure in
`show`. Eleven short commands took about 40 seconds on shared storage.
Judges want the exact command and digests in a trace. Agents also want to
carry just one result into a new study with its evidence.

**The most expensive surprises came after waiting for a worker.** Seven
jobs stopped when an input occupied a directory name. Four commands expected
shell syntax. Local GPU availability surprised five roles on six runs.

**What helped most** was being able to check somebody else's numbers without
spending another GPU allocation. Judges traced the inputs, read the exact
bytes, checked what actually ran and caught gaps between a binary and the
source it was said to come from. On a retry, Praxic kept finished work.
The hexahedra study reused one verified executable and saved a 220-second build.

Dates below are local to the study. **Report** means an agent described it in
a message or report. **Log** means we inferred the expectation from a command,
its output and the next attempt. **Probe** means a reviewer or maintainer
deliberately tested a failure on a copy or with a stand-in scheduler. Counts
refer to distinct attempts, excluding repeated polls and forwarded messages.
Fixes name the first relevant commit on the study branch. A failure in a probe alone
does not show that a live study was affected.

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

### Describing a command

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 and 28 Dec, field updates and mesh studies, log and report | Twice a command starting with `cp` expected `&&` to start another program. Instead `cp` received a profiling option or the intended output path. The mesh agent liked the per-target log and archive path and wanted a hint before running. | Fixed in `f65cba6` for command strings. Use a script or `bash -c` with positional arguments. |
| 28 Dec, tracer and integration studies, log | Two commands expected `>` to save stdout. One printed CSV into the log and missed `out`. The other also used `&&` and `>>` and missed `report.txt`. | Fixed in `f65cba6` for command strings. The first program now writes the output itself. The second uses a wrapper. |
| 28 Dec, rollout judge, probe | All 14 listed operators and their literal forms worked as documented, but `1>`, `1>>`, `&>>` and `<<<` still slipped through as arguments. | Fixed in `7c4bc26`. Quote literal redirects or pass an argument list. |
| 27 and 28 Dec, field updates and integration, log | Both wrapper fixes added an input to a template already in use. The old operations lacked that input so redeclaration failed. | Works as intended. One used a new template and result, the other a new study. |
| 27 Dec, tracer and field updates, report and log | Both expected `-i port:=JSON` to accept text, for a device and a refinement level. Both had to declare a separate value first. | Fixed in `5be4c05`. Use `port:="text"` or Python `Text`. |
| 27 Dec, Praxic reviewer, probe | Cloning a named input spelled like an inline value detached it from future edits. A second clone silently replaced an existing file declaration. | Fixed in `11df1df`. Record ownership and refuse name conflicts. |
| 27 Dec, solver and coarse solver, log | Help probes guessed `note` and `op`. Neither is a command in this CLI. | Works as intended. Use `--about` for notes and `template` plus `use` for commands. |
| 27 and 28 Dec, field updates and hexahedra solver, log and report | Two attempts at `inspect.signature(Study.edit)` failed. Both expected to find the method on the class. | Works as intended. Inspect `s.edit` on an open study. |
| 27 Dec, history judge, log | Expected `Study.list` to mirror the CLI and `s.path(name)` to return a Path. Got an attribute error in each case. | Works as intended. Use `s.names()` or `s.listing()`, and `s.read(name)` for bytes. |
| 27 and 28 Dec, tracer, solver, coarse solver, field updates and integration, reports | Five agents considering the field studies skill found it describes Praxic's example suite. They needed to run their own experiments. | Outside Praxic. Used the study environment and CLI directly. |
| 28 Dec, hexahedra solver, report | Eight file declarations, a template, a use and a plan took about 40 seconds on the cluster. Expected a few seconds. The plan was right. | Open. One Python process with `s.edit()` took 1.94 seconds for one file, template, use and plan. Different workload. The cause remains unmeasured. |
| 28 Dec, hexahedra solver, report | One study context and `s.edit()` worked well. Opening, declaring and planning took 0.741 seconds on the cluster with three files. On the laptop a new declaration took 0.077 seconds and a repeat 0.025. | Works as intended. The agent preferred this to one CLI call per change. |

### Resources, scheduling and measurements

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 Dec, cluster scout, report | Default submission omitted the explicit task count and memory per CPU required by the site. Raw flags got the first job through. | Fixed in `d85cd92`. |
| 27 Dec, cluster scout, report | Setting host RAM emitted a disallowed per-node flag. Adding memory per CPU as well gave conflicting flags. Omitting reservations lost local accounting. | Fixed in `d85cd92`. Round the node budget up per CPU. |
| 27 Dec, cluster scout, report | Free slices suggested a second job could start. The partition ran one job at a time even across separate studies. | Outside Praxic. Group commands and plan for a queue. |
| 28 Dec, direct solver judge, log | A request for 8192 MiB per CPU exceeded the site's 8000 limit. Even with a rejection message the batch stayed unconfirmed. | Site limit. Checked queue and accounting, used `collect --confirm-ended` and reduced the request to 6144. |
| 27 Dec, scout, solver and tracer, reports | Wanted CPU work isolated from GPU work, and serial, paired measurements in one allocation. The CPU saw no GPU. The CUDA probe, clean solver build and CUDA test passed on a slice. | Works as intended. Reserve GPUs per command and check the actual slice inside it. |
| 27 Dec, maintainer and reviewer, probe | Several ranks could be charged only one rank's cores. Two ranks of two should need four. Three now fail, four fit, and 101 MiB becomes 26 per CPU. | Fixed in `712ccc1`. Step arguments tested in `217744f`. |
| 28 Dec, solver and tracer, log and report | Two local MPI tests expected separate physical cores. The solver rejected the placement and two tracer ranks shared cores. | Open. Restrict affinity to distinct cores and check the rank bindings. Use the laptop run for correctness only if they overlap. |
| 27 Dec, solver, report | Expected combined peak memory. A four-core build showed 832 MiB while batch accounting showed about 1851 MiB including the worker. | Label fixed in `4be0903`. Total still open. Size from an isolated job with headroom. |
| 27 Dec, cluster scout and coarse solver, reports | Expected loaded module paths and feature switches to reach the command. Library and job variables were absent. Scripts reloaded modules or set flags. | Fixed for selected settings in `442e3d3`. Use `template --env` and declare tool versions. |
| 27 Dec, field update judge, log | Tried to capture BLAS and OpenMP thread counts. Praxic refused the worker-controlled setting. | Works as intended. Removed both captures and used the core reservation. |
| 28 Dec, hexahedra solver judge, report | A wrapper recorded a GPU job as local because it did not see `SLURM_JOB_ID`. Expected the ID or instructions for opting in. | Works as intended. Single-rank commands on one node have no Slurm variables. The guide now points to `run.job_id` in `show`. |
| 27 Dec, cluster scout, report | Expected the full Python test set. The solver's CMake skipped it because the selected interpreter lacked pytest. | Outside Praxic. Choose a solver test environment. |
| 27 and 28 Dec, coarse solver, field updates, integration, field update judge and hexahedra solver, reports and logs | Six local runs saw zero GPUs despite a visible device. Field updates hit this twice. The hexahedra solver found the message actionable and ran with `CUDA_VISIBLE_DEVICES=0`. | Diagnostic fixed in `22b3c04`. Local devices remain opt-in on a shared machine. |
| 28 Dec, solver and field updates, log | Expected the submission GPU option on local runs too. CLI `run --gpus` and Python `run(gpus=...)` both failed. | Works as intended. Offer devices through the environment and reserve them on the template. |
| 27 Dec, cluster scout, report | A different requested GPU partition returned nothing to run and no warning. Expected a new measurement or a warning. | Fixed in `b3892f5`. Warn on reuse with a different or unknown previous partition. |
| 27 Dec, Praxic reviewer, probe | Two ways to miss that warning were automatic collection and a raw partition flag. No explicit destination also means no comparison. | Fixed in `22b3c04` for the two bypasses. Still declare model, slice and repeat as inputs. |
| 27 Dec, scout and tracer, reports | A submitted duplicate looked like another measurement. Collection distinguished six executions from one reuse. Changing the model invalidated all seven targets, restoring it reused them. The tracer confirmed fresh timings the same way. | Works as intended. Count `ran`. Use `compare` for dependencies and read the data for numerical comparisons. |
| 27 Dec, reviewer and rollout judge, probes | A named fresh benchmark merged with an equivalent cached dependency. Even two fresh targets could run once. | Fixed in `66b25ed`. Sixteen variants passed. Check older reports and repeat missing measurements explicitly. |

### Submitting, collecting and recovering

| Date and source | What the agent expected and what happened | Outcome |
| --- | --- | --- |
| 27 Dec, cluster scout, report | Two clients starting 8 ms apart submitted one operation twice. Both ran. Ordering by batch directory selected the older timestamp silently. Two separate studies worked. | Fixed in `755cb27`. Reserve once and refuse conflicting old batches before binding either. |
| 27 Dec, Praxic reviewer and judge, probes | Expected contention to be retryable. Two real CLI clients at a scheduler barrier gave one job, one log and one graph run. Recollection was stable. | Works as intended. Added the requested public regression test in `217744f`. |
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
| 28 Dec, hexahedra solver judge, report | Wanted to separate pending work from results ready for review. Verification found 29 intact copies, `check` singled out the pending archive and three current traces gave useful input chains. | Works as intended. |
| 28 Dec, flight judge, report | The pilot copy had 85 current items and 84 intact stored copies. A score traced to the expected 12 assumptions, including the executable and scripts. All 57 saved files matched. | Useful as expected. The executable was an input, so tying it to a revision still needed a rebuild. |
| 28 Dec, tracer study and rollout judge, reports | The pilot used an absolute path to a predictions file in a Git checkout as an input to every flight. Appending the next study's predictions put 38 GPU results out of date and left 19 scores waiting. A plain run would have repeated the flights. | Praxic correctly noticed the edit. Pointing the input at the original frozen copy restored all 85 current items and 84 intact copies with no reruns. See the [proposal for run notes](decisions.md#deferred). |
| 28 Dec, field updates, report | Wanted to check the stored bytes of one expensive target and its inputs. `verify TARGET` rejected the name. | Open. Whole-study `verify` found 14 intact copies. Use `check TARGET` for freshness and `trace TARGET` to see the inputs. |
| 28 Dec, rollout judge, probe | Checked for unwanted repeats or changes to older commands. All 236 templates in 34 copies retained their specifications and recipes on redeclaration. All 1,793 bindings stayed unchanged. Fresh declarations found no collision in this sample. | Worked as intended on the first candidate. |
| 28 Dec, rollout judge, probe | A two-rank CPU check passed and an older build yielded both outputs on a copy. Collecting another old GPU batch on separate copies gave the same report, trace and digest in both clients. | Worked as intended. Each copy gained one run without duplicates. |
