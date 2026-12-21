# Local workflows

Use an ordered JSON plan when you know the steps in advance. Use Python
when a measurement determines the next command or when to stop. Both run
trusted programs sequentially on Linux and return artifact IDs.

For independent stages that can run in parallel, use a [file graph with a
job limit](engines.md#set-a-job-limit). The limit applies to graph submissions.
The `flow` commands and Python `Workflow` described here run one step at a time.
Use a [worker pool](pools.md) for concurrent dynamic branches and per-task
resources on one machine or across Slurm jobs.

## Run a plan

From the repository root with Python 3.11 or newer, try the
[two-step plan](../examples/workflow/plan.json).

```bash
project=$(mktemp -d)
evidence() { python3 -B -m praxic_evidence --root "$project" "$@"; }
evidence init
plan=examples/workflow/plan.json
evidence flow plan "$plan"
evidence flow run "$plan" --run-id fixed
evidence flow status fixed
evidence flow plan "$plan" --run-id fixed
evidence flow run "$plan" --run-id fixed
evidence flow run "$plan" --run-id repeat
```

`flow plan` and `flow status` launch nothing and write nothing. Check their
budget summaries before proceeding. On the first preview, the second step
is `deferred` because its input bytes are unknown. With `--run-id fixed`
the next preview checks for resumable requests. Without a run ID, planning
checks for reuse as a new run.

**Resume** by repeating `flow run` with the same study and run ID. A matching
step name returns the same request with `duplicate: true`, even with caching
off. Changing the source directory, limits, static plan or a recorded step
request (including input bytes or decision links) raises `step_conflict`.
Use a new run ID for changed work. In `repeat`, both steps make new requests
and reuse the original executions because the example opts into caching.

## Declare what crosses step boundaries

Give each step a unique `name` and an `argv` array starting with an absolute
executable path. Declare scripts in `code` and local data in `files`, relative
to the plan directory or Python's `cwd` argument. Map each staged `inputs`
path to an artifact ID or, in JSON, an earlier step's output.

```json
{"inputs": {"state.json": {"step": "first", "output": "next.json"}}}
```

Each launch gets a private working directory containing verified copies of
the declared files. Use distinct relative paths without symlinks or `..`.
The environment contains only `LC_ALL=C` and `PATH=/usr/bin:/bin`. Programs
still have the user's host permissions. Run only trusted code and record
external dependencies in `conditions` if they affect the result.
For cacheable steps, pass relative file arguments after the executable.
Absolute paths and parent traversal in those arguments are rejected, including
`--option=/path`. Script internals, system libraries and network reads remain
outside the key unless you declare their identity. When in doubt, keep caching off.

Praxic imposes no fixed count of files or arguments and no byte cap on
plans or command lines. Keep enough memory for plan parsing, file names and
request records. Linux checks argument and environment sizes at launch.
An oversized command gives `launch_failed` with `E2BIG` and the launch
host's limits. Pass large data or lists of paths through a staged file.

Declare large results as regular files in `outputs`. There is no fixed
per-file or combined byte limit on code, data, upstream inputs or declared
results. Allow disk space for staging and a temporary copy during capture.
Praxic also captures `stdout` and `stderr`, which can feed later steps.
Each stream has a 16 MiB limit. Allow temporary disk space for the retained
prefixes once they exceed 64 KiB per stream. A missing or invalid output or a stream
overflow turns an otherwise successful command into `output_error`.
Outputs stay in the store.
Pass a full artifact ID from the step result to `evidence read ARTIFACT_ID`
for verified raw bytes or `evidence --json read ARTIFACT_ID` for base64 in JSON.

## Choose the next step in Python

Run the [adaptive controller](../examples/workflow/adaptive.py) in the same shell.

```bash
python3 -B -m examples.workflow.adaptive "$project"
evidence --study cooling flow status adaptive
```

The controller opens `workflow.Workflow(store, study, run_id, cwd=directory,
max_steps=4, wall_seconds=30)`. Call `flow.step(name, argv, **options)` with
the same fields as a JSON step. Check for `status == "succeeded"` before
reading `step["outputs"]["next.json"]`. Measure that artifact, then pass
`inputs={"state.json": artifact}`, `about=[reading["id"]]` and a `reason`
explaining how the reading determined the next command.

Replay the controller with stable names and decision inputs to resume.
Status covers only submitted Python steps. Record the stopping decision
explicitly, as the example does with a note. Use `evidence science status ID`
to check the final statement, `evidence science trace ID` to follow its inputs
and `evidence science impact ARTIFACT_ID` to find downstream dependencies.

## Choose reuse per step

| `cache` | Behavior for a new request |
| --- | --- |
| `off` (default) | Execute without looking up or publishing a result. |
| `use` | Reuse a verified hit. On a miss, execute and publish on success. |
| `read_only` | Reuse a verified hit or refuse with `cache_miss` without launching. |
| `refresh` | Execute and append a successful replacement. Supply a nonempty `refresh_reason`. |

Within a study, the content key covers argv, executable path, target and
digest, fixed environment, conditions, code and input paths and bytes,
timeout, stream and file limits and declared outputs. Identical bytes under the same
paths can match across artifact IDs. A hit checks the producer's archived
code, inputs and output bytes,
records the original execution and creates no attempt or new timing.
Use a [comparison table](comparison-table.md) to select fresh timings.

**A cache name can return old bytes after inputs change.** Suppose the first
example step uses `"cache": "use", "cache_name": "baseline"` with 128 mK.
After changing the input to 256 mK, preview a new run. Content lookup alone
would miss. The named binding still gives 64 mK with `drift: ["inputs"]`.
A statement about those 64 mK may stand, but the new input was never processed.
Check `cache_drift` in `science status` for dependent statements. To recompute, use `refresh` with
the same name and explain the change. Earlier bindings remain traceable.
Lookup refuses incompatible output names, competing heads or unverifiable data.

## Recover interrupted work

A run defaults to 100 attempted launches (`max_steps`) and 3600 seconds of
cumulative command time (`wall_seconds`). Failed attempts count. Hits and
resumes cost no additional launch. The remaining time caps each command's
`timeout` (default 3600 seconds). Exhaustion refuses a launch with
`budget_exceeded`. A new run has its own budget.

Praxic commits an attempt before launch. The worker can outlive the
coordinator and saves its own outcome. The coordinator commits the step
receipt, artifact records and any new cache binding together. If this
last transaction is interrupted, the worker's outcome remains available.
Inspect `flow status RUN_ID` in the same study before acting.

| Status | Next action |
| --- | --- |
| `not_started` | A request exists without an attempt or cache hit. Repeat the run to submit it. |
| `pending` | Wait and inspect again. The worker may still finish. |
| `needs_resume` | Repeat the original run to publish the recorded outcome without relaunching that step. |
| `incomplete` | Resume the static plan to continue with unsubmitted steps if budget permits. |
| `unknown_outcome` | Stop and investigate possible side effects. Praxic cannot verify completion and never automatically resubmits the request. |
| Recorded failure or timeout | Inspect `error` and use `read STDERR_ID --diagnostic` for a captured log. Resume returns the recorded failure. Use a new run ID for a deliberate retry. |

This assumes an intact local store. A partial export can hide work. A worker
killed forcibly may leave a temporary directory, and a program can start
other processes that outlive it. Check the host before retrying uncertain work.
