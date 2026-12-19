# What the Poisson experiments settled

Praxic now runs [saved plans](experiments.md) on its own local scheduler.
This page reports the earlier comparison. In that trial six different
managers reproduced a measurement whose interpretation later proved wrong.
Praxic let us replace the unsupported argument and preserve the original
result, dependent conclusion and history.

[Start locally](handoff.md) · [Reproduce the study](../examples/engines/README.md) · [Measurements and trial IDs](evaluation.json) · [Local execution](engines.md) · [Lean and scientific objects](science.md)

## What each manager contributed in the trial

| Choice | What worked well | Constraint in this implementation |
| --- | --- | --- |
| Local version 1 | A small project runs with standard Python and a trusted Lean toolchain | One task at a time |
| Parsl | Python futures and concurrent workers fit a program that chooses its next experiment from a result | The agent or Praxic still chooses the next graph |
| Snakemake | File rules and parent receipts make a fixed dependency graph easy to inspect | Rebuild the graph when the next stage depends on new observations |
| redun | Native task expressions and a searchable SQL history | A second history to maintain alongside the scientific record |
| Nextflow | Native DSL2 processes, channels and task traces | Requires its JVM environment and generated workflow |
| AiiDA | Portable archive with calculation identities and input links | Synchronous local execution and archive export in this adapter |
| Original Poisson | Existing saved experiments, stage keys and domain-specific analysis | The adapter uses serial execution to preserve placement and retry policy |

The table describes the versions that produced the saved observations.
The [current local scheduler](engines.md) can run independent stages in
parallel. The historical time measurements below still describe version 1.
This checkout can still [inspect the evidence](engines.md#read-an-older-experiment).

The single-host trial does not establish how a production cluster would perform.
Keep the original Poisson application when one complete sweep is the
useful unit of evidence.

### Reopen a comparison implementation

Each revision below includes a local adapter and a single-host Slurm fixture.
Follow the linked guides from the same revision to run its tests. The redun
revision also includes the shared bridge and the original Poisson adapter.

| Manager | Local adapter | Slurm trial |
| --- | --- | --- |
| Parsl | [Local guide](https://github.com/dmglushko/praxic/blob/b80d0d5ac2884fb750916b3468d3d4e812b9e790/docs/engines/parsl.md) | [Slurm guide](https://github.com/dmglushko/praxic/blob/b80d0d5ac2884fb750916b3468d3d4e812b9e790/docs/engines/slurm.md) |
| Snakemake | [Local guide](https://github.com/dmglushko/praxic/blob/a50ef2680aaf67c5f7c321c5e3fabc538bb586c1/docs/engines/snakemake.md) | [Slurm guide](https://github.com/dmglushko/praxic/blob/a50ef2680aaf67c5f7c321c5e3fabc538bb586c1/docs/engines/slurm.md) |
| redun | [Local guide](https://github.com/dmglushko/praxic/blob/992ec08a09894c7f5baa34e2a5a8a8b2672761ff/docs/engines/redun.md) | [Slurm guide](https://github.com/dmglushko/praxic/blob/992ec08a09894c7f5baa34e2a5a8a8b2672761ff/docs/engines/slurm-bridge.md) |
| Nextflow | [Local guide](https://github.com/dmglushko/praxic/blob/8870873b1bdf491b2bb5e57c655759223b9f5214/docs/engines/nextflow.md) | [Slurm guide](https://github.com/dmglushko/praxic/blob/8870873b1bdf491b2bb5e57c655759223b9f5214/docs/engines/slurm.md) |
| AiiDA | [Local guide](https://github.com/dmglushko/praxic/blob/466347c3b9c44dbbf5f88112bdc7a8e8c34821b6/docs/engines/aiida.md) | [Slurm guide](https://github.com/dmglushko/praxic/blob/466347c3b9c44dbbf5f88112bdc7a8e8c34821b6/docs/engines/slurm.md) |

For the combined comparison launchers and Slurm fixtures, use a repository
containing commit `1693c41b8e152218045cfb77b9e334d4f41ed6c5`. A fresh clone
of `main` may lack it. Run `git show 1693c41:examples/engines/README.md` to
read the instructions for that revision without changing your checkout.

## A real correction changed the proof

All six adapters produced the same answers as the original Poisson runner
on a screened planar oxide slab. Using the reported relative $L^2$ error
and a 0.1% cutoff, P1 failed at 0.827293% and P2 passed at 0.016562%.
This agreement hid a problem with the interpretation of the error estimate.

The research question was whether the **integer ceiling** of the intended
relative error in parts per billion is strictly below 1,000,000 on each
of five P2 meshes. A second statement adds that the recorded polynomial
degree is two on every mesh. The finite quadrature rule reproduced the
stored measurements. It gave no guarantee that rounding those measurements
up to a whole ppb also covered integration error.

| Maximum mesh size | Nodes | Tetrahedra | Quadrature ceiling, ppb | Integrated ceiling, ppb | Shortfall, ppb |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2.00 | 352 | 1,146 | 165,623 | 165,623 | 0 |
| 0.42 | 404 | 1,370 | 149,111 | 149,123 | 12 |
| 0.36 | 606 | 2,204 | 83,478 | 83,491 | 13 |
| 0.32 | 769 | 2,842 | 64,785 | 64,789 | 4 |
| 0.28 | 1,093 | 4,274 | 40,741 | 40,741 | 0 |

The original unchecked equality and the later upper-bound assumption
both failed as descriptions of the intended ceilings. Withdrawing the
last live premise removed support from **both** statements. Five new
analysis jobs used the existing meshes and solutions. No new solve was
needed. The [moment calculation](slab-integral.md) bounded the integrals
with rational polynomial moments and a remainder. An independent
[divided-difference calculation](independent-integrals.md) agreed on every
integer. The maximum remains **165,623 ppb**. A strict comparison of
that integer against itself was deliberately submitted and rejected.

Lean checked two ways to establish the same original threshold. The
first rounds the new upper endpoints. The second uses 20 independent
interval endpoints, checks ten squared comparisons and deduces the five
integer ceilings. Either source can be withdrawn while the other still
supports the unchanged downstream proof. With both withdrawn, neither
statement has current support. The same IDs identify the conclusions
throughout.

The assumptions linking the calculations to the intended quantities stay
visible and unchecked. Both calculations share the same field files,
P2 interpretation and analytic model. The conclusion covers these five
stored fields on a charge-free slab with screening length 1.5 nm, prescribed
end potentials and zero lateral flux. It does not certify continuum PDE
accuracy for other data, the numerical programs or the physical model.

### What changes for a researcher

The difference matters near a cutoff. At 83,480 ppb the original reading
for mesh 0.36 passes while the corrected one fails. With a 100,000 ppb
budget that same mesh is the smallest of the five by P2 coefficient count
that meets the integrated potential error criterion. This latter budget
was chosen after reviewing the data. A different norm or a pointwise
requirement needs its own statement and evidence.

We also [extended the conclusion](extend.md) with a new calculation on the
same five mesh and solution pairs. Local and Parsl executions independently
reported zero out-of-range values among 20,624 Bernstein coefficients
over 11,836 tetrahedra. Lean combined the earlier conclusion with the
new readings and an explicit assumption about the coefficient test.
Withdrawing one named input to the extension blocked this new conclusion.
The original accuracy finding retained its support.

## What the six adapters passed

Parsl, Snakemake, redun, Nextflow, AiiDA and the Poisson adapter
ran all 16 subsets of Adiak, hwloc, Spack and ReFrame. This gives
**96 combinations**, including the bare graph and the four-tool case.
Each combination used a separate worktree for its manager and an
isolated store for the profile. The coverage runs shared the host.
Only the separate balanced experiments below are used for timing comparisons.

- **Numerical agreement.** All 192 cold and warm graphs matched the
  original six HDF5 products at both degrees and all three relative errors.
  The shared validator rejected all 480 wrong-branch input sets. Manager
  completion alone cannot distinguish a valid comparison from a splice.
- **Reuse.** Each of 1,344 warm stage requests pointed to its cold producer.
  A separate switch test ran 14 stages under Parsl. The five other adapters
  used the same 14 producers each, with zero new scientific executions.
  Native wrapper reuse and automatic retries were disabled. This compares
  the managers as schedulers behind a common evidence policy.
- **Sensitivity.** A stricter 100 ppm cutoff reran only the assessment.
  A changed solver executable reran four dependent steps even when its
  outputs matched. Moving from OpenBLAS to the reference BLAS changed
  the solver result, solution and difference files. The reported P2
  relative error changed from 0.00016562279374089257 to
  0.00016562279374092692. The threshold decision did not change.
- **Configuration.** A CPU change could be ignored for reuse while
  retaining the producer's CPU, required to match, or deliberately varied
  as a factor. Three genuine repetitions passed the timing policy.
  Counting an execution twice or mixing instrumented and plain solves
  failed. All six managers handled adaptive refinement to 100 ppm in three
  submissions. Praxic chose the next mesh from the previous observation.
- **Recovery.** Each adapter recovered a live solve after its node
  coordinator was killed. The original process completed once. A separate
  Slurm test submitted one nine-step P2 graph per
  adapter inside a real private Slurm 25.11.4 allocation. The waiting
  client died while the manager and controller stayed alive. Reconnecting
  at least 15 seconds after completion recovered the same job with one
  launch. This tests client recovery. Production resource isolation and
  controller recovery remain unverified.

## What the four companion tools add

[hwloc](instruments/hwloc.md) checked worker topology and affinity after
placement. It cannot establish exclusive core ownership. [Spack](instruments/spack.md)
concretized five existing package roots covering PETSc, Open MPI,
OpenBLAS and two HDF5 variants. File checks covered 100 loader entries and
21 more files from an initialization probe. This is a fingerprint of an
existing installation. A clean rebuild from a lock was outside the test.

[Adiak](instruments/adiak.md) ran in the solver process. In all 48 fresh
solves with both Spack and Adiak, 120 file digests overlapped. A PMIx
compression plugin appeared only during setup. The observation library
itself appeared only at solver exit. Libraries unloaded early and processes
that terminate abruptly can escape an exit probe.

[ReFrame](instruments/reframe.md) checked 48 fresh P2 measurements against
a deliberately loose ten-second smoke budget. The adapter refused all
48 cached samples before invoking ReFrame. Separate three-sample tests
exercised an accepting and a failing budget for every manager.

## How to choose the unit of work

The four-mesh workload takes the four smaller meshes above. Each run
prepares the case, meshes it, assembles and solves each P2 system, builds
the fields, evaluates the errors and computes the maximum reported ceiling.
The comparison uses three ways to run it.

- **Original** runs Poisson's own experiment and analysis, including a
  saved-run reload. It has no Praxic worker.
- **Detailed** schedules 34 Praxic steps with 60 edges, one shared case,
  four mesh branches and one reduction. The four CPU masks are disjoint.
  Every step records hwloc observations. A rejected or repeated stage
  can be investigated or resumed separately.
- **Grouped** gives Praxic one fresh step. Poisson runs its own experiment
  and analysis with a private cache and one or four cores. Praxic records
  the worker allocation, the source files, two native bundles, four mesh
  and four solution IDs, and a result linked to that execution. Poisson
  owns placement and recovery within the sweep. The outer manager only
  starts one step.

All three paths check the same six HDF5 products for each mesh. These are
the mesh, assembled problem, solver result, solution, error contributions
and mesh statistics. The grouped maximum is the original quadrature reading,
149,111 ppb. The corrected ceiling for that four-mesh subset is 149,123 ppb.

## Evidence and limits

The [reproduction guide](../examples/engines/README.md) includes run,
handoff and parallel execution commands. The audit of the saved manager runs
and the Lean replay of their `science_proof` records need Praxic revision
d50d0d5, which still has the manager receipt verifiers and the fixed proof
comparator. See [D26](decisions.md#d26-keep-one-evidence-graph-one-lean-route-and-one-runner). The
[portable comparison](evaluation.json) retains aggregate results, the
individual timing rounds, source revisions, paired run IDs and hardware
masks. It contains no worker payloads. Keep the original workspaces for
native log inspection. A portable scientific handoff contains the immutable
records, measurement files and validated manager receipts. It omits private
launch logs and whole manager databases.

| Evidence | SHA-256 or record ID |
| --- | --- |
| Downstream statement, unchanged | `0522ab04c9790dafd4cb1348b4e149f9a70fa23a13f99392b4d8715361590136` |
| Original inventory, historical assumptions | `a158ae38e7806b81a9cbdc934b01a6241a3eef88ef9b55826221c8f1c3c566c2` |
| Revised inventory, field reanalysis | `9ee8aab873febb2d74110ad578cdd3665a691d867caf8a88dc4dba4fabc6ce95` |
| Corroborated inventory, both proofs live | `bee5f22862ea88040d1175d2adc853e793198a496fac004d08668b69f93bf016` |

The original, corrected and corroborated handoffs are separate. A record
ID alone cannot tell a reader whether a later withdrawal is missing.
Supply a trusted inventory digest for the history under review. The
corroborated handoff has 686 records and 205 blobs. Its downstream trace
includes 673 records, 46 individual worker identities and four reuse
decisions. Six of eight accepted proofs on that trace supply live support.
Two belong to superseded assumptions. The independent measurement
comparison and rejected strict threshold are separate statements.

Numerical comparisons used one Ubuntu 26.04 WSL2 host, an AMD Ryzen 9
6900HX, single-threaded BLAS and one PETSc rank per solve. SMT, other
host activity, filesystem cache and JVM startup affect these short runs.
CPU affinity is observable. Exclusive CPU ownership was not established.
Backend versions and source revisions are recorded by campaign. Timings
are illustrative for this integration and machine. A production decision
would need representative jobs on the intended cluster, site-specific
scheduling and failure recovery, queueing costs and the desired record
granularity.

## Timing appendix

### Four-mesh wall times

The following are median seconds over eight paired rounds per adapter
and study. Lower is faster. A single outer timer includes process startup,
scheduling, work, capture and publication. The two studies ran in separate
blocks, each with a fresh original-runner control. Each adapter occupied
each order position once. Trial order within a pair alternated. The two
numbers in each timing column are the one-slot and four-slot medians.
Peak overlap comes from monotonic timestamps in the detailed solver wrappers.

| Execution | Detailed, 1 / 4 slots (s) | Grouped, 1 / 4 slots (s) |
| --- | ---: | ---: |
| Original control in each block | 2.82 / 1.65 | 2.70 / 1.65 |
| Local Praxic | 16.65 / 17.18 | 4.06 / 3.27 |
| Poisson adapter | 17.65 / 17.50 | 4.16 / 3.33 |
| Parsl | 17.88 / 7.85 | 4.60 / 3.77 |
| Snakemake | 17.89 / 7.63 | 5.09 / 3.99 |
| redun | 18.24 / 9.33 | 5.65 / 4.64 |
| Nextflow | 21.02 / 10.71 | 6.57 / 5.73 |
| AiiDA | 32.73 / 33.44 | 6.97 / 6.31 |

In this trial local Praxic v1, Poisson and AiiDA each issued one command
at a time, even when four slots were requested. In grouped runs the **inner**
Poisson scheduler has the four-core budget even under a serial outer adapter.
The native scheduler chooses core assignments dynamically. The experiment
does not infer simultaneous use of all four cores from the requested budget.

### Short P1 and P2 study

A separate experiment used a single CPU for both scheduler and workers,
with no optional instruments. Each manager occupied each order position
once across eight rounds. The managed runs time the adapter process
through exit, including worker setup and execution. They exclude the
parent's later receipt audit. Original Poisson times a fresh Python
process through the saved native analysis. Its 16 stage calls include
12 cold misses and four shared hits. The adapted graph has 14 distinct
steps and 24 dependencies. Use the matched Praxic local adapter to
understand the incremental cost of each manager.

| Execution | Cold median, s | Warm median, s | What it contributed in this implementation |
| --- | ---: | ---: | --- |
| Original Poisson | 1.32 | 0.44 | Fast native execution, application-specific cache, saved runs |
| Local Praxic | 6.36 | 3.23 | Matched serial control, no external scheduler |
| Poisson adapter | 6.61 | 3.64 | Native stage keys and manifests, serial to preserve the worker policy |
| Parsl | 6.79 | 3.71 | Python futures and actual worker overlap, low launch cost among external choices |
| Snakemake | 6.96 | 3.94 | Inspectable file rules, hashed parent receipts, good fit for a known graph |
| redun | 8.11 | 4.85 | Python expressions and native SQLite provenance, on top of the Praxic history |
| Nextflow | 11.55 | 8.56 | DSL2 processes, channels and trace, one JVM per submission |
| AiiDA | 13.61 | 10.87 | Native calculation links and portable archive, synchronous execution and export here |

The sum of all 14 command times in a cold local graph had a median of
1.27 seconds. The 6.36-second local median also includes worker startup,
file staging, evidence capture, hashing, cache operations and coordinator
work. The experiment does not isolate those components. A warm submission
still runs each wrapper to validate reuse and record a new request.
A warm solve contributes no new timing or independent observation.

In a separate two-branch check, actual P1 and P2 solver intervals overlapped
in all three attempts with Parsl, Snakemake and redun, two with Nextflow
and none with the serial adapters. A manager can expose concurrency even
if the work available at a particular instant cannot fill all slots.
