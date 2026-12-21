# Run experiments on one machine

This page covers saved plans, step-by-step workflows, policies and comparisons.
Read the [guide](agents.md#run-an-experiment) first for stages, inputs and a
complete example.

| Use | When |
| --- | --- |
| A saved plan (`p.plan`) | You know the steps. Independent stages run in parallel. |
| A [step loop](#choose-each-step-from-the-last-result) | Each result decides the next command. Runs one step at a time. |
| A [worker pool](pools.md) | Tasks appear during the run, need different resources or run on Slurm. |

If another tool already schedules and recovers a calculation well, record it as
one stage. Split it into stages when you want to reuse, rerun or time the parts
separately.

## Save and launch a plan

Run this from a checkout. The three [example stages](../examples/science/workflow.py)
compute two partial sums and combine them.

```python
from pathlib import Path
from examples.science.workflow import stages
from praxic_evidence import client as px

p = px.open("my-study", study="integration")
plan = p.plan("Combine two sums of odd squares", scope="50 panels", stages=stages(),
              cwd=Path("examples/science"), jobs=2,
              policy=px.Policy(reuse={"*": {"mode": "content"}}))
print(plan.preview().blockers)
run = plan.run("first")
output = run.file("combine", "reading.json")
data = p.select(output, case="n50", fields={"q": px.decimal("/numerator", unit="count")})
print(data["q"].value)  # 166650
```

Saving stores the code, local inputs, settings and executable digests. Later
changes to your files do not affect the plan, so save a new one to change the
program. Shared libraries and the executables themselves must still exist when
you run it.

Reopen a plan anywhere with `p.get(plan_id)`. `p.find(kind="experiment_plan")`
lists them.

- **The same run name** resumes or returns the submission. Changing the plan
  under a used name is a conflict.
- **A new run name** asks again and applies the reuse policy again.
- `plan.configure(jobs=1, policy=...)` saves a derived plan. Give it a new run
  name.
- `plan.history()` lists submissions, failures and logs.
- `p.retract(plan, reason=...)` withdraws a plan. Results taken through it lose
  support, and old runs stay readable.

On the command line use `launch PLAN --name NAME`, `science history PLAN` and
`science configure PLAN --jobs 4`.

### Stage fields

| Field in the step | Meaning |
| --- | --- |
| `name` | Name used by policies. Several stages can share it. |
| `argv` | Command, starting with an absolute executable path |
| `code`, `files` | Files below `cwd`, copied into the private directory |
| `inputs` | Local path to a [File, an artifact](#file-and-artifact-inputs) or `{"step": ..., "output": ...}` |
| `outputs` | Files the command must create |
| `conditions` | JSON facts that affect the result but Praxic cannot see |
| `timeout` | Seconds for the command |

A command starts with only `LC_ALL=C` and `PATH=/usr/bin:/bin`. Set anything
else, such as thread counts or library paths, in `argv` or a launcher script, so
that it becomes part of the record. Use relative paths without symlinks or `..`.

Declared files have no size limit, but allow disk space for staging and capture.
`stdout` and `stderr` are captured up to 16 MiB each. Overflow, or a missing
output, turns a successful command into `output_error`. Pass very long argument
lists through a file, because Linux limits them.

### File and artifact inputs

Pass a File handle when the meaning of the data matters. Withdrawing that File
then blocks the plan. An artifact ID supplies only bytes, so withdrawing a File
that describes them has no effect, and `preview` shows it as
`"scoped": false`. A discredit blocks both.

### Job limit and failures

`jobs` limits the stage commands running at once. By default it is the smallest
of four, the number of stages and the CPUs allowed, and lower when CPU masks
overlap or a GPU is shared. Each stage may still start its own threads or MPI
ranks.

After a failure no new stages start, and running ones finish. A recorded failure
needs a new run name to try again. If the launcher died, repeat the same name
once its workers have finished. It recovers their results without running them
twice.

## Choose each step from the last result

`Workflow` runs one step at a time from ordinary Python. It uses the lower-level
store, because the project client has no equivalent yet.

```python
from pathlib import Path
from praxic_evidence.store import Store
from praxic_evidence.workflow import Workflow

store = Store("my-study")
flow = Workflow(store, "cooling", "adaptive", cwd=Path("examples/workflow"),
                max_steps=4, wall_seconds=30)
step = flow.step("level-1", ["/usr/bin/python3", "-B", "cool.py", "1"],
                 code=["cool.py"], files=["state.json"], outputs=["next.json"])
print(step["status"], step["outputs"]["next.json"])
```

Check that `status` is `succeeded`, read the output, then pass it on with
`inputs={"state.json": artifact}`. Add `about=[reading_id]` and `reason=...` to
record why you chose the step. The [complete example](../examples/workflow/adaptive.py)
does this and notes why it stopped.

Run the same script with the same run ID to resume. Changed step names, inputs or
limits raise `step_conflict`. Defaults are 100 launches and 3,600 seconds of
command time, and failures count towards both.

A fixed sequence can be a JSON file instead, such as
[plan.json](../examples/workflow/plan.json):

```sh
praxic --root my-study flow plan examples/workflow/plan.json
praxic --root my-study flow run examples/workflow/plan.json --run-id fixed
praxic --root my-study flow status fixed
```

Only `flow run` starts anything.

| Status | What to do |
| --- | --- |
| `not_started`, `incomplete`, `needs_resume` | Repeat the run with the same ID |
| `pending` | Wait and look again |
| `unknown_outcome` | Investigate. Praxic never repeats it for you. |
| Failed or timed out | Read the log, then use a new run ID |

Each step sets its own `cache`: `off` (default), `use`, `read_only` or `refresh`,
which needs a `refresh_reason`. A `cache_name` makes the result available by
name. See [named results](pools.md#named-results) for the risk.

## Placement, observations and reuse

A policy answers four separate questions.

```python
policy = px.Policy(
    placement={"cpus": [0, 1], "nodes": {"left": [0], "right": [1]}},
    record=["cpu_model", "architecture", "affinity", "libraries"],
    reuse={"*": {"mode": "content"}, "combine": {"mode": "fresh"}},
    comparison={"match": ["architecture"], "fresh": True, "repetitions": 2},
)
```

| Section | Question | Keys refer to |
| --- | --- | --- |
| `placement` | On which CPUs may it run? | Stage IDs |
| `record` | What should each worker observe? | Observer names |
| `reuse` | When does an old result answer a new request? | Step names, with `*` for the rest |
| `comparison` | Which runs may be compared? | Recorded facts |

A policy is saved with each submission. `Policy.load(path)` and `.save(path)` use
JSON, where `"version": 1` is required. `policy.override(reuse=...)` replaces
whole sections. See the [example profiles](../examples/policies).

**Placement.** Masks must lie inside the CPUs you were given. A mask does not
reserve a CPU or stop other programs from using it. `cuda_device` selects a GPU,
and `slurm` requires a matching allocation.

**Recording.** The defaults are `cpu_model`, `affinity`, `architecture` and
`libraries`. Others are `hostname`, [`hwloc`](instruments/hwloc.md),
[`spack`](instruments/spack.md), [`cuda`](instruments/cuda.md) and `slurm`.
Libraries and Spack need paths on the stage:

```python
px.Stage("solve", step, probes={"libraries": {"libblas.so.3": "/usr/lib/libblas.so.3"}})
```

A digest shows which file was there, not that the program used it.

**Reuse.** Without a rule, a step runs fresh.

| Mode | Behavior |
| --- | --- |
| `fresh` | Always runs |
| `content` | Reuses a verified result with the same key, otherwise runs |
| `read_only` | Reuses, or fails without running |

The key covers the command, executable, code, inputs, outputs, environment,
limits, conditions and the identity of upstream computations. Set
`"upstream": "bytes"` to compare only the input bytes. To require more, list
facts in `match`, for example `["libraries.libblas.so.3"]`. If such a fact is
missing, the step is not reused. A misspelled step name is not reported, so check
your rules, especially with `*`.

## Inspect a run

```python
report = run.report()
print(report.placement)
node = report.nodes["combine"]
print(node.fresh, node.cached, node.execution, node.facts)
```

`facts` describes the worker that produced the output. `allocation` describes the
one that asked for it, which can differ after reuse. `placement.peak_jobs` is the
largest number of stage commands that overlapped, including their staging. `run.outputs()` lists
output files, and `output.provenance()` explains one of them.

`run.launch` has the [outcome and fresh timings](agents.md#launch-outcomes).

## Compare repeated runs

`Policy.compare` tells you whether runs may be compared. It never says that one
is faster or correct.

```python
second = plan.run("second")
rule = px.Policy(comparison={"match": ["architecture"], "fresh": True, "repetitions": 2})
decision = rule.compare([r.report().nodes["combine"] for r in (run, second)])
print(decision["eligible"], decision["reasons"])
```

Here the second run reuses the first result, so the answer is `False`. Run the
step `fresh` to get a real repetition.

- `match` fields must be known and equal.
- `vary` fields must differ, and each combination needs `repetitions` distinct
  executions.
- A reused result never counts as a repetition, and one execution counts once.
- The rule cannot tell that you forgot a whole combination.

To keep the decision and timings as evidence for a proof, use
`Science.compare_runs` from `praxic_evidence.science`, which the project client
does not wrap yet:

```python
from praxic_evidence.science import Science

table = Science("my-study", study="integration").compare_runs(
    [run.id, second.id], node="combine", policy=rule,
    text="Compare combine commands", scope="50 panels")
print(p.get(table).manifest().provenance.decision.eligible)
```

Select its rows with `px.metric`: the case `comparison` has `eligible` and
`executions`, and each run ID with a fresh execution has `elapsed_ns`. This table
can match many more fields than the reports, such as `argv`, `inputs_digest`,
`code_digest`, `executable_digest`, `conditions.NAME`, `manager` and
`placement.cpus`.

For timings, run with `jobs=1` or on separate cores. Matching CPU masks do not
prove that nothing else used the CPU.

## Reproduce a run

```python
copy = p.reproduce(run, "scratch", snapshot=p.snapshot(), name="repeat",
                   selections=[data])
print(copy.identical)
```

This checks the original, copies the whole project to a new directory outside
`.praxic`, runs every stage fresh there and compares output digests and selected
values. The original is unchanged. The run needs a saved plan, and the same
executables and libraries must be available. Two readings in one selection cannot
share a case and metric. For Slurm see [worker pools](pools.md#reproduce-on-slurm).
