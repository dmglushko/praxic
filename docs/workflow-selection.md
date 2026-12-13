# Inspect sweep points

Use `--select` once per axis to hold it at one choice. Other axes still
vary. In the smoothing example, the first command plans three median windows.
The next two commands inspect one of those windows and reuse its cached stages
in a fresh output directory.

```sh
praxic workflow plan examples/modules --select method=median --probe-cache --json
praxic workflow run examples/modules --select method=median --select window=5 \
  --record-impact --out inspection
praxic workflow run examples/modules --select method=median --select window=5 \
  --max-new-stage-executions 0 --out warm
```

For a new generic starter, inspect both methods at step 5.

```sh
praxic new sensor
cd sensor
praxic workflow plan . --select step=5
praxic workflow run . --select step=5 --out step-five
```

The Python functions accept the same selection as a mapping of strings.

```python
from praxic import plan_workflow, run_workflow

point = {"method": "median", "window": "5"}
plan = plan_workflow("examples/modules", select=point)
assert (plan["branches"], plan["total_branches"]) == (1, 6)
report = run_workflow("examples/modules", select=point, out="point")
assert report.branches[0].index == 3
```

Labels are exact, case-sensitive strings produced by `str(value)`, including
`"True"` and `"False"` for booleans. Use `"5"` for the integer 5. The module
still receives an integer. Repeated axes, unknown axes and missing choices
fail before the workflow opens a cache or creates the output directory.
Omit selection or pass `None` or `{}` for the usual full plan and run.

## Run against a reviewed snapshot

Create an [impact snapshot](impact.md) and review it before launching.
Use its top-level `id` (64 lowercase hexadecimal characters). You can also
reuse the `snapshot_id` from a stable `workflow run --record-impact --json`
or the `id` in its saved `workflow-snapshot.json`.

```sh
praxic impact snapshot examples/modules --out reviewed.json --json
praxic workflow plan examples/modules --select window=5 --json
# Set SNAPSHOT_ID from the reviewed snapshot and SETTINGS_SHA256 from the plan.
praxic workflow run examples/modules --select window=5 --out checked \
  --expect-snapshot "$SNAPSHOT_ID" --expect-settings "$SETTINGS_SHA256"
```

```python
import json
from pathlib import Path
from praxic import run_workflow

reviewed = json.loads(Path("reviewed.json").read_text())
report = run_workflow("examples/modules", expected_snapshot=reviewed["id"],
                      select={"window": "5"}, out="checked-python")
```

The guard checks the whole workflow, including sweep order, module manifests,
entry points, declared helpers and external input contents. Moving the project
intact preserves its ID. Selection and effective settings are separate from
the snapshot. An invalid or mismatched ID stops the run before Praxic creates
a cache, output directory or logs, or executes researcher code. In Python,
pass `cache_dir` to defer opening a custom cache until after this check.

Guarded runs imply `--record-impact`. Praxic checks again after execution and
saves the snapshot for a stable run. These checks do not freeze files atomically.
A change reversed between checks can go unnoticed. Keep the files stable and
review undeclared dependencies and the runtime environment separately.

## Reading the result

A selected plan retains all original `sweeps` and adds `selection` and
`total_branches`. Its `branches` counts matching points before the configured
`execution.max_branches` limit. A cache probe and a run apply that limit
after selection. Their branch counts reflect the points actually probed or
run. Static planning uses sweep sizes. For selected or limited local workflows,
probing and execution [derive original branch indices](workflow-paths.md)
directly from the ordered axes. Only matching points can start stages.

Pass the plan's `settings_sha256` to `run --expect-settings` to catch changes
in effective settings. Repeat the same selection on the run command. The
settings hash does not bind the choice labels. With caching enabled, a warm
run can succeed with zero new stage executions. With `cache.mode` set to
`off`, budget for fresh executions.

| CLI outcome | JSON status | Exit code |
| --- | --- | --- |
| Successful plan | Plan object without a status field | 0 |
| Successful selected or branch-limited run | `partial` | 0 |
| Successful unrestricted run | `ok` | 0 |
| Stage budget refused | `budget_exceeded` | 1 |
| Report with failed branches or detected input drift | `failed` or `changed` | 1 |
| Invalid selection, settings mismatch or rejected snapshot | `error` | 2 |

Run JSON uses the same string mapping as the plan. Saved `report.json`
uses the driver's list format, for example `"selection": {"window": ["5"]}`.
Even a selection covering every branch remains partial. You can inspect
artifacts and record a workflow snapshot, but review, verification and
measurement audit cannot certify a complete study from that report.
Run again without selection or a branch limit to collect the full study.
