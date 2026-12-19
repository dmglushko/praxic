# Workflow manager evaluation

Use the same workloads before and after a scheduler change. The evaluator runs
outside the evidence store. It needs Python 3.11+ on Linux. Start in the
Praxic checkout. All new runs use temporary directories. The Poisson checks
are optional and need a trusted checkout with its Python dependencies.

## Decision rule

Record **pass**, **fail**, **unsupported** or **unmeasured** for each case.
A failure needs a reproducible example. Unsupported means the adapter or
manager lacks a necessary operation. A skip, missing dataset or unavailable
machine leaves the check unmeasured. Keep these visible when comparing runs.

Require the same answers, dependency order, legal resource use, safe recovery,
complete task coverage and verifiable reuse for a replacement. A faster
incorrect answer fails. Compare quality only across matching capabilities.
Record the revisions and local edits, environment, CPU mask, budgets, seeds,
commands, all attempts and raw JSON outside the checkout. Alternate runner
order, repeat and report spread before drawing timing conclusions. Assess
waits, utilization, speed and maintenance effort together after gathering
the results. Use no preset performance cutoffs, weights or composite score.
Allocation limits and the study's scientific requirements still apply.

## Cluster requirements

Match Poisson's current scheduling capabilities, including **pool mode**
and **resource management**. Judge observable behavior. Candidates may use
different queue, storage and coordination mechanisms. These are acceptance
targets for a replacement. The baseline below records what has been tested.

In pool mode, a Slurm job hosts a long-lived worker. That worker can run
several stages at once and take new work as stages finish. The eight-job
limit applies to concurrent Slurm jobs. A study may contain thousands of
stages and continue across several rounds of allocations.

| Required capability | Demonstration |
| --- | --- |
| Pool planning and status | Plan mixed worker classes under the job cap. Reject impossible resource requests. Inspect live workers, outstanding tasks and failures without launching work. |
| Per-stage resources | Share CPUs, memory and GPUs within each allocation. Check actual CPU masks, thread settings, visible devices and exclusive or NUMA isolation. |
| Memory pressure | Use observed peaks and allocation limits to adapt concurrency. Distinguish an out-of-memory event from an unrelated process kill. Bound retries and retain failed attempts. |
| Reservations and backfilling | Let short work fill spare capacity while a large request waits. Demonstrate that the large request makes progress under continuing arrivals. Report its wait and the utilization cost. |
| Dynamic work and sharing | Discover branches from results, stop adaptive loops early and overlap independent stages. Concurrent requests for a shareable computation must use one producer without tying up waiting cores. |
| Work stealing | Move queued work to a compatible idle worker. Race the original worker against the thief. Only one may start the task. Respect inputs confined to one machine. |
| Worker loss and branch failures | Take over eligible unfinished work. A returning worker cannot overwrite an accepted result. Exercise both stopping on failure and continuing independent branches. |
| Walltime and continuation | Drain expiring workers, release unfinished work, retire idle workers without stranding dynamic branches and support bounded automatic resubmission. Resume without repeating completed stages. |
| Collection | Collect without launching computations. Compare the independent task inventory with actual outcomes. Keep failed and zero-work allocations visible even when Slurm reports success. |

Use the local pool and policy simulations to catch errors early. Demonstrate
cluster behavior with actual allocation records, worker logs and independent
task counts. A local pass alone leaves the cluster check unmeasured.

### Recovery after an interruption

First look for a committed result or a worker still running. Reattach or
finish recording the result when possible. If the outcome is unknown,
the [current local workflow](../../docs/workflows.md) reports
`unknown_outcome` and stops.

For the pool trial, test automatic takeover on calculations declared safe
to repeat, such as a solver writing to its own attempt directory. Keep both
attempts visible and accept one result. If a stage may already have submitted
another paid job, check the submission ID with the scheduler before trying
again. When the effect cannot be reconciled, preserve the uncertainty and
require an explicit retry decision. This proposed distinction leaves local
retry behavior unchanged.

## Run the candidate-agnostic live suite

```sh
python3 -B -m unittest discover -s tests -p 'test_*evaluation.py'
python3 -B -m examples.workflow_evaluation.suite praxic
PYTHONPATH=../poisson/python python3 -B -m examples.workflow_evaluation.suite poisson
```

The [live suite](suite.py) runs the same external [payload](payload.py) through a
thin `RunnerAdapter` interface and checks results only from returned bytes and
the out-of-band payload journal (including Linux CPU affinity per process).
Capabilities a candidate has not implemented yet report `unsupported`.

| Check | What it verifies |
| --- | --- |
| `static` | Cold, warm, partial-change and forced-fresh passes on a random graph |
| `dynamic` | Shared mesh, probe fan-out discovered from output bytes, and zero-launch collection |
| `adaptive` | Iterative loop stopping early on an intermediate byte, plus zero-launch status inspection |
| `dedup` | Concurrent branches requesting the same slow stage launch it once |
| `resources` | Disjoint Linux CPU affinity masks for overlapping tasks, non-overlapping exclusive tasks and core caps |
| `fail_fast` | Failed stage blocks its descendants and stops launching downstream stages |
| `continue_on_error` | Failed stage blocks its descendants while an independent branch completes |
| `takeover` | Live `SIGKILL` on a repeatable task recovers cleanly, preserves attempt history and keeps status read-only |

For individual static graph shapes and timing breakdowns:

```sh
for runner in bare scheduler praxic poisson
do
  PYTHONPATH=../poisson/python python3 -B -m examples.workflow_evaluation.graphs \
    "$runner" --shape random --size 10 --seed 42 --jobs 2 --delay 20
done
python3 -B -m examples.workflow_evaluation.graphs scheduler --shape fan --size 1001 --jobs 4
```

Omit `poisson` and the extra Python path on a standalone checkout. The four
paths run the same [payload](payload.py) sequentially, through Praxic's
local queue alone, through full Praxic dispatch and inspection, or through
Poisson's native experiment and cache. The last two have different recording
duties. A difference in wall time includes those duties.

The [driver](graphs.py) computes every expected digest from the stage name,
seed and ordered parent digests. It compares all returned bytes and freshness
flags against a separate journal written by each payload. Each required
launch must appear exactly once. Half-open intervals must respect the job
limit and the last parent's finish. The observed peak covers payload work
between argument parsing and writing the final marker. It excludes process
startup and scheduler wrappers. All participants use the same host clock.

| Pass | Required payloads |
| --- | --- |
| Cold | Every node |
| Warm, new request | None |
| Change only the first seed | That node and its descendants |
| Explicit fresh request | Every node, including unchanged branches |

The first two runners have no cache and run only cold. Use `wide` for
independent stages, `chain` for serial latency, `diamonds` for repeated
joins, `fan` for one shared producer and `random` for irregular dependencies.
Vary size, job count and delay in milliseconds. Use a fresh process for each
sample. Elapsed time includes adapter setup and result reading. Retained
bytes sum regular file lengths after each pass, including the staged script
and previous passes. They exclude the journal. A future adapter implements
the same [function](adapters.py) returning bytes and a boolean per node.
The evaluator assumes trusted adapters and payloads.

## Exercise eight workers

```sh
PYTHONPATH=../poisson/python python3 -B -m examples.workflow_evaluation.pool
python3 -B -m examples.workflow_evaluation.scheduling
```

1. The [Poisson reference](pool.py) uses eight real processes, each pinned
   to one allowed CPU. Sixteen probes share a mesh. The first output byte
   determines how many children each probe releases. Independently derive
   the branch inventory and output digests, check all 72 launches and
   require collection to launch nothing. No Slurm commands run.
2. The [simulation](scheduling.py) passes a `State` snapshot each second
   containing ready tasks (with estimated durations and prior eviction lower
   bounds), active allocations with currently running tasks and estimated finish
   times, the statically known dependency graph (keeping `dynamic=True` tasks
   hidden until their parents finish), and observed durations of completed stage
   kinds. True runtimes, future dynamic releases and worker loss stay hidden.
   The harness checks placements and pool planning decisions (`Decision` with
   `starts`, `launch` and `retire`), retries lost or walltime-evicted pure
   computations, and rejects duplicate assignments, missing work, starting before
   readiness, exceeding estimated walltime, retiring busy workers or overspending
   cores, memory, GPUs, exclusivity or the simultaneous allocation cap. Included
   reference policies (`first_fit`, `easy_backfill`, `critical_path`,
   `adaptive_overrun`, `demand_planner`) are controls; neither manager has a
   policy adapter yet.

| Simulation | What to compare |
| --- | --- |
| Packing | 137 tasks on 16 cores and 64 memory units. Compare makespan, utilization and waits by class. |
| Starvation | A whole-machine request arrives after an initial task occupies one core and competes with a 60-second stream. Compare wait times and backfilling. |
| Critical path | Forty dependent tasks compete with 1,000 short tasks. Compare chain wait and finish time using the known DAG. |
| Tiny | The four-second chain is a lower bound. Both independent jobs fit on the other core, proving four seconds optimal. |
| Overrun | Underestimated tasks run on staggered finite-walltime allocations. Compare walltime evictions and lost core-seconds. |
| Pool | 2,176 tasks (with hidden dynamic fan-out), up to eight staggered allocations, GPU and high-memory constraints, one loss, 120-second allocations and continuation. |
| Planning | Dynamic CPU, GPU and high-memory workload where the policy chooses which worker classes to launch (with queue delays) and which idle workers to retire under the eight-allocation cap. |

Count busy core-seconds including lost work, report lost work separately and
retain zero-completion allocations. The idle opportunity counter counts a
second once if any ready task still fits after placement. Reservations can
make this intentional. The simulated worker supply is fixed. It cannot
establish queue delay, autoscaling quality, real OOM safety or distributed
ownership after a partition.

## Required regression checks

Run the [full offline suite](../../CONTRIBUTING.md) as well. These existing
tests exercise real behavior beyond the common graph adapter.

| Check | Evidence required |
| --- | --- |
| [Graph validation](../../tests/test_engine_local.py) | Reject invalid or cyclic plans before launch. Release ready children promptly. Drain active work after failure and block consumers. |
| [Adaptive decisions](../../tests/test_workflow.py) and [budgets](../../tests/test_flow_boundaries.py) | Preserve the chosen branch on resume, enforce launch and time limits and recover after an injected disk-full error during cache publication without relaunching. |
| [Reuse](../../tests/test_flow_cache.py) and [identity](../../tests/test_dispatch.py) | Reject missing or corrupt bytes, distinguish changed code and inputs, preserve unaffected results and check placement. |
| [Interruption](../../tests/test_flow_recovery.py) and [races](../../tests/test_dispatch_parallel.py) | Recover a surviving worker once. Keep uncertain outcomes explicit. Competing controllers for one submission must share producers. |
| [Receipts](../../tests/test_local_receipts.py) and [comparison](../../tests/test_comparison_table.py) | Reject forged timings, edges and provenance. Reuse and recovery cannot add repetitions. |
| [Four studies](../field_studies/evaluation.md) | Recount the results independently and evaluate what a successor can recover and extend. |

For Poisson's own focused reference checks run the following in a scratch
directory with `POISSON` set to the absolute checkout path. They include
real local takeover, draining and dynamic discovery, simulated memory
pressure, placement, backfilling, retry and submission tests with fake sbatch.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$POISSON/tests:$POISSON/python" \
  python3 -B -m unittest -v test_engine test_pool
```

## Baseline and remaining decisions

These results came from one Linux host with Python 3.14.4, Praxic
`d50d0d5` and a locally modified Poisson checkout based on `44ec91d`.
Launch counts follow the four passes above. The seven-stage graphs used
two slots and a 10 ms delay. No performance ranking follows from one run.

| Workload | Praxic | Poisson reference |
| --- | --- | --- |
| Static graph (cold / warm / change / fresh) | Pass, 7 / 0 / 4 / 7 | Pass, 7 / 0 / 4 / 7 |
| One producer and 1,000 consumers | Local queue only, 1,001 launches, peak four | Unmeasured |
| Dynamic pool fan-out and read-only collection | Unsupported | Pass, 72 launches and 55 leaves (8 workers) |
| Adaptive early-stopping loop and read-only status | Pass, 3 steps | Pass, 3 steps |
| Concurrent in-flight deduplication | Unsupported | Pass, 5 launches (1 shared + 4 branches) |
| Resource and exclusive CPU affinity enforcement | Unsupported | Pass, peak 4 cores, disjoint masks |
| Failure handling (`fail_fast` / `continue_on_error`) | Pass / Unsupported | Pass / Pass |
| Live killed-worker takeover | Unsupported | Unsupported (adapter not wired) |
| Eight cluster allocations with loss and continuation | Unmeasured | Unmeasured |

Praxic currently has a frozen local parallel graph and a separate serial
adaptive controller. Poisson also passed all 53 of its focused tests.
The simulation control ran the last case. Its results cannot fill in either
missing measurement.

Before choosing a backend, measure both under the same real allocation
policy and budget. Review the observed trade-offs after the trials. Multi-host
partitions, sustained disk exhaustion, cross-submission deduplication, randomized
crash campaigns and large-scale resource profiling remain open. After
both candidates meet the gates, give independent maintainers a held-out
change under equal budgets. Record elapsed time, token use, files and
dependencies changed, failed attempts, regressions and review findings.
