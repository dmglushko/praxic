# Run a batch of experiments in Studio

Studio and the [queue CLI](queue.md) share a plan, status file and controls.
The desktop window needs the [Studio extra](installation.md) and a Linux or
WSL desktop with `taskset`. Opening a plan reads declarations. Starting a
queue executes the selected code with your account permissions.

![Six examples in a local queue, with two jobs using three cores and 3072 MiB](images/queue.png)

## Try two workflows

Create two small synthetic projects and open a blank queue in their parent.

```sh
praxic new reference --preset numerical-simulation
praxic new replication --preset stochastic-simulation
praxic-studio --new-queue batch.json
```

1. Choose **Add job**, keep **Workflow**, set the target to `reference`
   and the job ID to `baseline`. Reserve 256 MiB and one core.
2. Add another workflow named `repeat` targeting `replication`. Enter
   `baseline` under **After jobs**. This dependency controls execution
   order. Each project reads its own declared inputs.
3. Choose **Capacity**. Set a ceiling of one core and 512 MiB. Enter `[]`
   to keep GPUs hidden, then apply. Leave a field blank to inherit it.
4. Save the file. **Plan** checks dependencies, capacity and declared files
   without importing any job's code. Review the resolved paths. Studio uses
   the plan's directory as the working directory for settings and launches.
5. Choose **Run queue** and enter `queues/first` as the new output directory.
   Review the targets and equivalent terminal command. Confirm only if
   you trust the scripts, modules and inputs.

You can also open an existing plan through **Workflows** in `praxic configure`,
or by running `praxic-studio --queue batch.json`. Saving refuses to replace
a plan edited on disk since you opened it. An edit that leaves all fields
unchanged preserves the original resume fingerprint.

## Coordinate two queues

Choose the same **Shared resource pool** directory in both launch dialogs
to reserve disjoint cores and GPUs and share a memory budget. Give both
queues the same effective capacity. Each job can request a different share.
Use a dedicated local directory separate from the project cache, output
and resume folders. See [pool requirements](queue-resources.md) before use.

Set a default in **Machine** under **Execution**. A launch override stays
local to that run and does not change the portable plan. The preview
includes the exact CPU IDs, GPU IDs and pool path. Confirm again if any
of these change.

## Watch a run

Keep the launching window open. The process runs in the foreground. To
watch the same queue from a second window, including one started at the
command line, use the directory that holds its status file.

```sh
praxic-studio --monitor queues/first
```

Select a row to see its dependencies, resource request and assigned
devices. Capacity bars show reservations. Memory reservations guide
admission and cannot stop a job from allocating more RAM. **View log**
opens recent stdout or stderr for the selected attempt. **Results**
opens a local saved report when the attempt has produced one.

In a shared run, the main bars show only this queue. Choose **Shared pool**
to see all active reservations and the remaining resources. The view
updates while open. Hover over a queue name for its full output path.
When opening a monitor from disk, check the displayed directory before
choosing **Inspect pool**. Opening the monitor alone never reads that path.

- **Pause** stops new admissions. Active jobs can complete or time out.
- **Continue** permits admissions again, subject to resource limits.
- **Cancel queue** asks the runner to terminate active processes and
  cancel pending work. A request can take time to reach the runner.
- After the run ends, use **Resume** in the launching window to check
  previous successes and rerun missing work in a new directory. Keep
  previous outputs. The new status can refer back to them.

The runner rechecks the approved plan, file digests and effective
configuration before starting. Keep files stable during the run. A changed
input detected before admission fails the job without charging an attempt.
The [resume rules](queue.md) explain what happens after a change. For
programmatic editing and confirmation, see [QueueDraft](queue-authoring.md).
