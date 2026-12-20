# Slurm options, class limits and cancellation

This page extends the Slurm section of the [pool guide](pools.md). It covers
per-class request options, per-class concurrency limits, how Praxic confirms
job states and how it cancels the jobs it submitted. Unless noted otherwise,
the code lives in `praxic_evidence/pool/slurm.py`.

## Coordinate launchers

Use one host for all local and Slurm launchers, accounting updates,
reconciliation and cancellation for a queue. The shared filesystem must
honor Linux `flock` between processes on that host. Workers on other hosts
use the journal and read the ledger without taking those locks.

A local launcher holds an exclusive lock on `.supplier.lock` until its
subprocesses exit. This covers the gap between starting a process and
seeing its first journal entry. A Slurm submitter takes the shared side
during a submission round. A conflict returns `pool_busy`. The separate
`slurm/submit.lock` serializes changes to `slurm/jobs.json`. Local execution
can proceed without creating a Slurm ledger, and leaves accounting,
cancellation and reconciliation available. The ledger digest binds the
job list to the submission ID, which already pins the full plan.

The CLI follow operation and saved-experiment reproduction use the same
poll loop. A running controller reuses one journal reader through recovery,
planning and subsequent polls. A fresh invocation reads the journal again.
A reproduction deadline stops new polls and submissions, including later
jobs in a batch. It leaves jobs already submitted in place. A scheduler
command already in progress may take longer than the remaining time.

## Per-class request options

A `WorkerClass` can carry options that only the Slurm submitter uses. Local
workers ignore them.

| Field | sbatch argument | Accepted values |
| --- | --- | --- |
| `account` | `--account=NAME` | letters, digits, `_ . + -`, starting with a letter or digit, up to 128 characters |
| `qos` | `--qos=NAME` | same as `account` |
| `gpu_type` | `--gpus=TYPE:COUNT` instead of `--gpus=COUNT` | same as `account`, and only when `gpu` is positive |
| `gpus_per_task` | `--gpus-per-task=TYPE:COUNT` or `--gpus-per-task=COUNT` | boolean, requires GPUs when enabled |
| `constraint` | `--constraint=EXPR` | node features joined by `& \| , : *` with brackets or parentheses, no spaces, up to 1024 characters |
| `exclusive_node` | `--exclusive` | `true` or `false` |

```python
WorkerClass(
    "gpu", cores=8, memory=65536, gpu=2, walltime=3600,
    account="proj-42", qos="high", gpu_type="a100",
    constraint="ib&(intel|amd)", exclusive_node=True,
)
```

In a CLI plan, use the same keys inside a class row. Pool configuration
checks them with `slurm.check_class`. Each value is passed to sbatch as one
argument, so the shell never sees it. The checks still reject whitespace,
leading dashes and other characters sbatch could misread. A `gpu_type`
without GPUs is rejected. Partitions stay in the pool-level `partitions`
mapping.

The ledger records both command lines and their digest. The version 1 launch
contract checks the worker interpreter, class and queue plus the allocation
options against the frozen manifest. It rejects duplicate or unexpected
resource options. Argument ordering, log paths, advance warning timing and
the bootstrap source can evolve without invalidating older receipts. Offline
inspection never runs a saved command.

`exclusive_node` only changes the request. The worker still schedules tasks
within the class CPUs, memory and GPUs.

DelftBlue's V100 partition accepted `gpu_type="tesla_v100s"` with
`gpus_per_task=True`.

## Worker Python

Set `WorkerClass(..., python="/shared/venvs/compute/bin/python")` or
the class's JSON `python` field to an absolute path on the compute nodes.
Slurm and the local launcher use it to start Praxic. With no override
they use the submitter's interpreter. Start a manual worker with the
configured path too. The worker checks `sys.executable` against that
exact path at admission and replay checks the recorded path. Point it
at a Python interpreter. A shell wrapper that starts a differently named
interpreter will fail admission. Command executables in `argv` stay unchanged.

By default the batch script imports Praxic from the submitter's package
directory. That directory must be shared at the same absolute path. For a
login-only checkout, install the same Praxic version in the class environment
on each compute node and use `WorkerClass(..., python="/opt/worker/bin/python",
installed=True)` or `"installed": true` in JSON. Slurm runs that Python with
`-I -B -m praxic_evidence`. The job and multi-node ranks use those installed
modules. There is no implicit fallback to another checkout. This setting
only affects Slurm launches.

Choose a build compatible with every node in the class. In the first
DelftBlue V100 trial a CPU-specific login Python stopped with an illegal
instruction before the worker could join. The generic x86-64-v3 build
ran on both hosts.

## Class limits

`WorkerClass.max_concurrent` caps simultaneous allocations of one class.
The planner checks class limits and the remaining lifetime budget before
choosing launches. If one class is full, the planner can spend the last
allocation on another class with ready work.

* Queued and unconfirmed jobs, active workers and draining workers hold
  class seats. This includes manually started workers and workers too
  close to their walltime to count on for future work.
* A worker that exited still holds its class seat until accounting confirms
  that its job ended. Its job counts once against `max_allocations`.
* A manually started worker that matches no open submission is refused with
  `pool_busy` when queued jobs and live workers already fill its class. A
  worker started by a tracked job is admitted, because its seat was counted
  when the job was submitted.

When `pool.status()["stopped"]` is true, the planner, local launcher and
Slurm submitter stop requesting workers. This can happen before
`complete` becomes true, for example when a command fails under
`fail_fast` and another command is still finishing.

## Confirming job states

Praxic only frees a seat after a terminal state with a valid exit code for
the exact job it submitted. Queries go in this order:

1. `sacct` for all outstanding jobs. A malformed row or a repeated job ID
   keeps every seat, and Praxic asks no other tool, because the extra row
   could be a second record of a job it would otherwise release. A row with
   the right name and the wrong ID keeps that job's seat, and the controller
   is not asked about it.
2. If `sacct` failed, or returned no row for a known job ID (for example
   accounting lag or a disabled database), Praxic asks the controller:
   * `squeue --states=all --jobs=...` in one call. A row counts only if the
     ID, unique job name and numeric user ID all match and the state is not
     terminal. squeue reports no exit code, so it can confirm that a job is
     still pending or running but never frees a seat. Jobs submitted to a
     named cluster skip this step.
   * `scontrol --json show job ID`, with the checks described in the pool
     guide.
   * If the JSON form is unavailable (an older Slurm or one built without a
     JSON data parser), `scontrol --oneliner show job ID`. The line must
     contain `JobId`, `JobName`, `UserId`, `JobState` and `ExitCode` exactly
     once. A repeated key, for example inside a comment, rejects the reply.
     When the submission recorded a cluster, the plain query passes
     `--clusters=NAME`, because the plain output does not name the cluster.
3. Anything else leaves the job unconfirmed and its seat held.

A missing tool only raises `slurm_accounting` when `sacct` itself failed and
`scontrol` cannot run. If `sacct` works but misses a row, missing controller
tools just leave the job unconfirmed. A job whose ID was lost is never looked
up through the controller. Use `pool reconcile` for it, as before.

Each job records `observed_by` (`sacct`, `squeue` or `scontrol`). A live state
seen by squeue has `exit_code: null`. Verification still requires every
closed job to have a terminal state observed by `sacct` or `scontrol`.

The commands run with `SCANCEL_*`, `SQUEUE_*` and `SLURM_CLUSTERS` removed
from the environment. Those variables could add filters or prompts, or
redirect a query to another cluster.

## Cancellation

Use `pool.cancel(reason="Study stopped")` or the [CLI](pools.md#study-budgets-and-cancellation).
This first stops new claims in the journal and then calls
`slurm.cancel(pool, force=False)` to withdraw the jobs Praxic submitted.
The Slurm operation takes the submission lock itself. When the ledger has
no open job, it returns without taking the lock.

It refreshes job states first (a failed refresh does not stop it), then
sends these requests for every open job with a known ID:

| Observed state | Default | `force=True` |
| --- | --- | --- |
| started (`RUNNING`, `CONFIGURING`, `COMPLETING`, `SUSPENDED` and similar) | signal | cancel |
| anything else, including an unconfirmed `SUBMITTED` | withdraw, then signal | cancel |

* **withdraw**: `scancel --state=PENDING`. Slurm cancels the job only if it
  is still pending.
* **signal**: `scancel --state=RUNNING --batch --signal=USR1`. The batch step
  is the worker itself, which drains on `USR1`, finishes or hands back its
  current work, and exits. A pending job that starts between the query and
  the request gets this signal from the second request.
* **cancel**: plain `scancel`. Slurm terminates the job and its tasks. Work
  in progress may end as an unknown outcome.

Every request also passes `--name=JOB_NAME --user=UID` and, when recorded,
`--clusters=NAME`. Scancel applies these filters together with the job ID,
so a reused or wrong ID cannot reach another job.

The ledger keeps the history. Each request is appended to the job's
`cancellations` list and saved before scancel runs:

```json
{"at": 1766246400000000000, "action": "withdraw", "observed": "PENDING", "exit": 0}
```

`exit` is missing if the command could not run or the submitter stopped
first. `error` keeps the first 2 KiB of a failure. A failed request is
retried by calling `cancel` again. Verification checks that every entry is
well formed, belongs to a job with an ID, is not older than the
submission and appears in time order.

A request never frees a seat by itself. The job stays outstanding until
`sacct` or `scontrol` confirms a terminal state, for example through
`pool sync`. A job whose ID was lost receives no request and is listed under
`unresolved`. It stays `UNKNOWN` until an investigated `pool reconcile`.

The result is the accounting report plus `requested` (names that received
requests) and `unresolved`. The report has a `cancelled` list: jobs that
ended `CANCELLED` after a Praxic request. These are not counted as failures
unless their workers failed. A `CANCELLED` job without a recorded request was
cancelled by someone else and still counts as failed. A withdrawn job that
never ran also appears in `zero_work`.

## Assumptions to check on a new site

In a DelftBlue trial both controller queries identified a running job.
Slurm accepted a filtered `USR1` request, the active command finished,
the next task stayed cancelled and the batch job ended with exit code
zero. The tests in `tests/test_slurm_control.py` also exercise missing
rows, malformed records and races with pending jobs. On another site
check the following behaviors before relying on them.

* `scancel` applies `--name`, `--user` and `--state` as filters on the given
  job ID.
* `squeue --format=%i|%j|%T|%U` prints the full job name without a width.
* `scontrol --oneliner show job` keeps the `Key=Value` keys used above.
