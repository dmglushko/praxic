# Run a file graph locally

The [midpoint example](../examples/science/workflow.py) has two workers
compute partial sums. A third combines them. A named result from that file
becomes a premise of a Lean proof. Start with [the walkthrough](science.md#start-with-a-computed-result),
then [save a plan](experiments.md), [choose a policy](policies.md) or
[compare recorded runs](comparison-table.md).

Praxic schedules the graph on one Linux host. The version 1 runner starts
one command at a time in dependency order. A worker runs the scientific
program with a small fixed environment and a private staging directory.
Only submit trusted code. Logs and archives may include arguments and paths.

For an existing, self-contained computation you can record a larger unit
of work. The [Poisson sweep](../examples/engines/grouped.py)
captures four meshes and the native analysis in a single step. This makes
sense when the inner scheduler already handles recovery and file dependencies.
Keep individual stages visible to Praxic if users need to recompute just
one branch, set a per-stage reuse policy or compare individual solver times.

## Compare this graph with Snakemake

Install the [Snakemake adapter environment](engines/snakemake.md). Keep the
science project and the worker interpreter unchanged. Given an existing
local experiment `plan`, use a distinct name for this submission.

```python
comparison = plan.configure(engine="snakemake")
run_id = comparison.run("compare-snakemake", python="/path/to/adapter/venv/bin/python")
report = comparison.report(run_id)
```

The same options are available through `science configure PLAN_ID --engine snakemake`
and `science run NEW_PLAN_ID --run-id compare-snakemake --python /path/to/adapter/venv/bin/python`.
New plans default to Praxic. Other archived schedulers remain available for inspection.

## Declare a file graph

From the Praxic checkout, this runs the example calculation without needing
Lean. The [stage list](../examples/science/workflow.py) describes an
executable, code, inputs and outputs for each node. A reference such as
`{"step": "left", "output": "part"}` makes an edge. A node ID identifies the
node across runs. Its step name selects the reuse policy.

```python
import os
import tempfile
from pathlib import Path
from examples.science.workflow import HERE, stages
from praxic_evidence.dispatch import inspect_run, prepare
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science
from praxic_evidence.store import Store

store = Store(Path(tempfile.mkdtemp()))
store.init()
cpus = sorted(os.sched_getaffinity(0))[:2]
policy = Policy(
    placement={"cpus": cpus, "nodes": {"left": cpus[:1], "right": cpus[-1:]}},
    record=["cpu_model", "architecture", "affinity"],
    reuse={"*": {"mode": "content"}},
    comparison={"match": ["cpu_model", "affinity"], "fresh": True, "repetitions": 3},
)
submission = prepare(store, "midpoints", "first", stages(), cwd=HERE, policy=policy, jobs=2)
run = submission.run()
saved = inspect_run(store, run["id"])
science = Science(store)
experiment = science.from_runs([saved["id"]], node="combine", output="reading.json",
                               text="Two partial sums", scope="50 panels")
value = science.result(experiment, "n50", "numerator")
print(science[value]["value"], science.trace(value)["snapshot"])
```

The printed integer is 166650. In version 1, the requested limit of two
is recorded separately from the one effective slot. A
`Science.from_runs` projection takes one JSON object with a distinct
`case_id` per run. `Science.from_table` accepts a validated multi-run
table. Both retain links through the request, worker and original artifacts.

## Decide what matters

| Setting | Scientific question | Behavior |
| --- | --- | --- |
| `placement` | Where may it run? | Apply a Linux CPU mask in the worker. Per-node masks must be subsets of the declared graph mask. The worker refuses to expand its inherited allocation. |
| `record` | Which observations should survive? | Choose from `cpu_model`, `affinity`, `architecture`, `hostname`, `libraries`, `hwloc` and `spack`. A requested instrument must be available. |
| `reuse` | Which prior result can answer a new request? | Select `fresh`, `content` or `read_only` by step name. Unspecified steps run fresh. Code, inputs, executable, arguments and declared conditions contribute to the key. |
| `comparison` | Which results can support this comparison? | Require matching fields, declare factors that must vary and require distinct executions per group. Call `policy.compare(samples)` explicitly. |

An accuracy study might reuse a solve across cores while requiring
`"match": ["libraries.libblas.so.3", "libraries.liblapack.so.3"]`. Recording
another library alone does not add it to that match list. In a stage's
`probes` supply `{"libraries": {"libblas.so.3": "/absolute/path/to/library"}}`
and the other desired mappings. Add `"spack": [manifest_path, solver_path]`
as two absolute strings for a [Spack binding](instruments/spack.md). Paths
are resolved on the worker. Absent or empty required observations disable
content reuse and cause a read-only request to fail.

By default, the identities of upstream computations also contribute to
a node's cache key. Select `"upstream": "bytes"` for a step that cares
only about the supplied bytes. A new run ID asks these questions again.
Resubmitting the identical graph under its original ID recovers that run,
including an interrupted coordinator's committed outcome. Changing the graph
under an existing ID is an error. Never count either recovery or a cache hit
as an independent timing. A failed submission can leave workers running.
Inspect outstanding outcomes before starting unrelated retries.

A sample for `Policy.compare` contains `execution`, `fresh` and a `facts`
mapping. With `vary=["affinity"]`, omit affinity from `match`. The policy
requires different observed values and enough independent executions per
observed group. It cannot infer missing experimental groups. For Poisson,
[the timing bridge](../praxic_evidence/performance.py) rebuilds samples from
their requests and measured solver files and gives [ReFrame](instruments/reframe.md)
the same match fields. The [Adiak](instruments/adiak.md) exit hook runs
inside the process timer. [hwloc](instruments/hwloc.md) and Spack checks run
before it. The comparison therefore identifies the actual probe, timer,
configuration, problem and relevant environment.

## Inspect the evidence

`inspect_run(store, id)` reopens every request, producer, claim on an
attempt, input link, reuse decision and output. It does not launch a
process. `fresh` excludes cache hits and repeated receipts. `allocation`
describes the requesting worker, while `facts` belongs to the original
producer. Each scheduling attempt gets a separate directory.

The [receipt checks](../praxic_evidence/engines/receipts.py) compare the
scheduler's report with the saved plan. The portable store keeps the
worker commands, dependency IDs, placement and digests of the source
evidence. To recheck the original files, call
`receipts.check(store, saved, Path(run["directory"]))` after importing
`receipts` from `praxic_evidence.engines`. An early store may lack the
portable projection. Check `native_receipts` before relying on it.

## Read an older experiment

The [comparison](evaluation.md) covered Parsl, Snakemake, redun, Nextflow,
AiiDA and the original Poisson adapter. Praxic can still verify their
portable records and, when retained, their raw logs, databases and
archives. Inspection needs no installed scheduler. To continue working
from one of those plans, [derive a local copy](experiments.md#reopen-and-run).
The runnable adapters and Slurm fixtures are preserved together on
`dm/lean-workflow-managers` at `1693c41`.

A digest can detect a change relative to a trusted record. It cannot prove
who ran a process. Keep a separate inventory digest when transferring a
conclusion and [replay the proofs](science.md#verify-a-handoff). See the
[Poisson comparison](evaluation.md) for what the managers and instruments
did and which limits matter.
