# Save an experiment and revisit it

Try the [self-contained two-stage example](bindings.md#run-two-stages-and-check-a-reading-offline)
to run a plan and check a CSV reading with Python alone.

An experiment can start with a runnable plan or with a report from work
already done. A plan captures the computation before the first submission.
A [measurement table](science.md#connect-a-workflow) records which actual
runs supply a set of results. Both appear as **Experiment** in the project
catalog. Only a plan has `saved_plan=true`.

## Save a plan without launching a worker

Run the following from the repository root in a trusted checkout. This
uses the three stages from the [worked example](../examples/science/workflow.py).
The script, inputs, runtime identity and policy are recorded at this point.

```python
from pathlib import Path
from examples.science.workflow import stages
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science

project = Path("my-study")
g = Science(project, study="integration")
scope = "Composite midpoint rule on x² over [0,1] with 50 equal subintervals"
plan = g.plan(
    "Combine two sums of odd squares.",
    scope=scope,
    stages=stages(),
    cwd=Path("examples/science"),
    jobs=2,
    policy=Policy(reuse={"*": {"mode": "content"}}),
)
g.note("Use exact integers before dividing by 500000.", about=[plan.id])
print(plan.id)
```

Each [stage](engines.md) declares its executable and files. A source
in `step["inputs"]` can be an upstream `{"step": ..., "output": ...}`, an
artifact ID, or a file Result ID from the same scope. The last choice binds
the interpretation to a particular version of an external dataset or an
earlier output. Use it when withdrawal of that input must invalidate the
analysis. An artifact ID identifies bytes and provenance alone.

## Reopen and run

In a fresh Python process this is enough to find the plan, run it and extract
a Result. Catalog entries show roles and current support according to stored
records. Use [independent replay](science.md#verify-a-handoff) to check the
proof history.

```python
from praxic_evidence.science import Science

g = Science("my-study")
plans = [obj for obj in g.catalog()["objects"] if obj.get("saved_plan")]
plan = g.open_experiment(plans[0]["id"])
first = plan.run("n50")
reading = plan.result(first, node="combine", output="reading.json", metric="numerator")
file = plan.file(first, node="combine", output="reading.json", text="Raw sum")
print(g[reading]["value"], g.read_file(file))  # 166650 and the exact JSON
print(plan.report(first)["placement"])  # Job limit, peak overlap and coordinator CPUs
print(plan.history())
```

Here `jobs=2` lets the two sums overlap. Omitting `jobs` saves a
[CPU-aware limit](engines.md#set-a-job-limit) of up to four. A worker
waits only for its own dependencies. A more restrictive placement such as
`science configure PLAN_ID --cpus 0` can lower the saved limit. Use
`plan.configure(jobs=1)` for a serial run and give the derived plan a new
run name.

A plan's stage code and local data come from content-addressed blobs.
Both are restored and verified on launch. Changed local files have no
effect. To change the program, create a new plan from the edited directory.
Executable paths and their resolved targets and digests must match.
Required shared libraries, worker resources and probes still have to
be provided. An archive can be
inspected without these dependencies. Only execute plans whose code,
arguments and environment you trust.

Each name belongs to one submission within a study. The return value
of `run` identifies an actual successful **attempt** at that submission.
The project history reserves these names even when the launch directories
are absent. A moved project can still inspect an old attempt by ID. To run
in a different location, work on a copy and choose a new name. Repeating
the old name there raises `run_conflict` before a manager starts.
Reading a handoff keeps it unchanged. Writes restore temporary and lock
directories as needed.

- `plan.run("n50")` again recovers completed work. It does not create new
  scientific timings. `plan.history()` groups attempts and failures by
  submission. Empty attempt lists can indicate unfinished work.
- `plan.run("another")` applies the policy again. This example allows reuse.
  `plan.report(run)["nodes"]` gives the request, original producer, worker,
  execution and reuse decision for each stage.
- `plan.configure(jobs=1, policy=Policy())` returns a local plan using
  the same materials with fresh execution requested. Use a new run name.
  An unchanged local configuration keeps the same plan ID.

Plans from the [retired workflow managers](decisions.md#d17-run-new-file-graphs-with-the-praxic-scheduler) can still be opened.
Their history, reports and outputs retain the original scheduler identity.
Running an external plan directly raises `archived_engine` before restoring
sources or creating a submission. Call `local = plan.configure()` or use
`science configure PLAN_ID` to save a local copy. Review its original
inputs, CPU masks, policy and runtime requirements before using
`local.run("new-name")`. A copy that requires a particular allocation
still requires that allocation.

For a JSON output without `case_id`, `plan.result` uses the successful
manager-run ID. For an exact decimal, a nested array or a file containing
floating-point tokens, use `plan.file` followed by
[`g.measure`](science.md#read-a-decimal-from-an-existing-result).

Use `g.retract(plan.id, reason=...)` to withdraw this plan. The old runs
and files remain inspectable. Results selected through the plan lose
support. A checked deduction from them stays in history, and another
valid argument may still support the same statement. Replacing a plan
never silently redirects a proof to the replacement.

## Save a native pool

Use a [worker pool](pools.md) when a decision can add tasks or a run
needs several allocations. The same project client can save the recipe,
run it locally and reopen a result. From the repository root, try the
[cooling study](../examples/workflow/README.md).

```python
from pathlib import Path
from praxic_evidence import client as px

source = Path("examples/workflow").resolve()
project = px.open("my-study", study="temperature")
seed = px.Task("seed", {
    "name": "cool",
    "argv": ["/usr/bin/python3", "-B", "cool.py", "1"],
    "code": ["cool.py"],
    "files": ["state.json"],
    "outputs": ["next.json"],
    "conditions": {"stop_at": 8},
}, repeatable=True, expand=True)
plan = project.pool_plan(
    "Find the first reading at or below 8",
    scope="Cooling from 128 millikelvin above ambient",
    cwd=source, tasks=[seed], expand=source / "branches.py",
    classes=[px.WorkerClass("cpu", 1, 256)],
    allocation_limit=2, max_tasks=8,
    policy=px.Policy(reuse={"cool": {"mode": "content"}}),
)
print(plan.id, plan.preview().limits)

saved = px.open("my-study").get(plan.id)
run = saved.run("local-1")
print(run.report().counts)
print(run.file("seed", "next.json").read_bytes())
print(saved.history())
```

Saving captures the task definitions, decision program, class settings,
limits, policy, source files and runtime fingerprints. Declare extra source
paths under `sources` and extra absolute executables under `runtimes` when
a decision can introduce them. Passing a scoped `File` as a step input
retains its interpretation as a premise. Workers stage the underlying
artifact. Withdrawing the input or the plan affects the status of derived
results. Offline inspection checks each submission against its saved
recipe, including the decision digest and resources.

Each submission name selects one queue and one snapshot of reusable
evidence. The default local queue lives under `PROJECT/pools/`. If you pass
`directory=`, supply the same directory on resume. Local execution uses a
600-second launcher timeout by default. Change it with `timeout=` or
prepare a queue and manage workers separately. A published failed run
appears in history even though `run` raises an error. Each history entry
includes the queue directory and a `publications` mapping from run IDs to
statuses. Reopening a published result by ID needs no queue.

### Change execution settings

`saved.configure(...)` saves a derived plan and leaves the original
unchanged. Use a new run name for the derived plan. It accepts `policy=`,
`allocation_limit=` and `pool=`, a mapping of replacement settings:

```python
cluster = saved.configure(pool={
    "classes": [px.WorkerClass("cpu", 4, 8192, walltime=3600,
                               python="/sw/python/3.12/bin/python3",
                               account="lab")],
    "partitions": {"cpu": "compute"},
    "slurm_memory": "per_cpu",
    "slurm_mpi": "pmix",
    "sharing": None,
    "max_allocations": 20,
    "max_compute_seconds": 36000,
})
```

The accepted keys are `allocation_limit`, `classes`, `partitions`,
`slurm_memory`, `slurm_mpi`, `sharing`, `cache_slots`, `max_allocations`,
`max_compute_seconds`, `max_storage_bytes`, `max_tasks`, `max_attempts`,
`failure_mode`, `lease_seconds`, `idle_seconds` and `starvation_seconds`.
`classes` replaces the whole list, and each initial task must still fit one
class. `sharing=None` leaves shared computation. Use `cache_slots` to
[select imported cache entries](pools.md#reuse-and-failures) by content
key or `name:LABEL`. An empty list skips imported hits. The derived plan is
validated like a new recipe. The tasks, decision program, source files,
artifacts and runtime pins are copied unchanged. A change to `files`,
`sources`, `runtimes` or other frozen material is refused. Save a new plan
for those.

Local runs use the classes, limits and policy. They ignore partitions,
accounts, the Slurm memory mode and the MPI type.

From the command line, `science configure KEY --settings pool.json`
reads the same mapping. Use `--allocation-limit` for concurrent workers
and `--max-allocations` for the whole run. The flags
`--max-compute-seconds`, `--max-storage-bytes`, `--slurm-memory`,
`--partition CLASS=NAME` (repeatable, replaces the mapping), `--sharing DIR`
and `--no-sharing` set single keys. The JSON `configure` operation takes
`pool` as an object.

For Slurm, call `saved.prepare_pool("batch-1", directory=queue)` on the
evidence host. Start workers with [pool submit](pools.md#slurm).
`saved.open_pool("batch-1").status()` reads the existing queue.
`project.publish_pool(queue, partial=True)` imports a snapshot for early
analysis. Once the jobs settle, `project.publish_pool(queue)` imports
the final run. Both return a `Run`. Use `run.report()` to distinguish a
partial publication from a complete result. Reproduction on a copy
requires a complete successful run and checks the dynamic task and
output names before comparing bytes.

Reproduction runs local workers unless you ask for Slurm. Pass
`slurm={"directory": queue}` to `project.reproduce` or the JSON
`reproduce` operation. The project copy and its SQLite database stay on
the evidence host. Only `queue` must be on a filesystem shared with the
compute nodes. The copy runs every task fresh and does not join a
sharing directory. `slurm["pool"]` can change cluster settings of the
copy, such as `partitions` or `classes`. `timeout` bounds the wait for the
jobs, and `slurm["poll_seconds"]` sets the accounting interval (15 seconds
by default). See [reproduce a run](bindings.md#reproduce-a-run-on-a-scratch-copy).

`Science.pool_plan` accepts task objects and record IDs. Reopen it with
`Science.open_experiment`. The JSON API accepts the same task and class
objects as a pool JSON plan. See `praxic api --describe pool_plan`.
`prepare_pool` and `open_pool` take a plan ID as `root` and a submission
`name`. They return the submission ID, directory and saved status.
`publish_pool` accepts the directory. Use `launch`, `history`, `run_report`
and `run_file` as for a fixed graph.

## Command line

The same project can be reopened from the command line. In a shell,
set `key` to the plan ID from the catalog. Only `science run` below
executes the stored program.

```sh
python3 -m praxic_evidence --root my-study science catalog
python3 -m praxic_evidence --root my-study science status "$key"
python3 -m praxic_evidence --root my-study science history "$key"
python3 -m praxic_evidence --root my-study science run "$key" --run-id another
```

`science catalog --snapshot DIGEST` requires the precise record inventory
of a prior handoff. Runtime configuration and working files are read only
when requested by the program or worker. Keep the separately supplied
inventory digest with the conclusion ID.

For a pool, save a JSON recipe with `pool save`. The file's optional
`run_id` is ignored here. Assign names when launching or preparing.
Use the returned plan ID as `key` below.

```sh
praxic --root my-study --study temperature --json pool save examples/workflow/pool.json \
  --scope "Cooling from 128 millikelvin above ambient" --text "Cooling thresholds"
praxic --root my-study science run "$key" --run-id local-2
praxic --root my-study pool prepare-saved "$key" "$queue" --run-id batch-2
praxic --root my-study science history "$key"
```

The last submission is ready for manual or Slurm workers. Preparing it
does not start a job. Keep the queue outside `.praxic` and use a shared
path for cluster workers.
