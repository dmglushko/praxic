# What does not work yet

This page lists what Praxic cannot do, so that nobody has to find out the hard
way. When you add something, remove it here. When you hit a new limit, add it.

The old system had several of these. Its code and documents are in the Git
history at `d46973f`, for example `git show d46973f:docs/pools.md`. Use them for
the lessons, and design the feature again for the graph.

## Most wanted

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

## Results that choose the next steps

See [the guide](../praxic/guide.md#let-results-choose-the-next-steps).

- **Something has to stay alive.** Workers cannot open the study, so another
  process has to read each decision. Locally that is `praxic run`. On Slurm it is
  `praxic follow`, which has to run on the host that makes all changes, usually a
  login node. If it dies, the jobs finish what they were given and then nothing
  new starts until you run the same command again. If your site forbids small
  long-running processes there, call `praxic submit` again after each `collect`,
  or run `praxic run` inside one job. The node of that job is then the only host
  that may change the study.
- **After a crash, `praxic run` first reports** the interrupted run and stops
  once. Use `praxic collect; praxic run TARGET` when you restart it automatically.
- **`praxic run` works in rounds.** It reads decisions once everything of the
  round has ended, so a quick branch waits for a slow one. Start one `praxic run`
  per branch in separate processes. `follow` reads each decision when it looks,
  every 30 seconds by default.
- **You cannot build on a step that nobody chose yet**, because its result has no
  name in the study. Let the rule choose that work too, for example a plot
  together with the last solve. After the first run you can build on a step that
  [always has the same name](../praxic/guide.md#let-results-choose-the-next-steps).
- **Steps that are no longer chosen stay**, with their results. `check` without names
  counts them as not current until you remove them. Name your targets, or
  follow the suggestion in `status`.
- **A step belongs to one decision.** Two decisions that want the same work
  each need their own names for it. The work still runs once, with two exceptions: a
  pool of `submit` or `add` and another one start it at the same time, or one of its
  inputs is only made in the same batch, so nobody can tell yet that it is equal.
- **Name a decision or a step, not a value written in a step** (`solve-20.panels`). If the rule
  stops writing that value during the call, `run` ends with exit `2`, and `follow` after ten minutes.
  The results are kept. Run it again with another name.
- **`follow` gives new steps to an open job only if all of them fit.** Otherwise all go to a
  new job, so a small step can wait in the queue with a large one.
- **A command must not change its own source files.** If one secretly changes a file that is declared as
  an input, its result is out of date at once and `follow` runs it again without end. Write
  to declared outputs only.
- **A restarted `follow` counts lost allocations from zero.** Work that never fits its walltime
  gets three allocations per start. The suggested service does not start
  again after `follow` gave up on such work, only after a crash. Give a walltime that fits.
- **If the connection breaks during `sbatch`**, `follow` cannot tell whether there is a job.
  It never submits the same work again by itself, and after ten minutes it needs you. See
  [what to do](../praxic/guide.md#keep-it-going-without-you).
- **Use one `follow` for the same targets.** Two would share their pools, and the
  first to finish closes them. The other then submits a new one.
- **After a kill, also by `systemctl stop`, nobody closes the pools.** Their jobs end by themselves
  after `--idle-seconds`, or go on once `follow` is started again.
- **Tried only with a stand-in for Slurm.** Start with a small study on a real cluster.

## Running work

- **Leaving an agent session** can kill local workers and collectors,
  even in `tmux`. A submitted job may keep running. Use a user service
  on the writer host where available. Check the service log and the
  named pool before restarting. Services can stop at logout or shutdown.
- **Before switching versions**, finish all active batches and collect
  reports with the submitting version. A study from before format 11 with an open pool
  or an unread failure can be read, but refuses every change until then.
  If that version is gone, verify that the pool has stopped, move its folder out of
  `.praxic/batches` and remove `.praxic/active-pools.json` or `.praxic/unreported`.
- **A pool that Praxic cannot read** holds up the work it contains, and
  `collect` without a name ends with an error after collecting the others. Wait or
  restore the files. Otherwise verify that it stopped and use
  `collect POOL --set-aside`, which keeps its files.
- **A local run on another host** stops all changes to the study until it ends.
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
  which earlier versions refuse. Finish and collect the batches of formats 9 and 10 with
  the version that submitted them. Format 9 did not mark inline values, so a clone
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
