# What does not work yet

This page lists what Praxic cannot do, so that nobody has to find out the hard
way. When you add something, remove it here. When you hit a new limit, add it.

The old system had several of these. Its code and documents are in the Git
history at `d46973f`, for example `git show d46973f:docs/pools.md`. Use them for
the lessons, and design the feature again for the graph.

## Most wanted

### Operations created during a run

A worker cannot itself look at a result
and decide what to compute next, such as refining a mesh until the error is small
enough or continuing only the best branch of a search.

**For now**, loop in a script: declare, run, read the result, declare the next
step. This works, and the graph stays complete. The cost is that the script must
keep running. It can [add work to an open pool](../praxic/guide.md#give-a-running-pool-more-work)
to avoid a new Slurm submission each round.

**Before**, a task could name a program with `expand(task, outputs)` that returned
more tasks (`praxic_evidence/pool/planning.py` and `runtime.py`).

**To decide first**: the choice depends on a result and on the code that chose,
so new operations rest on both. A trace has to show that. We also need a rule for
operations that a new choice no longer creates, and workers must be able to add
work without opening the database.

### Equivalent versions

You cannot say "the new solver gives the same solution as the old one" for just
those two versions. A claim can only say that an output does not depend on an
input, for every value it may get, or vouch for an input without allowing reuse.

### Slurm on a real cluster

Single-node submission and collection have run on DelftBlue with CPU commands
and a CUDA build and kernel on an A100 slice. Cancellation worked there
and `squeue` answered inside a job in 6 ms. Mixed CPU and GPU jobs passed data
through an A100 slice, took a live addition and recovered after we killed a
GPU job, by resubmitting or with a second V100 job that was still queued.
Work also survived a client killed between the `sbatch` call and its reply, and a
pool whose manifest was missing for a while.
A second GPU job already running at the time, a lost node and several nodes
still need real cluster tests. Try a small study first and check the partition's
limits on CPUs, memory and concurrent jobs per user.

## Describing work

- **Python `inputs`** requires a mapping, including for filters and clones.
  Use `inputs={"repeat": None}` on a template for an input the command
  never sees. Bind its value with `inputs={"repeat": 1}` on the operation.
- **Python strings in `use` and `clone`** name data. Even for a
  `{port:value}` argument, a missing name gives a lookup error. Use
  `praxic.Text(value)` for literal text.
- **Wrong claims** are not detected. If two runs differ only in an ignored input and
  give different results, Praxic does not say so. Compare them yourself with
  `praxic run NAME --fresh` before you rely on such a claim.
- **Forgotten inputs** are not detected if a command reaches them another way:
  through an absolute path, an installed library or the network.
- **Programs that need a file name** are not detected. `{x:path}` hides the source name,
  so a program that looks at the ending, or reads something from the name, may
  fail or take a default. Use `{x:path=x.csv}` or `{x:path:own}`.
- **A script can overwrite work files.** Check `plan` for the names. Extract in a separate directory.
  A script that silently substitutes a default for a missing file can
  still succeed. Use the supplied file arguments and check the inputs.
  A whole path can exceed the filesystem limit even if each part fits.
- **A name that is visible but irrelevant** cannot be claimed separately. With
  `{x:path:own}`, a cover with `--ignore` ignores the contents too, so do not use it
  for this. Use `{x:path=NAME}` if the program can do without the real name.
- **Installed programs and libraries** can change without putting results out
  of date. Capture relevant settings with `template --env NAME` and declare a
  file with versions, such as the output of `pip freeze`, when they matter.
- **Prebuilt executables** declared as files have no recorded build.
  Their digests identify the bytes, but cannot establish which source
  produced them. [Build from source in the study](../praxic/guide.md#build-the-executable-from-source)
  or import the study that built the executable.
- **Hardware-sensitive measurements** need an explicit input for the machine
  or device model and slice. Praxic checks requested GPU results and worker reuse for
  partition changes or unknown origins. Two jobs in one partition
  can still see different hardware. Check the device inside the command.
  `compare` covers inputs. Use `show RESULT` for job and device details.
- **Directories** cannot be outputs, and as inputs only file by file. Use an
  archive.
- **Large inputs** are always copied. There is no way to store only a hash.
- **Randomness** is not detected. Make the seed an input.
- **Imports leave files in place.** Source paths still
  point to the original files, or to those of the part you imported. Keep that
  folder when moving a copy. Import again for graph changes. Names that are gone there
  stay here and are listed.
- **An import cannot merge two changes to one thing.** If an operation or claim changed on
  both sides since the last import, the import is refused and changes nothing, even if you
  changed a rule and they changed an input. Undo or remove yours, or give it a
  name outside the prefix. An import is also refused if operations that it does not
  bring no longer fit a changed template, use a name that is gone there, or rely on a claim that says something
  else now. Import a part that has them too, or remove them first.
- **What you remove from an import comes back** with the next one, and the report
  names it. Withdraw it instead.
- **Editing a file of another study in place** is no change here. Imported files stay in the folder they
  came from, so the next part brings its own version of the file.
- **Imports from before format 13** were not recorded, so everything under their prefix counts as yours.
  If anything differs there now, the next import is refused and names it. First import the version you
  have again, which records it. If you no longer have that version, use another prefix, or
  remove the named items. There is no command to adopt them.
- **Two studies under one prefix** are not recognized as such. The names of both end up there
  together, and equal names are treated as new versions. Use a prefix for each study.
- **A kill during an import** can leave copied files without records, also bytes that you had dropped. The
  records are as before. Import again, or use `praxic clean` to delete files that nothing mentions.
- **A note goes with its name** when a result gets another name there. `released` lists the old name.
- **Imported proofs** can only be checked again in their own study. Take a part
  out of that study, not out of the one that imported it, if a reviewer
  should check a proof. `verify` names the proofs this is about.
- **A part leaves some things out.** `verify` names the program that Praxic started for each
  result, and Lean with its packages, if they were installed on the machine. They are
  not copied. What such a program loads or starts itself, such as Python packages or
  the commands in a shell script, is not even named, unless you declared it. Reports of whole batches, retries before the
  present result and claims made *from* the result stay behind. Name such a
  claim as well if it should come along.
- **Logs from older imports** stayed in the other study. Runs imported before
  imports kept logs show up under `missing_logs`. Import the original study again
  under the same prefix to add them.
- **Use one host for all changes.** Shared filesystems can grant the same
  lock independently on two hosts. Concurrent writers can damage the study.
  Praxic refuses edits and batch changes when it sees a local run on another
  host, but two writers can start before either sees the other. This also
  applies to two login nodes. Use `status` or open with `read_only=True`
  elsewhere. Retry after a write if the read fails. Use `open_study` for
  edits during a run. Manage local pools on the original host and in the
  same process namespace. Identical host names with different views of
  running processes can make a live process appear to have exited. If the host is
  gone, verify that its processes have
  stopped before using `collect POOL --confirm-ended`.

## Running work

- **Leaving an agent session** can kill local workers and collectors,
  even in `tmux`. A submitted job may keep running. Use a user service
  on the writer host where available. Check the service log and the
  named pool before restarting. Services can stop at logout or shutdown.
- **Before switching versions**, finish all active batches and collect
  reports with the submitting version. A study from before format 14 with an open
  pool or an unread failure can be read, but refuses every change until then.
  Since format 11 Praxic keeps reservations in the database. Moving files cannot release
  them. Use the submitting checkout to finish recovery. For formats 9 and 10
  only, if that version is gone, verify that the pool has stopped, move its
  folder out of `.praxic/batches` and remove `.praxic/active-pools.json` or
  `.praxic/unreported`.
- **Machine adapters are a prototype.** Workers need Linux, the same paths
  and Praxic installation, and shared storage. Multiple nodes still require
  Slurm steps. Try a [small study](../examples/machines/README.md) first.
  Keep the adapter, its dependencies and the same machine environment while
  jobs are open. Praxic checks the external Python file only. Keep an exact
  copy to restore if it changes. External calls can time out after 1.5 seconds
  (65 for submission). A false end can release a silent remote worker's work
  too early. Check the machine before retrying. A false active report can
  veto confirmation while the adapter still reports it. If the file is
  missing, including after moving it aside, stop jobs directly, verify
  every worker stopped and use `collect POOL --confirm-ended` on the
  submitting host. The worker stop marker alone cannot stop a job waiting
  in the queue.
- **A spare worker may repeat a command** if shared storage temporarily
  hides a finished result. Make commands safe to repeat. Use a single
  worker if a second execution is costly.
- **A pool that Praxic cannot read** can hold up collection of work that used
  its results. Plain `collect` finishes unrelated pools and names the problem.
  Restore the files and retry. If recovery is impossible, verify that all
  workers stopped before using `collect POOL --set-aside`. This keeps the files
  but releases the pool without importing missing results. You may then need
  to compute those inputs again.
- **A local run on another host** stops all changes to the study until it ends.
- **A job stuck in `COMPLETING`** still counts as running, so even
  `--confirm-ended` waits until Slurm clears it.
- **If neither `squeue` nor `sacct` answers**, `cancel` stops the jobs by number
  alone and cannot check their names. Slurm refuses numbers that belong to other
  users, but one of your own jobs could have it after Slurm started counting again.
  Praxic leaves disputed numbers alone until the queue answers successfully
  and Slurm reports only the expected name. Retry after the outage.
- **A job whose name is changed or shortened** is no longer recognised. Praxic keeps its work reserved
  until the worker reports its end, and does not call `scancel` for it. Restore the name with
  `scontrol update JobId=NUMBER JobName=NAME`, which the warning gives.
- **A pool folder that you move back or restore** is unknown to the study until
  you run `collect POOL`. That fails while another pool holds the same work.
  Collect the other one first. If the folder lacks `jobs.json`, verify
  that its jobs stopped and add `--confirm-ended`. A result it had not delivered
  before can replace a newer one that fits equally well. Run that target again
  with `--fresh` if you need a newer measurement.
- **Progress can change during a poll.** A remote claim can look live after a
  worker disappears. Starts and finishes during a scan can make the running
  count exceed the available cores. Use execution logs or scheduler accounting
  for utilization. Poll `collect BATCH` for scheduler state. The final check for
  missing publications has been tested with simulated stale listings only.
  It depends on atomic exclusive creation and a scheduler that reports
  active jobs. Retry if the collector reports a stale listing.
- **A silent worker can still be running.** If a worker on another host has not
  reported for a minute, another one takes over its command. Both can then run at
  once. Only one result counts, but a command that also writes outside its run
  directory may do so twice. Declare those files as outputs instead.
- **Work that waits for another pool** has these limits:
  - An automatic Slurm dependency can hold a job until all jobs supplying inputs on the
    same machine have ended. For a pool open to additions with idle time, it waits
    only for them to start. If other work there takes long, use `add` on that pool
    instead, or pass your own `--extra=--dependency=...`.
  - A job that has started waits inside its walltime. If that runs out, collect
    and submit again. Waiting uses walltime across machines, on adapters without queue
    dependencies, for local inputs and after a correction. A job in the
    queue was only held back until the failed attempt ended, and Praxic does not change the conditions of
    submitted jobs. A warning names these pools.
  - If you change an operation while an earlier version of it runs, you cannot start
    work on the new version. Cancel the old one or wait for it.
  - Work that would keep jobs waiting for each other is refused, because the jobs of
    another pool start only after this work or its pool. For `add`, a new pool often helps.
  - If a scheduler or host cannot say whether the other pool ended, the wait goes on,
    and `status` shows for what. Collect that pool to resolve it. Compute nodes without `squeue`
    and `sacct` only notice workers that signed off and jobs whose end a client has already seen.
  - If a worker vanishes on another node, its last heartbeat can delay a check of the
    machine by about a minute. Keep the supplier's adapter available to waiting workers.
  - Work can only wait for an operation that is declared and already in a pool, not
    for one that depends on a later choice.
  - The Slurm conditions were only tested with stand-ins for its commands.
- **Damaged results** can still be repaired while workers are live.
  Close the pool and collect after the workers leave to release the affected
  names. A damaged admission record needs inspection. Keep a copy and
  check both the numbered entry and its addition manifest. Work on
  unrelated named targets while resolving the affected pool.
- **Open pools can lose their workers.** Jobs cannot restart. After a
  crash, preemption or walltime expiry,
  collect the pool and submit the unfinished targets again. Waiting costs
  allocation. NFS can cache a missing file for 30 to 60 seconds. Allow
  time for pickup. Additions have worked on a real Slurm cluster. Try
  a small pool on your site before relying on its filesystem.
- **Slow scheduler polls** can hold the study lock for more than two
  seconds. Another caller can then get `Busy` even for independent work.
  Retry after the poll finishes. Queue inspection and job ID recovery
  share the lock so nobody can archive or replace a batch while the
  collector is deciding whether it has ended.
- **Repeated CLI startup** can be slow on shared storage. Open a study
  once in Python to [collect, check and save](../praxic/guide.md#keep-a-pool-or-collector-running-after-an-agent-exits).
- **Empty failure logs** can result from a script redirecting its own
  diagnostics. Look under `logs/` in the reported batch archive. Failed
  commands lose their output files, including partial traces. Mirror
  diagnostics to stderr or capture a raw recording and check its status
  in a separate operation.
- **Physical cores** can be shared by logical CPUs. For timing, restrict
  affinity to distinct cores and check each rank's actual placement.
- **Local CPU contention** counts against the wall clock limit. A pinned
  command can time out while other cores sit idle. Check `run.cpus` and
  restrict the launcher to idle CPUs in your allowed set, for example
  `taskset -c 3 praxic run --cores 1 score` if CPU 3 is available.
- **NUMA placement**: workers pin commands to cores, but do not look at which
  cores share memory. Measurements that depend on it need `numactl` in the
  command. Before: `praxic_evidence/pool/locality.py`.
- **Local memory reservations** guide scheduling only. A command can exceed
  its share and take down others. Measure peak usage and leave headroom. Before:
  `praxic_evidence/pool/retry.py`.
- **Several local runs at once** share CPU and memory without coordination.
  Only matching GPU identifiers for the same local user are reserved.
  A busy GPU leaves the operation queued. Another study can repeatedly
  take the device before the next poll. Give each study a share with
  `--cores`, `--memory` and `CUDA_VISIBLE_DEVICES`, or use one run.
- **Signals can arrive in different orders.** After a command fails, the
  worker waits 100 ms for a job stop before publishing the failure. Status
  can still show the command running during that time. A stop in that window
  leaves even a genuine failure unfinished. A later stop can miss an
  interruption. Compare the log with scheduler accounting before retrying.
- **Local worker cleanup** covers commands in their process group. If the
  worker and runner both die or a program detaches, check for leftover
  processes before retrying. MPI cleanup relies on the launcher forwarding termination.
  If the command invokes `mpiexec` itself, ranks can survive its time limit.
  Use template `ranks` so Praxic can signal the launcher.
  A lost worker may leave a partial log without final usage or exit status.
- **Several workers of one local batch** must have the same capacity and use
  consistent device identifiers. A smaller worker can reject a command for
  the entire batch. Use equal workers and disjoint CPU and GPU sets to avoid
  waiting for a shared device. Separate Slurm jobs rely on site placement.
- **Wide requests can wait indefinitely** while smaller additions fill
  the available cores. This also happens when GPU work takes every core
  a CPU command needs. Give a time-sensitive command its own pool or
  start it before adding smaller work. Leave memory headroom as well.
  Status does not measure spare memory per worker.
- **Total memory of parallel commands** is unknown. `max_process_rss_mib` covers
  one process. For a build, measure an isolated job with the same parallelism,
  check the cluster's memory accounting and leave headroom.
- **Budgets** for core-hours or storage do not exist. Before:
  `praxic_evidence/pool/budget.py`.
- **Placement rules** are limited to amounts. You cannot ask for an exclusive
  node per command, a certain host, or the node that holds an earlier output.
- **Slurm job arrays** cannot be submitted. Use `submit --jobs N` to run a
  batch with several workers.
- **Mixed pools can spend GPU time waiting for inputs.** Workers keep
  capacity for downstream work and failover. They cannot predict queue
  delays or preempt smaller commands. Split costly stages if necessary.
  An unknown supplier can keep dependents waiting until walltime.
  Poll `collect` from the submitting host. If Slurm forgot a job,
  independently verify every worker stopped before using
  `collect POOL --confirm-ended`.
- **Partition memory limits** are not checked before submission. Compare
  `--mem-per-cpu` from `submit --dry-run` with the site limit. An unfamiliar refusal
  can leave the batch unconfirmed. [Resolve the batch and revise the
  request](../praxic/guide.md#revising-a-memory-request) before retrying.
- **Copies of active studies** retain the original job IDs and absolute paths.
  A copy made while a writer is active can also miss results. Wait for
  the writer and the transfer to finish before opening the copy. To see
  results early, collect and save them on the writer host. Cancel jobs
  from the original study and never execute copied job scripts.
- **Lost submission replies** can require intervention if Slurm has no
  unique matching job or accounting is unavailable. Follow the
  [recovery steps](../praxic/guide.md#revising-a-memory-request)
  before retrying. Do not remove the batch directory.
- **Measurements** of hardware and builds through hwloc, Spack, CUDA, ReFrame and
  Adiak are gone. Run such a tool as a command and keep its output as data.
  Before: `praxic_evidence/instruments/`.

## Lean

- **No sandbox.** Lean files can run code while they compile, with your
  permissions. Check only proofs you trust. Before:
  `praxic_evidence/lean_sandbox.py`.
- **No independent check.** Praxic trusts the axioms that Lean reports. It does
  not replay a proof with a second checker.
- **No drafts.** An unfinished theorem is listed but not kept in the graph.
- **Old Lean exports** use the full data name if declared. Restore missing
  contents or run the operation again. If both the name and the JSON field
  can be exported, `prove` prints two commands. Export again with
  `--field LEAN_NAME` for each alias that should select a field.
- **Only numbers** go from results into Lean, one at a time. Decimals
  become the exact fraction that is written in the result.
- **Meaning** is not checked. Whether a Lean statement says what the text says
  stays an assumption, called `meaning:CLAIM`. It quotes the Lean statements of
  claims, but not the definitions in your own files. If you change such a
  definition, read the assumption again and `confirm` it. The next `prove`
  in an older study may add previously hidden arguments or exported statements
  to a claim. Review any judgments that relied on the shorter text.

## The record

- **An unused tag you delete can come back** when you import the whole study again.
  Check `created_tags` and use `praxic remove --tag base/TAG` to remove it again.
- **`NaN` and infinities** are not JSON numbers, so `praxic --json list` shows them
  as null with a warning. Use text, `--csv`, Python or `praxic read RESULT` to see
  them. To retain all digits when reading JSON in Python, use
  `json.loads(text, parse_float=Decimal)` with `Decimal` from `decimal`.
- **`confirm` and `judge` cannot know what you read before the call.** If someone
  rewords a claim between your `show` and your `confirm`, you confirm the new words.
  Give the text to `judge`, or run `show` again right before and after.
- **Judgments and proofs from before 31 December 2026** do not say which words were the text of a claim
  and which its Lean statement. If either has several lines, they need one more
  `confirm` or `prove`. Praxic assumes that a claim with one line of each had them
  back then too, and that a claim without a Lean statement never had one.
- **A reworded assumption still excuses inputs** in the map of a template or
  operation, because nobody signed its earlier words. Use `judge` for claims that
  allow reuse, or `withdraw` the old one and declare the new one under another name.
- **Failures collected before format 11** no longer show up in `check` or `list`.
  Read the reports under `.praxic/history`. A new attempt is recorded again.
- **Earlier runs of a result cannot be listed.** They stay stored until `clean`,
  but only the present one has a name. Save a result before you change its inputs
  if you want to compare the contents.
- **Old runs lack the final argument list.** `show RESULT` says when it was
  not recorded. Check the original study script and logs for clues. Today's
  template can differ from the one used.
- **Reusing an operation name** replaces the old operation without warning.
  Its previous results can lose their names. To keep them, use fresh output
  names and a new `--name` or omit `--name` and let Praxic choose one.
- **Conditions cannot look at result contents, notes or graph relations**, such as
  every score above 3 or everything that rests on a mesh. Use a table or `affects`
  to find the names, then tag them.
- **Templates cannot be tagged.** Tag what they made with `tag TAG -s template:NAME`.
- **A tag has no history**, author or date. Put the reason in `--about`, or in a claim if
  results should rest on it.
- **Tags belong to a name, not to a version.** After a rerun with other inputs, `final` is still
  there. Check the state, and `save` a version you want to freeze.
- **Removing an operation leaves the values given inside it**, such as `solve-17.panels`. They
  show up in views again even if a hidden tag was on the results. Remove them by name.
- **`kept_tags` compares only tags in the incoming study.** If a selected part no longer contains
  a tag, the report misses local assignments of it. Import the whole study to see them if the tag
  still exists there. If someone deleted or renamed it there, the report omits the old name.
  Compare `praxic tags` in both studies to find those names.
- **Notes on imported tags do not follow the other study**, nor does whether they hide data. The first
  import decides, so that your own choice is never replaced. `kept_tags` names those that differ. Use `tag base/TAG --about` to change it. If you clear it, the next import brings theirs.
- **A result whose copy you dropped still counts as stored** in `save` and `drop`. Saving it fails, and
  dropping it again frees nothing. Run it again first.
- **An imported tag that you take off stays off**, until an import sees that the other study took it off
  too. After that a new one arrives again. `kept_tags` in the report names it. To have it back, put
  it on yourself with `tag base/TAG NAME`.
- **A missing copy of a hidden result does not fail `save --check`.** A plain `save` does not write
  it, and Praxic does not remember whether you saved it before you hid it. `not_checked` names it. Use `--include-hidden` in both if you save hidden results.
- **Very long conditions are slow.** A thousand `name:` terms take about 7 seconds with 30,000
  data. Give the names themselves, or tag them.
- **`verify` checks the whole study.** To review one target, run `check TARGET`
  for freshness and `trace TARGET` for its inputs. To check only its stored copies,
  take it out with `extract` and run `verify` there.
- **Predictions and notes** declared as inputs count for reuse. Keep a
  frozen copy in each study. Adding later notes to a shared source can put
  every earlier result that used it out of date.
- **No history of edits.** Runs identify inputs by their contents and
  ports. Linking an identical later build can change the source shown in
  a trace while the result stays current. Keep the study script in Git
  and [copy the study before changing it](../praxic/guide.md#build-the-executable-from-source).
- **Studies in formats 9 to 13** can be read. The first change makes them format 14,
  which earlier versions refuse. Finish and collect older batches with the
  version that submitted them. Format 9 did not mark inline values, so a clone
  shares them, and repeating `use` with `-i n:=0` is refused. Use `-i n=OPERATION.n`
  to keep the input.
- **Automatic file names depend on the study.** A template declared before the
  names `in-x` and `out-y` keeps `x` and `y` when you declare it again, but the same
  script gives the new names in a new study. Look in `praxic plan`, or name the files.
- **The separate machine adapter prototype** also used format 12, with a different
  database layout. Open studies made there with the prototype. There is no automatic
  conversion for those studies.
- **No migration** from studies of the old system before format 9.
- **No protection against cheating.** Anyone who can write to the study can change
  its record.
- **Several reasons for one claim** are not possible, because data has at most one
  producer. Use one judgment with all the evidence.
