# Ask a new question about saved runs

Select distinct completed `manager_run` IDs from one study, in the order you want
to inspect them. A comparison table reopens the [manager records](engines.md),
checks their workers and artifacts, and applies `Policy.compare`. Nothing is
scheduled. A decision about eligibility says only whether these observations
meet the selected rule. It establishes no speedup, accuracy or causal effect.

For [native pool runs](pools.md), select a successful task. The comparison
reopens its producer submission and checks the task, worker, execution and
recorded policy observations against that receipt. The producer's task ID
can differ from the selected task ID. A reused output has no new timing.
Two published snapshots of one recovered execution still count it once.

A pool can reuse a [named result](pool-reuse.md) from an ordered workflow.
The table checks that workflow's completed step against the binding, original
worker and execution. The sample identifies the workflow record, step name
and result in `producer_workflow`, `producer_step` and `producer_result`.
`producer_submission` is null. The sample keeps the requesting pool's
placement separate from the producer's facts. Those facts include the
original command, declared conditions and any recorded observations.
Manager, placement, upstream manager keys and timer are unavailable.
With `fresh=False` the execution can qualify once, but a rule requiring
any of those missing facts remains ineligible.

## Link the decision and timings to a hypothesis

Suppose `store` holds two fresh runs of the
[midpoint graph](../examples/science/workflow.py) and `runs` lists their IDs.
Here the question concerns the worker command that combined the two sums.

```python
from praxic_evidence.policy import Policy
from praxic_evidence.science import Science, readout

science = Science(store, study="review")
scope = {"runs": runs, "node": "combine"}
fixed = ["inputs_digest", "code_digest", "argv", "executable_digest", "environment",
         "cpu_model", "architecture", "affinity", "manager"]

def assess(fields):
    policy = Policy(comparison={"match": fields, "fresh": True, "repetitions": 2})
    return science.compare_runs(
        runs, node="combine", policy=policy, text="Compare combine commands", scope=scope,
    )

experiment = assess(fixed)
eligible = science.result(experiment, "comparison", "eligible")
count = science.result(experiment, "comparison", "executions")
elapsed = science.result(experiment, runs[0], "elapsed_ns")
question = science.hypothesis(
    "Two executions qualified and the first took less than one second.",
    f"{readout(eligible)} = 1 ∧ {readout(count)} = 2 ∧ {readout(elapsed)} < 1000000000",
    scope=scope,
)
print(science.status(question)["role"])  # Hypothesis until a proof succeeds
term = "by rw [h0, h1, h2]; decide"
print(science.proof_source(question, term, using=[eligible, count, elapsed])["source"])

stricter = assess([*fixed, "hostname"])
print(science.manifest(stricter)["provenance"]["decision"])
```

Default worker observations omit the hostname. Requiring it later yields
`eligible = 0` with reasons. The earlier results stay linked to their original
table. Pass a complete policy snapshot. Only its `comparison` section affects
this decision. Placement, recording and reuse were settled at execution time.
Use [the proof API](science.md#use-the-general-api) to check a deduction.

## Choose the controls explicitly

The default rule asks for one fresh producer, with no matching fields.
Choose `match` for controls, `vary` for factors that must differ, and
`repetitions` for the minimum number of distinct executions per observed
combination. For example, vary `conditions.trial.variant` and match
`conditions.trial.size`. A factor cannot also be a control. Check planned
coverage yourself. A missing combination cannot be inferred from the runs.

| What to control | Selectable facts |
| --- | --- |
| Declared conditions | `conditions` or nested fields such as `conditions.mesh.size`. These are supplied by the experimenter. |
| Inputs and code | `inputs.input.txt`, `code.analysis.py` or the whole path-to-blob maps `inputs` and `code`. Use `inputs_digest` and `code_digest` to compare complete inventories, including empty ones. |
| Upstream computations | `upstream.left` or the whole `upstream` map when the producing policy retained upstream identities. Equal input bytes alone do not identify their generating computation. |
| Invocation | `argv`, `executable`, `executable_target`, `executable_digest`, `environment` and `timer`. Match code and inputs separately from the interpreter. |
| Worker observations | `affinity`, `cpu_model`, `architecture`, `hostname`, `libraries.libblas.so.3`, `hwloc.topology_digest`, `spack.spec_digest` when recorded. |
| Producer scheduling | `manager`, `placement.requested_jobs`, and `placement.cpus` for an explicit node mask. Fresh runs can also supply `manager_version`, `placement.effective_jobs` and `placement.coordinator_affinity`. Local version 2 adds `placement.peak_jobs` for actual stage overlap. A requested mask or coordinator affinity does not establish worker affinity. |

`command` reads the worker's elapsed nanoseconds for the launched command,
including any wrapper. For the measured Poisson process choose
`measurement="poisson-solver"` and exactly `p1_solve_native` or
`p2_solve_native`. The table checks the assembly degree and uses the
[solver sample](../praxic_evidence/performance.py) and its `solver-meta.json`.
For like-for-like solves, start with `list(performance.MATCH)` in `match`.
This includes problem and solver digests, configuration, degree, ranks, threads,
timer, instrumentation and hardware and software observations. Require any
additional controls relevant to the question, such as manager or command flags.
Use `vary` for the intended difference and remove it from `match`.

Matching affinity alone cannot establish that a solver had exclusive use
of a CPU. For isolated local timings, run with `jobs=1` or allocate
separate cores. On a version 2 run, `placement.peak_jobs` describes the
whole graph. It cannot identify which stages competed with one particular
solve.

The optional topology and software probes can report `"unobserved"`.
This projection records those fields as null and lists them in `missing`, so
matching or varying them fails eligibility. Earlier saved ReFrame checks retain
their original treatment of that string. Omitting `software` from the rule
leaves software equivalence unchecked. An instrumentation value of `"none"`
records the absence of the Adiak option.

## Read the evidence

- The `comparison` row has integer `eligible` (0 or 1) and `executions` (distinct
  producer IDs, even on a failed decision). Each following row uses its
  `manager_run` ID as `case_id`. Only fresh rows have `elapsed_ns`.
- `provenance` records `study`, `node`, `measurement`, `policy`, `samples` and
  `decision`. Reasons use zero-based sample indices. Group keys encode the
  varying values as JSON arrays in policy order. Samples retain requesting
  manager, placement and allocation separately from the producing submission,
  request, execution, worker and comparable `facts`.
- A cache hit or duplicate receipt supplies no new timing. Both flags can be
  true. With `fresh=False` a recorded producer may qualify once. Repeating it
  makes the selection ineligible. Two claims of freshness for the same
  execution are inconsistent and rejected.
- `tables.read(store, table_id)` recomputes the document and checks its bytes
  and parent links. A corrupt or missing required record fails reconstruction.
  A missing selectable fact instead yields an ineligible decision. These
  checks cannot authenticate a fabricated but internally consistent archive.
