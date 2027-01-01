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
- **Imports leave files in place.** Source paths still
  point to the original files, or to those of the part you imported. Keep that
  folder when moving a copy. Import again for graph changes. By default names
  that are gone there stay here and are listed.
- **An import cannot merge two changes to one thing.** If an operation or claim changed on
  both sides since the last import, the import is refused and changes nothing, even if you
  changed a rule and they changed an input. Undo or remove yours, or give it a
  name outside the prefix. To give up all your edits and additions under
  that prefix, use `import --discard-changes`. An import is also refused if operations that it does not
  bring no longer fit a changed template, use a name that is gone there, or rely on a claim that says something
  else now. Import a part that has them too, or remove them first.
- **What you remove from an import comes back** with the next one, and the report
  names it. Withdraw it instead.
- **Editing a file of another study in place** is no change here. Imported files stay in the folder they
  came from, so the next part brings its own version of the file.
- **Imports from before format 13** were not recorded, so everything under their prefix counts as yours.
  If anything differs there now, the next import is refused and names it. First import the version you
  have again, which records it. If you no longer have that version, use another prefix, or
  remove the named items. With `--discard-changes`, a part can only spare
  earlier imports that Praxic recorded. Use a new prefix if in doubt.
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
  the commands in a shell script, is not even named, unless you declared it. Reports of whole batches
  and claims made *from* the result stay behind. Name such a
  claim as well if it should come along.
- **Logs from older imports** stayed in the other study. Runs imported before
  imports kept logs show up under `missing_logs`. Import the original study again
  under the same prefix to add them.
- **Sharing a study needs exclusive hard links.** If several machines link the same
  name, the filesystem must let one succeed. Praxic refuses changes on a filesystem
  without hard links. If one claims to have them but lets two succeed, Praxic notices
  it afterwards and stops, and one of the two changes is lost. All 16 checks passed in five runs on
  BeeGFS with `8237733`, three between compute nodes and two between a login node and a
  compute node. **Sharing between two users still needs a real test.** Run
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
- **One process at a time holds the claim** to change existing pools and remove stored copies. If its
  machine is lost, someone has to [confirm that](../praxic/guide.md#several-machines), because nothing
  tells a lost machine from a slow one. After a wrong confirmation, a process that still runs
  is refused at its next change, and copies that it was deleting come back. Another file step that
  it was in the middle of can still happen, such as moving a pool to the archive.
- **A pool whose jobs are on two Slurm clusters is left to you.** Praxic never cancels or releases it by itself,
  because both clusters can use the same job numbers. Stop its jobs with `scancel --clusters`, then confirm that they ended.
- **`judge` and `confirm` only notice changes during the call.** If someone changed the claim or its evidence
  after you looked but before you called, your judgment is about the new state. Give the text to
  `judge`, or run `show` again right before and after.
- **Do not export into the same folder from two processes.** `save` then can mix their files.
- **Progress compares clocks.** How long ago a worker on another machine was active can be wrong if the clocks
  differ. Nothing is decided by it.
- **Restarted containers, and machines on a network disk,** look like other machines
  after a restart. Confirm there too. Virtual machines cloned while running can look like one machine.
- **A local pool can only be managed where it runs**, on the same machine and in the same process
  namespace. Others can edit the study and run other operations. If that namespace is gone,
  verify that its processes have stopped before using `collect POOL --confirm-ended`.
- **A process that you stop with Ctrl-Z in the middle of a change** makes others on the same machine
  wait and then fail with `Busy`. If it holds a claim, other machines that need
  that claim also wait. Continue or end the stopped process.
- **Only the Slurm cluster that has the jobs of a pool can manage it.** Praxic remembers its name, and
  refuses to submit to another cluster, for example with `--clusters` or `SBATCH_CLUSTERS`.
  If both attempts at `scontrol show config` fail and `sbatch` returns no cluster name,
  Praxic cannot tell which cluster accepted the jobs. Collect or cancel them only from the
  cluster where you submitted them. Another cluster may use the same job numbers.
- **Clocks that are wrong by more than an hour** can hide a change of a source file on a network
  filesystem, if it happens within the same clock tick as the change before. On Lustre, the
  machines themselves set the times of files, so `clean` may remove the unfinished
  copy of a machine whose clock is a day behind. That machine then reports an error.
- **Copy a study while nobody changes it.** Praxic refuses to change a copy that lacks files of changes, and
  `verify` lists them. If only the very last ones are missing, it notices that only
  if `.praxic/copies` has a full copy of a later state. Otherwise the copy looks like an older state of the study.
- **Do not merge two copies of a study** with a synchronization tool. If both changed, their files have the same
  names. Praxic usually notices that and stops, but it cannot join them. Use `import`.

## Results that choose the next steps

See [the guide](../praxic/guide.md#let-results-choose-the-next-steps).

- **Something has to stay alive.** Workers cannot open the study, so another
  process has to read each decision. Locally that is `praxic run`. For submitted jobs it is
  `praxic follow` on any machine that can reach the jobs and the study, usually a
  login node. If the last follower stops, the jobs finish what they were given and
  nothing new starts until you run the command again. If your site forbids small
  long-running processes there, call `praxic submit` again after each `collect`,
  or run `praxic run` inside one job. Others can still work on the study.
- **After a crash, `praxic run` first reports** the interrupted run and stops
  once. Use `praxic collect; praxic run TARGET` when you restart it automatically.
- **`praxic run` works in rounds.** It reads decisions once everything of the
  round has ended, so a quick branch waits for a slow one. Start one `praxic run`
  per branch in separate processes. `follow` reads each decision when it looks,
  every 30 seconds by default.
- If a run gave up after making a decision current, repeating `run --select stale`
  can say nothing matches, so name the decision or use `check` to find unfinished work.
- **You cannot build on a step that nobody chose yet**, because its result has no
  name in the study. Let the rule choose that work too, for example a plot
  together with the last solve. After the first run you can build on a step that
  [always has the same name](../praxic/guide.md#let-results-choose-the-next-steps).
- **A part cannot predict future choices.** If the rule may name other templates or
  data on its next run, include them in the part or extract the whole study.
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
- **Two followers of the same targets can share pools.** When one closes a pool, the
  other may need a new allocation. They take turns collecting and reserving work.
- **After a kill, also by `systemctl stop`, nobody closes the pools.** Their jobs end by themselves
  after `--idle-seconds`, or go on once `follow` is started again.
- **Tried only with a stand-in for Slurm.** Start with a small study on a real cluster.

## Running work

- **Leaving an agent session** can kill local workers and collectors,
  even in `tmux`. A submitted job may keep running. Use a user service
  where available. Check the service log and the
  named pool before restarting. Services can stop at logout or shutdown.
- **Before switching versions**, finish all active batches and collect
  reports with the submitting version. A study from before format 17 with an open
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
  copy to restore if it changes. External calls can time out after 30 seconds
  (5 for polling and cancellation, 65 for submission), including Python startup.
  A slow call can keep the pool claim long enough for another command to
  report that the study is busy. Wait and retry. A false end can release a silent remote worker's work
  too early. Check the machine before retrying. A false active report can
  veto confirmation while the adapter still reports it. If the file is
  missing, including after moving it aside, stop jobs directly, verify
  every worker stopped and use `collect POOL --confirm-ended`. The worker stop
  marker alone cannot stop a job waiting in the queue.
- **A spare worker may repeat a command** if shared storage temporarily
  hides a finished result. Make commands safe to repeat. Use a single
  worker if a second execution is costly.
- **A pool that Praxic cannot read** can hold up collection of work that used
  its results. Plain `collect` finishes unrelated pools and names the problem.
  Restore the files and retry. If recovery is impossible, verify that all
  workers stopped before using `collect POOL --set-aside`. This keeps the files
  but releases the pool without importing missing results. You may then need
  to compute those inputs again.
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
    for a step that a decision has yet to declare. Use `follow` on the decision.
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
- **Slow scheduler polls** can keep others from changing pools for more than two
  seconds. Another caller can then get `Busy` even for independent work.
  Retry after the poll finishes. A preliminary check can read the queue
  without a claim. Recovering a job ID or retiring a pool needs the claim.
- **Repeated CLI startup** can be slow on shared storage. Open a study
  once in Python to [collect, check and save](../praxic/guide.md#keep-a-pool-or-collector-running-after-an-agent-exits).
- **Empty failure logs** can result from a script redirecting its own
  diagnostics. Try `praxic history RESULT` for files the command left in scratch.
  Mirror essential diagnostics to stderr so the file limit cannot remove them.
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
  Poll `collect` from a host on the same cluster. If Slurm forgot a job,
  independently verify every worker stopped before using
  `collect POOL --confirm-ended`.
- **Partition memory limits** are not checked before submission. Compare
  `--mem-per-cpu` from `submit --dry-run` with the site limit. An unfamiliar refusal
  can leave the batch unconfirmed. [Resolve the batch and revise the
  request](../praxic/guide.md#revising-a-memory-request) before retrying.
- **The history limit counts equal files in full.** They share space on disk, but five equal
  10 MB files count as 50 MB, so old files can be dropped while there is room. Raise the limit
  with `praxic history --limit BYTES`. Files kept by versions before 1 January 2027 stay as separate copies.
  Copying a study with plain `rsync` also separates shared files. Use `rsync -H` or `cp -a`.
- **Every copy of a study takes its full size again.** Studies do not share stored
  copies with each other, and on ext4, the usual WSL disk, `cp --reflink=auto` silently makes a full copy.
  To review a few results, `praxic extract` them instead of copying the study, and delete the
  folder after the report. Check free space first. On WSL check the Windows disk too.
- **Copies of active studies** retain the original job IDs and absolute paths.
  A copy made while a writer is active can also miss results. Wait for
  the writer and the transfer to finish before opening the copy. To see
  results early, collect and save them in the original study. Cancel jobs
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
- **Judgments and proofs from before 31 December 2026** do not say which words were the text of a claim
  and which its Lean statement. If either has several lines, they need one more
  `confirm` or `prove`. Praxic assumes that a claim with one line of each had them
  back then too, and that a claim without a Lean statement never had one.
- **A reworded assumption still excuses inputs** in the map of a template or
  operation, because nobody signed its earlier words. Use `judge` for claims that
  allow reuse, or `withdraw` the old one and declare the new one under another name.
- **Failures collected before format 11** no longer show up in `check` or `list`.
  Read the reports under `.praxic/history`. A new attempt is recorded again.
- **Run history starts in format 17.** Old records cannot reliably tell which
  results shared an execution. For older work, use `collect ID` and saved files.
  After a worker or disk loss only surviving publications can be reported.
  Check the pool archive and scheduler accounting for interrupted commands.
  If SIGTERM or SIGKILL ends a local `praxic run` process, the runner can
  delete scratch before any files are saved, even when the log survives.
  Use `praxic cancel BATCH` when possible and save critical checkpoints separately.
- **The [history limit](../praxic/guide.md#find-an-earlier-run) covers collected
  private files.** The default is 15 GiB per study. Before collection,
  leave room for the allowance per worker per batch, plus running scratch.
  Collect frequently. Each worker uses the limit at submission. A smaller limit applies at collection too. Logs and
  reusable outputs can grow beyond the limit. Use `clean` to end reuse of
  unbound runs, and archive whole studies separately.
- **Only regular files left in the work directory are kept.** Links to
  other paths, pipes, inaccessible folders and files written elsewhere
  can be missed. Write a regular checkpoint in scratch. For files you
  cannot afford to lose, arrange a separate durable copy. History reports
  availability without verifying the contents of private files. If an
  interruption leaves extra files, finish collecting and run `clean`.
- **Old runs lack the final argument list.** `show RESULT` says when it was
  not recorded. Check the original study script and logs for clues. Today's
  template can differ from the one used.
- **Reusing an operation name** replaces the old operation without warning.
  Find previous executions with `history NAME`. To keep both results in
  the graph, use fresh output names and a new `--name` or omit `--name`
  and let Praxic choose one.
- **Conditions cannot look at result contents, notes or graph relations**, such as
  every score above 3 or everything that rests on a mesh. Use a table or `affects`
  to find the names, then tag them.
- **Templates cannot be tagged.** Tag what they made with `tag TAG -s template:NAME`.
- **A tag has no history**, author or date. Put the reason in `--about`, or in a claim if
  results should rest on it.
- **Tags belong to a name, not to a version.** After a rerun with other inputs, `final` is still
  there. Check the state, and `save` a version you want to freeze.
- **Removing a step chosen by a decision also removes its inline values.** For other
  operations, values such as `solve-17.panels` stay and become visible again even if
  the results had a hiding tag. Remove those values by name.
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
- **Studies in formats 9 to 16** can be read. The first change makes them format 17,
  which earlier versions refuse. Finish and collect older batches with the
  version that submitted them. Archived format 16 failures can be acknowledged
  with the new version. Format 9 did not mark inline values, so a clone
  shares them, and repeating `use` with `-i n:=0` is refused. Use `-i n=OPERATION.n`
  to keep the input.
- **Automatic file names depend on the study.** A template declared before the
  names `in-x` and `out-y` keeps `x` and `y` when you declare it again, but the same
  script gives the new names in a new study. Look in `praxic plan`, or name the files.
- **The separate prototypes** used different layouts for machine adapters (12),
  decisions (12 and 13) and shared studies (numbered changes in 12). Open those studies with the version that made them.
  There is no automatic conversion.
- **No migration** from studies of the old system before format 9.
- **No protection against cheating.** Anyone who can write to the study can change
  its record.
- **Several reasons for one claim** are not possible, because data has at most one
  producer. Use one judgment with all the evidence.
