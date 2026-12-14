# Run a batch of experiments in web Studio

The Queue tab and the [queue CLI](queue.md) share their plan format,
status files and controls. Use Linux or WSL with `taskset`. Opening a
plan only reads it. Running jobs executes trusted code as your user.

## Try two workflows

Create two small synthetic projects and open a blank queue in their parent.

```sh
praxic new reference --preset numerical-simulation
praxic new replication --preset stochastic-simulation
praxic-studio --new-queue batch.json
```

1. In **New job**, enter `baseline` for Job ID and `reference` for Target.
   Keep Workflow selected. Reserve 256 MiB and one core. Scroll down in
   the editor and click **Apply job**.
2. Add another workflow named `repeat` targeting `replication`. Enter
   `baseline` under **After jobs** and click **Apply job**. Dependencies
   set execution order. Each project reads its own declared inputs.
3. Under **Capacity**, set a ceiling of one core and 512 MiB. Enter `[]`
   for GPU IDs to hide GPUs. Leave limits blank to inherit local settings.
4. Choose **Save plan**. Set a new output directory such as `queues/first`.
   **Plan** checks dependencies, capacity and declared files without
   importing job code. Review the resolved paths and command.
5. Choose **Run queue** and confirm the jobs, reservations, paths and
   command. Studio repeats the plan check before launching and the runner
   checks the approved digest before executing.

Use **Open** for a plan relative to the Studio directory or run
`praxic-studio --queue batch.json`. Select a job ID to edit or remove
that job. Saving refuses stale edits. **New** starts a fresh plan at the
entered path and refuses to replace an existing file.

Studio runs the queue CLI with the selected project interpreter and the
plan's parent directory as its working directory. Targets, script inputs,
new output and pool paths are relative to the plan. Monitor and resume
paths are relative to the Studio project. Keep the plan and all its
targets, resource pools and outputs within that project. To work across
projects, open their common parent with `praxic studio DIR`.

## Coordinate two queues

Choose the same **Shared pool** directory in both launch forms to reserve
disjoint cores and GPUs and share a memory budget. Use the same effective
capacity in both plans. Each job can request a different share. Use a
dedicated local directory separate from the cache, output and resume
folders. See [pool requirements](queue-resources.md) before use.

A pool override applies to one launch. The preview includes CPU IDs,
GPU IDs and pool path. Confirm again if any of these change. In the
monitor, **Shared pool** asks before opening a pool recorded in a status
file and shows a snapshot of allocations and remaining resources.

## Watch a run

The monitor opens after launch. To reconnect, enter the queue output
directory in the editor and choose **Monitor**, or run

```sh
praxic-studio --monitor queues/first
```

The monitor refreshes while the queue is active. Select a job ID for
dependencies, resource requests, assigned devices, up to 64 KiB of
recent stdout or stderr, and saved results when available. Reservations
guide admission and cannot prevent a job from exceeding its memory
budget. **Events** lists attempts. For a shared run, the reservation
bars show this queue only.

- **Pause** stops new admissions. Active jobs can finish or time out.
- **Continue** permits admissions again, subject to resource limits.
- **Cancel queue** asks the runner to stop active and pending jobs.
  Closing a browser tab does not cancel a run.
- After completion, **Resume** in the launching view selects the previous
  directory and suggests a fresh output directory. In a separate session,
  reopen the plan, set **Resume from project directory** to the previous
  output, and choose a new destination. Keep the previous outputs intact.

A changed input detected before admission fails the job without charging
an attempt. The [resume rules](queue.md) explain what happens after a
change. For programmatic editing, see [QueueDraft](queue-authoring.md).
