# Reuse an experiment policy

A [Policy](../praxic_evidence/policy.py) separates four choices. Placement
limits where a worker can run. Recording chooses what it observes. Reuse
selects observations that must agree before accepting a previous answer.
Comparison tests the evidence after execution, including observations that
were irrelevant to reuse.

## Choose a starting point

The [JSON profiles](../examples/policies) use the screened-slab graph's step
names. Each inherits the worker's allowed CPUs until you supply a mask.

| Profile | What runs on a new submission | What the comparison requires |
| --- | --- | --- |
| [Numerical reuse](../examples/policies/numerical-reuse.json) | A solve can reuse an answer across CPU masks when the request and selected BLAS and LAPACK files agree. | Same degree, problem, solver, configuration and selected libraries. A cached answer is allowed. |
| [Fresh solver](../examples/policies/fresh-solver.json) | Rerun the solver. Other steps can reuse content. | At least three fresh solves matching every field in [`performance.MATCH`](../praxic_evidence/performance.py), including the timer and instrumentation. |
| [Vary hardware](../examples/policies/vary-hardware.json) | Rerun the solver under each chosen CPU mask. | At least two distinct observed affinities, two fresh solves per mask, all other timing fields equal. |
| [Strict reproduction](../examples/policies/strict-reproduction.json) | Rerun every step, including assembly and analysis. | At least two fresh solves matching all timing fields. Check output bytes or scientific tolerances separately. |

The three timing profiles use [hwloc](instruments/hwloc.md) and a solver
[Spack binding](instruments/spack.md) for topology and software evidence.
The local example below uses only Python and the Linux worker.

## Run a small graph twice

From the Praxic checkout, use the [midpoint graph](../examples/science/workflow.py).
It has two sums and a reduction. Replace the solver-specific rules, keep
the sums available for reuse and require two independent reductions.

```python
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from examples.science.workflow import HERE, stages
from praxic_evidence.dispatch import inspect_run, prepare
from praxic_evidence.policy import Policy
from praxic_evidence.store import Store

base = Policy.load("examples/policies/numerical-reuse.json")
cpus = sorted(os.sched_getaffinity(0))[:2]
policy = base.override(
    placement={"cpus": cpus, "nodes": {"left": cpus[:1], "right": cpus[-1:]}},
    reuse={"*": {"mode": "content"}, "combine": {"mode": "fresh"}},
    comparison={"match": ["architecture", "affinity"], "fresh": True, "repetitions": 2},
)
graph = stages()
unused = policy.reuse.keys() - {"*"} - {s.step["name"] for s in graph}
if unused:
    raise ValueError(f"Unknown reuse steps {sorted(unused)}")

with tempfile.TemporaryDirectory() as work:
    path = Path(work) / "midpoints.json"
    policy.save(path)
    selected = Policy.load(path)
    assert selected.digest == policy.digest
    store = Store(work)
    store.init()
    rows = []
    for run_id in ("first", "second"):
        submission = prepare(store, "midpoints", run_id, graph, cwd=HERE,
                             policy=selected, jobs=1)
        assert submission.record["policy"] == asdict(selected)
        report = inspect_run(store, submission.run()["id"])
        rows.append(report["nodes"]["combine"])
    assert report["nodes"]["left"]["cached"] and report["nodes"]["right"]["cached"]
    decision = selected.compare(rows)
    assert decision["eligible"], decision["reasons"]
    print(selected.digest, decision["executions"])
```

The example prints a SHA-256 digest and `2`. A submission stores its complete
policy. Restore it with `Policy(**submission.record["policy"])` even if the
file has changed or disappeared. A new run ID asks for a new cache decision.
Reusing the same ID recovers the submitted graph. Changing the policy under
that ID creates a conflict.

## File and override rules

- The smallest file is `{"version": 1}`. The defaults inherit placement,
  record `cpu_model`, `affinity`, `architecture` and `libraries`, run every
  step fresh and require one fresh producer for comparison.
- Use one UTF-8 JSON object. Duplicate keys, floating-point values, unsupported
  versions, unknown controls, unknown observers and invalid combinations
  raise `praxic_evidence.store.Error`. A version in a file is mandatory.
  The Python constructor still defaults to version 1.
- `override` replaces **whole sections**. Only `placement`, `record`, `reuse`
  and `comparison` can change. For example, `policy.override(reuse={})`
  clears every reuse rule. To change just the count, use
  `policy.override(comparison={**policy.comparison, "repetitions": 5})`.
  The new policy shares no mutable sections with its inputs.
- `save(path)` atomically replaces the file in an existing directory. It
  writes the full record, including defaults, as compact, sorted-key JSON.
  `policy.digest` is the lowercase SHA-256 hex of those bytes. Hand formatting
  and object key order do not affect it. Array order does. Treat nested
  lists and dictionaries as read-only. Save and digest revalidate them.

## Choose the worker and its observations

`placement.cpus` is a nonempty array of distinct nonnegative Linux CPU IDs.
`placement.nodes` maps **node IDs**, such as `p2_solve_native`, to nonempty
subsets of that mask. The dispatcher checks the IDs against the graph.
The worker refuses CPUs outside its inherited allocation and checks the
binding before observing facts. A mask cannot reserve processors, select
a particular CPU model or request a GPU.

Set the job limit and stage timeout with `prepare`. Start the local
graph with [`submission.run()`](engines.md). The scientific
command starts with `LC_ALL=C` and `PATH=/usr/bin:/bin`. To set BLAS threads,
stage a launcher as step `code` and have it pass `OMP_NUM_THREADS=1`,
`OPENBLAS_NUM_THREADS=1` and `MKL_NUM_THREADS=1` to the child. Declare the
solver binary, arguments, configuration file and any MPI launcher settings
in the step. The trial's measured solver supports one rank and one thread.
Its wrapper reports these settings. A CPU mask alone cannot verify how many
threads ran. Policy files reject launch controls such as `threads` or `jobs`.

`record` defaults to `cpu_model`, `affinity`, `architecture` and `libraries`.
It also accepts `hostname`, `hwloc`, `spack`, [`cuda`](instruments/cuda.md)
and `slurm`. The Slurm observer records allocation details when the worker
runs inside a Slurm job. Hostnames can be sensitive. The CPU model can be unknown for a
mixed allocation. When requested, hwloc must be available. Libraries and
Spack need absolute worker paths in the relevant `Stage.probes`. For example,
supply this mapping on the solve stage, substituting paths for your system.

```json
{
  "libraries": {
    "libblas.so.3": "/usr/lib/x86_64-linux-gnu/libblas.so.3",
    "liblapack.so.3": "/usr/lib/x86_64-linux-gnu/liblapack.so.3"
  },
  "spack": ["/work/spack/manifest.json", "/work/build/solver"]
}
```

Library probes hash the named files before the cache decision. Select paths
using the same loader settings as the solver. A worker can only hash what
you supply. Include the backend, such as `libopenblas.so.0`, and PETSc, MPI
or other dependencies when relevant. The numerical profile assumes matching
the two named files suffices for the solve. To require every probed library,
use `"match": ["libraries"]` in the solve rule and adjust the comparison too.
A [Spack manifest](instruments/spack.md) checks startup resolution. An
[Adiak exit probe](instruments/adiak.md) can supply evidence from inside the
measured process. Neither a declared path nor its hash proves a function ran.

## Decide what may be reused

Rules use **step names** such as `solve_native`. A named rule replaces the
`*` fallback. Without either rule, the step runs fresh. The policy cannot
know the graph when it loads. Check for unused names as in the example,
especially when a wildcard permits reuse.

- `content` accepts a verified hit and can publish a new result on a miss.
- `read_only` requires a verified hit. A miss or missing match field fails.
- `fresh` executes without reading or publishing a cache binding.

[Native pools](pool-reuse.md) also accept `named` with a study-scoped
`cache_name`, `read_only` with that name and `refresh` with a required
`refresh_reason`. Named hits can deliberately differ from the requested
computation. Check the original producer and the list of changed fields.

The [cache key](../praxic_evidence/flow_cache.py) already covers the program,
arguments, declared code, inputs, outputs, environment, limits and conditions.
`match` adds selected worker facts. A path such as `libraries.libblas.so.3`
addresses a single dotted library name. Missing values appear in
`decision["missing"]` and disable content reuse. A fresh rule with missing
matches still runs. By default `"upstream": "identity"` also includes parent
cache keys. Choose `"upstream": "bytes"` to depend on input bytes alone for
those edges. Recording more facts or changing only the comparison changes
the policy digest without automatically changing the cache key.

## Compare actual producers

In each [inspected node](engines.md#inspect-the-evidence), `allocation`
describes the requesting worker. `facts` comes from the execution that made
the output, even on a hit under another mask. The node itself is a sample
with `execution`, `fresh` and `facts`. For measured Poisson solves, use the
[solver bridge](../praxic_evidence/performance.py) to add the problem, timer,
configuration, instrumentation and other post-run fields. Its
`instrumentation` value distinguishes a plain solve (`"none"`) from a solve
with an Adiak probe inside the timed interval. The bridge uses
the string `"unobserved"` when optional evidence is absent. A generic
`Policy.compare` treats that as an ordinary string. Reject missing evidence
before comparing when the study requires it.

```python
from praxic_evidence import performance
from praxic_evidence.dispatch import inspect_run

def compare_solves(store, run_ids, policy):
    required = set(policy.comparison.get("match", [])) | set(policy.comparison.get("vary", []))
    samples = []
    for run_id in run_ids:
        report = inspect_run(store, run_id)
        sample = performance.sample(store, report, degree=2)
        for key in required & {"topology", "software"}:
            if sample["facts"][key] == "unobserved":
                raise ValueError(f"Missing {key} evidence on {run_id}")
        samples.append(sample)
    return policy.compare(samples)
```

`match` requires equal known values. Each `vary` field must show at least
two different values. For the hardware profile, submit each repetition
with a new run ID and `policy.override(placement={"cpus": [cpu]})` for
each chosen CPU. To study CPU models instead, move `cpu_model` into `vary`,
decide whether topology may also change and use actual allocations with
different models. To study BLAS, vary the relevant library digest and
remove any whole-inventory match that would force that digest to stay fixed.

`repetitions` is a minimum per observed combination of varying values. It
does not schedule runs or detect entirely missing combinations. A hit or
recovered receipt has no new timing. Even with `"fresh": false`, a producer
can count only once. Inspect `eligible`, `reasons` and `groups` before using
a comparison. Eligibility alone establishes neither accuracy nor a speedup.
