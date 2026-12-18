# Save an experiment and revisit it

An experiment can start with a runnable plan or with a report from work
already done. A plan captures the computation before the first submission.
A [measurement table](science.md#connect-a-workflow) records which actual
runs supply a set of results. Both appear as **Experiment** in the project
catalog. Only a plan has `saved_plan=true`.

New plans use [Snakemake](engines.md). Set `PRAXIC_MANAGER_PYTHON` before running them.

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
print(plan.report(first)["placement"])  # Job limits and coordinator CPUs
print(plan.history())
```

Here `jobs=2` requests up to two slots. Omitting `jobs` saves a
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
Reading a handoff keeps it unchanged. The first write to a copy restores
the temporary and lock directories automatically.

- `plan.run("n50")` again recovers completed work. It does not create new
  scientific timings. `plan.history()` groups attempts and failures by
  submission. Empty attempt lists can indicate unfinished work.
- `plan.run("another")` applies the policy again. This example allows reuse.
  `plan.report(run)["nodes"]` gives the request, original producer, worker,
  execution and reuse decision for each stage.
- `plan.configure(engine="snakemake", jobs=1, policy=Policy())` returns a plan using
  the same materials with fresh execution requested. Use a new run name.
  An unchanged configuration keeps the same plan ID.

Plans from the [manager comparison](evaluation.md) can still be opened.
Their history, reports and outputs retain the original scheduler identity.
Running a plan whose adapter is absent raises `archived_engine` before restoring
sources or creating a submission. Call `derived = plan.configure(engine="snakemake")` or use
`science configure PLAN_ID --engine snakemake` to save a copy. Review its original
inputs, CPU masks, policy and runtime requirements before using
`derived.run("new-name")`. A copy that requires a particular allocation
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
