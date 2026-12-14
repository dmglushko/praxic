# Compose researcher modules with JSON

[workflow.json](../examples/modules/workflow.json) expresses the same experiment as
[pipeline.py](../examples/modules/pipeline.py). It smooths a signal with two methods
at three window sizes, then scores every estimate against a clean series.

```sh
praxic workflow validate examples/modules/workflow.json
praxic workflow plan examples/modules --json
praxic workflow run examples/modules --out runs/smoothing
praxic workflow plan examples/modules --probe-cache
praxic review runs/smoothing --protocol examples/modules/workflow-review.json
```

The [review protocol](../examples/modules/workflow-review.json) compares the lowest
RMSE each method achieves subject to a maximum absolute error of 0.5. The window
size records progress in samples. The cost column here measures peak error.

## Version 1

A minimal workflow with one fixed setting looks like this. Save it alongside
the example's module directories and data.

```json
{
  "praxic_workflow": 1,
  "inputs": {"raw": {"path": "data/signal.csv", "type": "table/csv/series"}},
  "nodes": {
    "filter": {
      "module": "smooth",
      "inputs": {"signal": "inputs.raw"},
      "settings": {"window": 5}
    }
  },
  "artifacts": {"estimate": "filter.smoothed"}
}
```

Use the integer version 1 and at least one node. Select at least one artifact or
metric. Other sections can be omitted. Names match `[a-z][a-z0-9_]{0,63}`.
Duplicate keys, unknown fields and nonfinite numbers are errors. Paths are
relative to the JSON file and must stay inside its directory. A directory
argument selects its `workflow.json`.

| Field | Meaning |
| --- | --- |
| `inputs` | Each external file has a `path` and declared `type`. Praxic checks the file exists and trusts the declared type. |
| `nodes` | Each node specifies a `module` directory or manifest, plus optional `inputs` and `settings`. The node name becomes the stage name. The name `inputs` is reserved. |
| `nodes.*.inputs` | Map module input names to `inputs.name` or `node.output`. A multiple port also accepts a nonempty ordered list. Omit unused optional ports. |
| `nodes.*.settings` | Supply literal module settings or references such as `{"sweep": "window"}`. Omitted settings use module defaults. |
| `sweeps` | Map choice names to nonempty arrays of scalar options with distinct string labels. Every option must satisfy every setting that uses it. Each sweep must be used. |
| `labels` | Constant scalar columns for every branch, such as a dataset name. |
| `artifacts` | Map final artifact names to `node.output`. |
| `metrics` | Map scalar column names to `node.metric`. Selected metrics must be declared in the manifest and emitted as finite numbers in the module's info JSON. |
| `comparison` | Optional [paired comparison](#paired-comparison) over two connected paths. |

Every node runs in dependency order, including nodes with no selected output.
Cycles are errors. Types follow the [module](modules.md) rules. For example,
`table/csv/series` can feed `table/csv`, `table` or `file`.
Sweeps expand as a Cartesian product in declaration order. Reusing the same
sweep ties settings to the same choice. With no sweeps there is one branch.
Each branch returns its choices, labels, artifacts and metrics under distinct
names so saved rows work with the [review tools](review.md).

## Paired comparison

[Studio](workflow-studio.md#compare-or-replace-a-path) writes this
optional object. Older readers reject workflows that contain it. These
are the fields in the [solver example](../examples/imports).

```json
{
  "operation": "solve",
  "inputs": ["inputs.system"],
  "paths": [
    {"stages": ["jacobi"], "result": "jacobi.solution", "check": "check_a", "score": "score_a"},
    {"stages": ["relax"], "result": "relax.solution", "check": "check_b", "score": "score_b"}
  ],
  "port": "solution",
  "metric": "residual",
  "relation": "<=",
  "threshold": 0.000001
}
```

Each path has one result with matching type and contract. The two
disjoint stage sets must consume exactly the listed external references.
All selected stages must contribute to their result. Each checker
receives its result through `port`. The checker module, fixed settings
and other input bindings must match. Shared sources and reference data
must be upstream of both checks and independent of both paths.
Each `score` is a workflow metric alias for that checker's `metric`.

The saved report carries the rule. Use `--record-impact` to preserve the
matching [snapshot](impact.md) for Studio. Studio evaluates the recorded
finite number against `threshold` with `<=` or `>=` per branch. A failed
criterion is a scientific finding, distinct from an execution error.
No statistical ranking or timing equivalence follows from these checks.

## Planning and execution

Validation and the default plan read manifests and check files without running
module programs or opening a cache. The plan includes the order, typed edges,
resource requests, inputs, sweep values and branch count. It does not expand
the product. Use `--json` on any command for machine-readable output.

By default, `plan` and `run` look for `praxic.json` in the working directory.
If a different `praxic.json` sits beside the workflow, Praxic warns on stderr
and includes the warning in JSON under `warnings`. It leaves that file unread.
After reviewing the file, select it explicitly for both commands.

```sh
praxic workflow plan ../project --config ../project/praxic.json --json
praxic workflow run ../project --config ../project/praxic.json --out runs/first --json
```

`--config FILE` resolves from the working directory and takes precedence over
`PRAXIC_CONFIG`. The file must exist. `PRAXIC_NO_CONFIG=1` skips automatic
file loading, including `PRAXIC_CONFIG`, but still honors `--config`. These
explicit choices suppress the warning. Both JSON summaries show `profile`,
`preset`, `verify_hashes` and `settings_sha256`. Check `verify_hashes` to see
whether Praxic verifies cached bytes, since settings can override the
profile default.

An optional `plan --probe-cache` expands the branches through a dry run and
can initialize a cache directory. It supports Python modules only because
executable dependency inspection can invoke system tools. Downstream requests
whose inputs have yet to be computed count as provisional misses.

Run only trusted code. Use `--cache-dir DIR` for a specific cache on run or
probe, or `--cores N` to run branches locally in parallel. With
`--require-cached`, a run needs an existing cache and fails on a miss.
Praxic leaves a missing cache directory untouched.

Each module supplies its stage resources. Give each run
a new `--out` path. The CLI rejects existing files, directories (even empty
ones) and symlinks before running any stages. Keep the cache outside that
destination. The saved report includes JSON, CSV and bundled final artifacts.

```sh
praxic workflow run examples/modules --out runs/bounded --max-new-stage-executions 12 --json --summary-only
```

`--max-new-stage-executions N` overrides `launch.max_new_stage_executions`
in the configuration. If neither is set, the run is unlimited. The budget
is shared across all branches and cores. Each new stage request costs one
unit when it starts, including all its warmups and repeats. Cache hits and
work reused within the run are free. Use zero to permit only cached work.

The JSON summary reports `new_stage_executions` and
`max_new_stage_executions` (`null` when unlimited). By default it includes
scalar `rows`. Add `--summary-only` to omit them from stdout while keeping
the full saved report. When a new request would exceed the limit, the
command exits with code 1 and reports `status: "budget_exceeded"`, a
`message` naming the refused stage and both counts. No report is saved.
Completed stages may still be available in the cache for a later run.

```python
from praxic.workflow import load_workflow, plan_workflow, run_workflow, validate_workflow

assert not validate_workflow("examples/modules")
workflow = load_workflow("examples/modules")
print(plan_workflow(workflow)["branches"])  # 6
report = run_workflow(workflow, out="runs/smoothing-python")
for branch in report.branches:
    print(branch["window"], branch["method"], branch["rmse"])
```

`validate_workflow(path)` returns a list of diagnostics. `load_workflow(path)`
raises `WorkflowError` on invalid input. A loaded `Workflow` is also a callable
pipeline for `run_experiment`. Both `plan_workflow` and `run_workflow` accept
a path or loaded workflow and an optional `cache=Cache(...)`. The Python
runner returns an `ExperimentReport` and saves it only when given `out=`.

## Check before running

Use [Studio](workflow-studio.md) or [a Python draft](authoring.md) for
checked edits. `praxic workflow plan . --json` returns `settings_sha256`,
a digest of the effective Praxic settings. Pass it to `praxic workflow run`
with `--expect-settings DIGEST` to refuse a launch when those defaults
have changed. Keep explicit command options the same as well. Choose
`--record-impact` to [check workflow files](impact.md) at the start and
end of the run and retain a snapshot for later comparisons.
