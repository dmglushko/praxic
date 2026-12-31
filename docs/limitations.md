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
- **Selective import** is unavailable. Import a whole study for connected
  evidence. Saving a result and its trace separately leaves review to you.
- **Imports copy the graph and its current results.** Source paths still
  point to the original files. Keep those paths when moving a copy.
  Import again for graph changes. Removed names stay here and are listed.
- **Imported proofs** can only be checked again in their own study.
- **Sharing a study needs exclusive hard links.** If several machines link the same
  name, the filesystem must let one succeed. Praxic refuses changes on a filesystem
  without hard links. If one claims to have them but lets two succeed, Praxic notices
  it afterwards and stops, and one of the two changes is lost. **The full check has yet to pass
  between real nodes or with two users.** The first run on two BeeGFS nodes found a brief failure
  to read a change and a refusal to move an open file. The fixes still need a run there. Run
  [`tests/two_nodes.py`](../tests/two_nodes.py) between two compute nodes, and between a login node and a
  compute node, before relying on your filesystem.
- **Many separate runs make many files.** Declaring one command and running it alone adds about
  23 files and folders: 5 changes, stored copies of its input and result, and 16 in `history/`. So 1000 separate
  runs take 23,000. Mind a limit on the number of files. One `run` or `submit` of many results needs far
  fewer, and so does one `study.edit()` block for many changes in Python. The 16 in `history/` are the folder
  of the pool with six folders in it, the commands (`manifest.json`), the report, what the machine offered
  (`capacity.json`), the mark that the run ended, the entry that closed the pool, and for each command who took it, its result and
  its log, and one for the worker. They are separate because workers write them at the same time. Once a
  pool is in the archive, everything but the logs could be joined into one file. Praxic does not do that yet.
- **If your disk quota is full, `clean` and `drop` fail too**, because they first have to save changes. Delete
  the folder `.praxic/copies`, which is always safe, and try again. If that does not free enough,
  make room outside the study. Never delete anything in `.praxic/changes`.
- **"Nothing was changed" is about the records.** A refused change can still have stored a copy
  of an input, or brought back one that was dropped. That is harmless, and `clean` removes it.
- **Changes from another machine can show up late**, on NFS up to about a minute. Until
  then you read an older state. Edited source files can look unchanged for as long.
- **One process at a time changes pools and stored copies**, on all machines together. If its
  machine is lost, someone has to [confirm that](../praxic/guide.md#several-machines), because nothing
  tells a lost machine from a slow one. After a wrong confirmation, a process that still runs
  is refused at its next change, and copies that it was deleting come back. Another file step that
  it was in the middle of can still happen, such as moving a pool to the archive.
- **A pool whose jobs are on two Slurm clusters is left to you.** Praxic never cancels or releases it by itself,
  because both clusters can use the same job numbers. Stop its jobs with `scancel --clusters`, then confirm that they ended.
- **`judge` and `confirm` only notice changes during the call.** If someone changed the claim or its evidence
  after you looked but before you called, your judgment is about the new state. Read them again right before.
- **Do not export into the same folder from two processes.** `save` then can mix their files.
- **Progress compares clocks.** How long ago a worker on another machine was active can be wrong if the clocks
  differ. Nothing is decided by it.
- **Restarted containers, and machines on a network disk,** look like other machines
  after a restart. Confirm there too. Virtual machines cloned while running can look like one machine.
- **A local pool can only be managed where it runs**, on the same machine and in the same process
  namespace. If that is gone, verify that its processes have stopped
  before using `collect POOL --confirm-ended`.
- **A process that you stop with Ctrl-Z in the middle of a change** makes others on the same machine
  wait and then fail with `Busy`. Continue or end it. Other machines go on.
- **Only the Slurm cluster that has the jobs of a pool can manage it.** Praxic remembers its name, and
  refuses to submit to another cluster, for example with `--clusters` or `SBATCH_CLUSTERS`.
  It cannot do so if `scontrol show config` does not work when you submit. Then do not collect the pool from
  another cluster that shares the folder, because that one may know the same job numbers.
- **Clocks that are wrong by more than an hour** can hide a change of a source file on a network
  filesystem, if it happens within the same clock tick as the change before. On Lustre, the
  machines themselves set the times of files, so `clean` may remove the unfinished
  copy of a machine whose clock is a day behind. That machine then reports an error.
- **Copy a study while nobody changes it.** Praxic refuses to change a copy that lacks files of changes, and
  `verify` lists them. If only the very last ones are missing, it notices that only
  if `.praxic/copies` has a full copy of a later state. Otherwise the copy looks like an older state of the study.
- **Do not merge two copies of a study** with a synchronization tool. If both changed, their files have the same
  names. Praxic usually notices that and stops, but it cannot join them. Use `import`.

## Running work

- **Leaving an agent session** can kill local workers and collectors,
  even in `tmux`. A submitted job may keep running. Use a user service
  where available. Check the service log and the
  named pool before restarting. Services can stop at logout or shutdown.
- **Before switching versions**, finish all active batches and collect
  reports with the submitting version. A study from before format 11 with an open pool
  or an unread failure can be read, but refuses every change until then.
  If that version is gone, verify that the pool has stopped, move its folder out of
  `.praxic/batches` and remove `.praxic/active-pools.json` or `.praxic/unreported`.
- **Stop older versions on other machines before the first change with this one.** That
  change moves the records of a study in format 9 to 11 to format 12, and older versions
  refuse it from then on. Praxic sees an older version at work only on the same machine. If one still
  wrote to the old file after the move, its changes are kept in `study-format-N-changed-later-ID.db`, and
  an error says so once. They are not in the study.
- **A pool that Praxic cannot read** holds up the work it contains, and
  `collect` without a name ends with an error after collecting the others. Wait or
  restore the files. Otherwise verify that it stopped and use
  `collect POOL --set-aside`, which keeps its files.
- **A job stuck in `COMPLETING`** still counts as running, so even
  `--confirm-ended` waits until Slurm clears it.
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
- **An addition cannot wait for an unfinished parent in another batch.**
  Wait for the parent to finish, then collect it. Other operations in
  that batch can keep running while you correct it or add a child.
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
- **Slow scheduler polls** can keep others from changing pools for more than two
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
  stays an assumption, called `meaning:CLAIM`.

## The record

- **`NaN` and infinities** are not JSON numbers, so `praxic --json list` shows them
  as null with a warning. Use text, `--csv`, Python or `praxic read RESULT` to see
  them. To retain all digits when reading JSON in Python, use
  `json.loads(text, parse_float=Decimal)` with `Decimal` from `decimal`.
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
- **`verify` checks the whole study.** To review one target, run `check TARGET`
  for freshness and `trace TARGET` for its inputs. Checking stored copies
  still requires `verify` without a target.
- **Predictions and notes** declared as inputs count for reuse. Keep a
  frozen copy in each study. Adding later notes to a shared source can put
  every earlier result that used it out of date.
- **No history of edits.** Runs identify inputs by their contents and
  ports. Linking an identical later build can change the source shown in
  a trace while the result stays current. Keep the study script in Git
  and [copy the study before changing it](../praxic/guide.md#build-the-executable-from-source).
- **No self-contained export** of a result or study with its evidence.
  Copy the study and any external files listed in `praxic --json verify`.
  Preserve relative paths, including sibling directories.
- **Studies in formats 9 to 11** can be read. The first change makes them format 12,
  which earlier versions refuse, so finish and collect their batches with the
  version that submitted them. Format 9 did not mark inline values, so a clone
  shares them, and repeating `use` with `-i n:=0` is refused. Use `-i n=OPERATION.n`
  to keep the input.
- **Automatic file names depend on the study.** A template declared before the
  names `in-x` and `out-y` keeps `x` and `y` when you declare it again, but the same
  script gives the new names in a new study. Look in `praxic plan`, or name the files.
- **No migration** from studies of the old system before format 9.
- **No protection against cheating.** Anyone who can write to the study can change
  its record.
- **Several reasons for one claim** are not possible, because data has at most one
  producer. Use one judgment with all the evidence.
