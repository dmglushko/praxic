# Design decisions

For a change of direction, keep the old entry, link its replacement and
record the evidence that changed the decision.

## D10. Start with a local recorder and evidence checker

**Adopted.** An external agent chooses experiments. Start with an
isolated Python 3.11+ standard-library CLI, immutable JSON records,
SHA-256 blobs and an in-memory index. Keep submission retries distinct
from intentional repetitions. Inspection never executes project code.
[D28](#d28-batch-records-and-index-direct-links) updates the storage design.

The first milestone runs a small generator and traces an accuracy claim
into a second study. A file can retain its correct digest while an agent
transcribes 102 as 101. Require a built-in extractor to recover the
exact value from the cited location. Check the impact of a calibration
correction even if the author omitted the objection link. Preserve prior
assessments, independent support and unrelated results. Validate blobs
per query so one corrupt file cannot disable all inspection.

The benchmark and the optional Lean verifier shared the store until
[D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner) retired
both. Tie local approval
order to snapshot and approval IDs. Independent coverage remains unknown
without an external inventory or witness. See [D13](#d13-keep-workflow-resume-separate-from-result-reuse)
for local execution. Defer remote scheduling and automatic
dispute resolution. Revisit them if measured coordination costs or a
case requiring resolution of nested objections justify the added scope.

## D11. Count original executions and separate chronology from coverage

**Retired by [D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner).**
The benchmark targets and their tests remain in revision d50d0d5. A replayed
timing can be linked after approval even though its
source predates the target. During review a single run could also fill
multiple repetitions. Each comparison now follows the timing to its original
execution, counts it at most once and checks the approval against that
origin. Reuse remains useful for checking the output bytes. The comparison
controls and the approval, retry and coverage tests were
`tests/test_ratio.py` and `tests/test_reconciliation.py`.

The first version only compares process elapsed time. It does not infer a
distribution of future runtimes. Excluding a timeout may remove the slowest
case and therefore prevents a fresh comparison. Revisit this rule for a
specific analysis that models censored measurements.

## D12. Check a conditional theorem separately from its application

**Retired by [D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner).**
The principle stands: Lean projects keep the theorem and its application
as separate proof and justification records. A proof of a weaker statement
is of little use to a reviewer.
A correct theorem applied to an invented observation is equally misleading.
Seal a separate Lean target, including exact evidence IDs and
a case mapping, then run the comparator explicitly. Each proof check has a
permanent result. Current application still depends on the referenced
artifacts and effective assumptions.

The controls in `tests/test_formal.py` rejected swapped IDs with equal values
and preserve a successful deduction when later evidence stops supporting
one case. Ordinary integer checks remain usable without Lean. Revisit the
current one-rule integration when a second inference warrants formalization.

## D13. Keep workflow resume separate from result reuse

**Adopted.** The cooling example chooses the next interval from a reading.
Use [ordered local steps and ordinary Python](workflows.md) for such choices.
A run ID and step name identify a submission. Reuse requires an explicit
policy on a different submission. A content key covers declared inputs,
runtime and output contract. A study-scoped name can deliberately return
older results. [Tests](../tests/test_workflow.py) change an input and show
the difference on a downstream claim, including after a second cache hit.

In a crash test the child process survived the foreground recorder. Calling
that outcome interrupted could invite a duplicate launch. Use a worker that
can publish its own outcome and [test both deaths](../tests/test_flow_recovery.py).
Resume can submit a request that never reached an attempt. Never automatically
repeat an attempt whose outcome is unknown. A local store cannot detect every
deletion. Check a separate inventory for claims that require completeness.

This trades concurrent scheduling for a smaller recovery protocol. Revisit
external schedulers or additional cache policies when a real study needs
parallel jobs, remote data or a dependency the current key cannot express.

## D14. Report missing files separately from missing records

**Adopted.** A reviewer identified a missing reference file even though
`impact` reported a complete graph. The original project and the copy with
one blob removed had identical record inventories. Report `missing_blobs`
separately and include the evidence of alternative arguments on affected
claims. Keep file presence distinct from a successful integrity check.

Two requests can use the same generator. Allow a [digest lookup](agents.md#find-the-studies-behind-a-file-version)
to find all references, including in another study. Keep the specific request
ID on each match. The calibration tests in revision d50d0d5 changed
the working script, retrieved the original version and followed its claims.
Lookups scan the visible inventory. Revisit indexing when the cost of a
scan limits a real study.

## D15. Separate an unchecked premise from a proposed statement

**Adopted.** A proposal can acquire evidence without changing its ID. A
checked conclusion can be a premise of another proof. Keep proof records
separate so that two derivations of the same statement can have different
dependencies. Withdrawing one assumption can leave a second path intact.
Check the proof again on a transferred project and use an independently
recorded inventory digest to account for withdrawals. See the [science guide](science.md).

## D16. Keep scientific reuse independent of the selected manager

**Adopted for the local trial.** [The comparison](evaluation.md) found that
the same 14 producers survived five manager changes. Ask each manager to
schedule a fresh wrapper and report native completion. The common worker
decides whether to launch the calculation. This costs a wrapper on warm
paths and keeps performance eligibility and provenance consistent. Preserve
the original Poisson route for workloads where that extra record is of
little value.

Configure placement, observations, cache identity and comparison separately.
For example, a reused answer can remain valid across CPU masks while its
original timing is ineligible as a new repetition. Compare the same timer
and probes. The trial kept all adapters optional. [D17](#d17-run-new-file-graphs-with-the-praxic-scheduler)
records the choice for new experiments.

## D17. Run new file graphs with the Praxic scheduler

**Adopted.** [The manager trial](evaluation.md) reproduced the same numerical
files with six adapters. Placement, scientific identity, staging, recovery
and reuse already belong to Praxic. Maintaining six launch paths adds
setup and validation work to every change in that protocol. Keep one
local execution path and retain the independent evidence readers. This
supersedes D16's recommendation to keep all launchers available.
[D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner) later
retired the evidence readers too.

A [saved plan](experiments.md) names the scheduler that produced its runs.
Inspect those runs with their original checks. To run the computation
locally, derive a new plan from the recorded materials. Keep the archived
receipts and their original plan IDs intact. The launchers and comparison
scripts are in the [comparison revision](evaluation.md#reopen-a-comparison-implementation) (`1693c41`).

The Slurm trial used a single CPU on one host. Revisit distributed execution
with a representative workload that needs either per-stage accounting or
shared allocations across many short tasks. [D34](#d34-share-allocations-and-publish-evidence-locally)
adds that execution mode to Praxic.

## D18. Release ready stages under a local job limit

**Adopted.** The [four-mesh study](../examples/engines/README.md#check-local-parallel-execution)
shares its inputs and reduces the results of four independent branches.
The version 1 runner serialized those branches even when the plan allowed
four jobs. Version 2 uses a bounded pool to wait for worker processes. The
same experiment can now run four solvers concurrently and reproduce all
24 reference files. Keeping the original worker protocol also let us recover
an interrupted solve with one solver launch.

Use at most four slots by default, bounded by the stage count and available
CPUs. Four fits the demonstrated workload and avoids starting a process for
every ready stage on a large host. Reduce the default for overlapping
CPU pins or a shared CUDA allocation. A job limit cannot bound a program's own
threads or reserve a device. Choose the limit and placement explicitly for
threaded solvers, MPI jobs and accelerators.

Version the scheduler report separately from the input plan. Keep the
requested limit, the scheduler's capacity and measured overlap distinct.
The [timing checks](engines.md#inspect-the-evidence) use one host clock.
Revisit that assumption before scheduling work across machines.

## D19. Keep Lean declarations and scientific judgements in one record graph

**Adopted for the experiment.** Let researchers write ordinary Lean and
import generated modules when they need Praxic observations. Give every
declaration its own immutable record, including intermediate lemmas. Follow
the elaborated type and proof separately. A [worked example](lean-projects.md)
traces a conclusion through a helper theorem to three workers. Withdrawing
the interpretation leaves the numerical observation and its proof intact.

Two instruments can report the same value. Use distinct opaque readings
and check each exported equality against its own Result. A copied integer
can have a checked agreement without acquiring that history. Importing an
axiom records an unresolved Assumption. Accepting it is a separate decision
with its own reasoning and evidence.

The [tests](../tests/test_lean_project.py) cover equal readings, private
lemmas, missing premises and competing justifications. The original design
wrote one file per declaration. [D28](#d28-batch-records-and-index-direct-links)
keeps the individual declaration IDs and publishes a project's records in
one transaction. Replay still rebuilds the project. Full Mathlib builds
remain untested.

## D20. Separate withdrawing an interpretation from discrediting its source

**Adopted for the core interface trial.** Before this change a file Result
could be retracted and a new one created over the same artifact with new text.
The relabel was fully usable, so the withdrawal had no lasting effect. Equal
bytes from two instruments were also indistinguishable except by record ID.

[File bindings](bindings.md) now name the occurrence behind every file Result,
the imported artifact or the original captured output, so a cache hit shares
its producer. A retraction blocks unacknowledged interpretations of that
occurrence in the same scope. A discredit blocks every interpretation in any
scope, including later ones, and every computation that staged it, following
recorded requests. A reasoned reinterpretation lists the withdrawals it saw.
The [tests](../tests/test_bindings.py) cover relabels, two instruments with
equal readings, cached and fresh re-executions with equal bytes, keyed reuse
after a rename, and typed versus byte-only plan inputs.

The rule is stored as `occurrence/v1` in each discredit. Broader invalidation,
such as an instrument or date range, and lifting a discredit are untested.
Revisit when a study needs either. Revisit the same-scope rule if a legitimate
second interpretation in one scope is repeatedly blocked.

This rule also applies to previously recorded files. A relabel in the same
scope that once supplied support can now be blocked by an earlier withdrawal.
Praxic applies the current rule when reading the original records and leaves
the recorded proof and evidence untouched.

## D21. Check a selected argument at an independently supplied pin

**Adopted.** The same aggregate finding survived through an alternative proof
that omitted checks of the individual components. A single supported flag
could therefore answer the wrong question. [Review](core.md) distinguishes
a statement, a particular proof or application, and additional required
findings. Each root has its own support calculation at the same pin. Preserve
the cost of checking all upstream alternatives in the selected replay scope.
A fresh check of a recorded rejection can pass an audit while failing the
support gate. See the [gate controls](../tests/test_core.py).

New authored assumptions start unresolved. Old records retain their historical
trust rules and reviews mark that dependence. An explicit decision costs an
extra record and keeps copied explanations from silently authorizing a new
premise. Revisit these defaults after comparing independent reviewers on the
same cases. Record pins authenticate neither the sender nor later history.

## D22. Recheck individual readings and derive the handoff index

**Adopted.** Forty measurements selected from one source reproduced the
original reading IDs. A keyed table gave 252 individual readings from 84
triples, and a second Lean check on the exported copy confirmed the reduction.
Recapturing a CSV under another name once let it certify its own coverage.
Require a separate roster with a different occurrence and digest. This rejects
identical copies even if acquired independently. A differently encoded copy
can still pass. Revisit this rule if a study requires authenticated inventory
provenance. Keys and arithmetic alone cannot expose a
mislabeled timer. Require a trusted source digest when exact bytes matter.
A new selection originally published its group last. Under
[D28](#d28-batch-records-and-index-direct-links) the members and group
become visible together. Cache verified data within one request and
recheck in the next. See [selection tests](../tests/test_selection.py).

A comparison from a cache hit remained usable after its original output
was discredited because the table only checked its plan. Follow the actual
producer’s inputs and selected outputs even when this requires reopening
the run. Revisit the cost if repeated comparisons slow down review.

A full archived inventory can contain unrelated or sensitive material. Warn
before export and rederive the human and machine summaries from the copy.
Partial exports and compact representations of very large proofs remain
untested alternatives. Revisit them if repeated studies show that full transfer
or rechecking each scalar is impractical.

## D23. Bind Lean targets and groups in a versioned export

**Adopted.** Rewriting a goal with aliases failed when the corresponding
premise used the opaque symbols. Export version 2 adds restatements over
the aliases and derives list and triple equalities from each member. It
also offers the target proposition by itself for repairs. The kernel checks
the match to a target or its negation. An unsuccessful tactic has no such
meaning. See the [exchange tests](../tests/test_exchange.py) and the
[negative control](../tests/test_core.py).

An imported target can require carrying earlier modules, including unrelated
declarations. The [export](exchange.md) lists these files. Existing exports
keep their original rendering so their recorded bytes remain checkable.
Revisit module extraction if the carried files repeatedly prevent sharing.
Extracting isolated declarations without changing their meaning is untested.

## D24. Keep the public Python client in the evidence package

**Adopted.** A top-level `praxic` package shadowed the separate runtime
installed for the four-mesh trial. The trial failed while importing the
runtime's benchmark module. With `from praxic_evidence import client as px`,
both imports worked in one interpreter and the local run matched the
independent handoff. The longer import keeps ownership of the two packages
separate. Revisit it if the runtime moves to a different namespace. The
command remains `praxic`.

## D25. Check workflow performance against independently observed work

**Adopted for evaluation.** The Q4 field review found a completed allocation
with zero timing tasks. In the [local comparison](../examples/workflow_evaluation/README.md)
both complete runners returned the right files on a warm request without
launching a payload. A success code alone cannot distinguish those cases.
Use an independent task inventory, output calculation and launch journal.
Keep correctness gates separate from timing, idle capacity and effort.

The journal adds I/O and assumes trusted code on one host. The virtual
allocation trial gives repeatable resource and loss scenarios but cannot
establish multi-host recovery. Revisit the measurements when a real cluster
trial can compare worker histories against independent allocation accounting.
No backend selection follows from these checks.

**Cluster evaluation target.** Require [Poisson's pool and resource
capabilities](../examples/workflow_evaluation/README.md#cluster-requirements)
for a replacement. Eight local Poisson workers completed 72 tasks across
55 final branches. The eight-job cluster limit makes it important to let
each worker handle many tasks. Doing so adds coordination and recovery
work. Compare scheduling quality and maintenance effort after gathering
results, without preset weights or performance thresholds. Revisit the
target if allocation limits or representative workloads change. See
[D34](#d34-share-allocations-and-publish-evidence-locally) for the first
native pool trials.

## D26. Keep one evidence graph, one Lean route and one runner

**Adopted.** Three generations of the same ideas lived side by side. The
calibration records (`claim`, `measurement`, `audit`, `justification`,
`verdict`) had their own rules and edge orientation, and the science review
rewrote the shared dependency index in place to fit its newer records. Lean
proofs had three routes: sealed calibration targets, a fixed challenge and
solution checked by Lake's comparator, and imported Lean projects. Six
manager receipt verifiers and four Slurm bridges stayed after
[D17](#d17-run-new-file-graphs-with-the-praxic-scheduler) chose the local
runner. Every change to the science graph had to be checked against all of
them.

The [native pool](#d34-share-allocations-and-publish-evidence-locally)
extends the Praxic runner with a second scheduling mode. The retired
manager adapters remain archived.

Keep only the science records, Lean projects and the local runner:

- `graph.View` orients every edge once, from small tables of annotation,
  argument and supersession kinds plus the Lean declaration edges. Nothing
  rewrites the index after it is built.
- `science prove` writes a one-theorem module over an export of the target
  and its premises and imports it as an ordinary project. It is a shortcut
  onto the project route and records the same project, proof and
  justification. A rejected term is kept only as a diagnostic attempt.
- Local scheduler receipts are the only receipts the runner checks. Saved
  plans from other managers stay readable and can still be configured into
  a local plan.

The package lost 3,400 lines net. The Poisson trial still gets two accepted
proof chains, an alternative proof and a negative control that Lean rejects
with its `decide` diagnostic. Withdrawal and restoration propagate as before.
Shortcut proofs now report each reading's role from Lean's elaboration, such
as a value equality or a symbol in the type. Every premise passed to the term
still counts as used. New replay tests copy a
recorded proof chain onto edited project files and check that replay reports
an inconclusive build or a report mismatch and withdraws the support.
Afterwards the suite passed 335 tests without Lean and 383 with the Lean
4.37.0 release, with no failures.

The cost: on the five-case Poisson trial, measured once on one host while
other tests ran, the old comparator route took 8.3 seconds and wrote 27
records (30 KB). The project route took 14.7 seconds and wrote 986 records
(730 KB), 953 of them per-declaration records that every project import
creates. Records written by the retired code stay in the store untouched,
but this version cannot check them: claims, verdicts, sealed targets,
`science_proof` and `science_binding` records, handoffs built on them, and
runs and comparison tables from the retired managers. Check those with
revision d50d0d5. The Poisson trial harness in its separate checkout still
gates solves with the retired claim records, so `study.sh` needs that
revision until the harness is ported. Saved verdicts stay out of the
inventory digest so earlier pins still match. Status, brief, review and trace
report an `archived` notice counting such records, so a reader of an old study
learns that it holds proofs or runs this version cannot check.

Revisit the declaration records if proof-heavy studies make the store or
import time a bottleneck, for example by sharing library declarations across
projects. Revisit a second runner only under the conditions in D17.

### D26 follow-up. Compile the verifier and replay the local module list

**Adopted.** Each project used to interpret the same inspector, and
`leanchecker` walked the entire library search path for each module prefix.
Compile the installed inspector in its own sandbox, keep one executable
in Python process memory and set `LEAN_SYSROOT=/lean` inside the sandbox.
Rebuild each distinct project from source. Use its build order to replay
every local module, even those unrelated to the requested theorem. Keep
kernel replay and dependency inspection in separate processes. The
[project guide](lean-projects.md#what-replay-checks) describes the boundary
around trusted libraries.

On one Linux host under WSL with Lean 4.37.0 and Python 3.14, the median
five-case Poisson trial fell from 15.50 s on `8b3fae0` to 9.66 s. Replay of
the downstream statement fell from 13.41 s to 7.60 s. A hand-written pair
of modules with a private lemma, `omega` and `simp` took 3.36 s and 3.04 s
to import, and 3.25 s and 2.91 s to replay. Each figure covers three runs
using temporary stores. Import and replay each started in a fresh Python
process. Timings include helper compilation and exclude interpreter startup.
With the manifest import timestamp held fixed, all 986 Poisson records and
15 blobs matched byte for byte.

This adds a compiler dependency and a small [adaptation of LeanChecker's
`replayFromImports`](../praxic_evidence/Inspect.lean) to review at each
Lean upgrade. Prefer an upstream checker if it can select exact modules.

#### What the study left out

The experimental project verifier on `dm/lean-verification-study` took a
median 2.06 s for Poisson creation plus fresh replay over twelve rounds.
That result combined several changes on generated proofs. These trials
excluded one-time builds, which took 7.36 s for the project tool and
3.22 s for the tuned comparator. The experiments below also excluded
helper builds. Compare times only within each experiment.

**Deferred ideas**

- **Persistent Lean workers.** A compiler and checker stayed alive between
  submissions. Raising the restart limit from 64 to 512 module visits cut
  worker starts from ten to one on a chain of 16 proofs. Median creation
  time fell from 24.79 s to 16.42 s over four rounds, including the benefit
  of fewer recompilations. Sessions needed resource limits, rollback after
  failed builds, restarts to preserve warnings and separate handling for
  crashes and proof rejections. Separate CLI calls cannot share a session.
  Revisit if startup dominates repeated submissions in one process.
- **Incremental compilation across projects.** The same chain made 424
  visits to 49 distinct modules. The longer session compiled each once
  and still ran kernel checks on every submission. A fresh audit started
  empty. Reuse must account for source edits, changes to transitive imports
  and toolchain changes. Each project's goal matches must be recomputed.
  [Group known targets](exchange.md#try-several-proofs-or-group-known-targets)
  in one project. Revisit reuse if rebuilding earlier modules dominates
  sequential work and independent replay reproduces each report after
  edits and failures. See [D23](#d23-bind-lean-targets-and-groups-in-a-versioned-export)
  and the counterexample in [D32](#d32-share-lean-builds-only-within-a-batch-of-drafts).
- **Precomputed type tables.** A worker without a compiler image loaded
  printed types for 534 standard library declarations. Median Poisson
  creation plus replay took 2.88 s with the table and 3.11 s without it.
  Only four of eight planned rounds finished. A stale table can change
  the recorded report even when the kernel verdict is correct. Revisit if
  printing dominates and the current environment can validate the text.

**Rejected for the project verifier**

- **A special path for generated proofs.** The prototype reconstructed
  generated files byte for byte and used a tactic whitelist. Hand-written
  projects and tactics such as `simp` and `omega` took the ordinary path.
  A wider test filter matched the ordinary importer's outcomes and record
  IDs on eleven inputs, including deliberate failures. Both paths would
  need retesting with each exporter or Lean change. Reconsider only with
  a general way to establish which inputs elaboration can observe,
  including custom syntax and other files.
- **Extracting and patching compiler internals.** The build copied fragments
  from four Lean source files and rewrote import and frontend code to reuse
  selected extension state. Source edits can break the build, and changed
  extension semantics can silently change elaboration. The study did not
  isolate a gain from these patches. Revisit import reuse through a
  supported Lean API with checks against ordinary compilation.
- **Saved memory snapshots.** Over eight rounds, median Poisson creation
  plus replay took 2.24 s with a saved image of Lean's `Init` environment
  and 2.50 s rebuilding it. Both variants used precomputed types. Native
  closures tie the image to the exact binary and libraries. Treat it as
  executable code and never load it from a study or handoff. Reconsider
  if initialization dominates and Lean provides a verifiable format.
- **A Lean-specific record cache.** During creation the experiment reread
  project and declaration files and reused validation for identical bytes.
  Poisson creation took 1.85 s with ordinary reads and 1.40 s with reuse
  in one run each. Replay used fresh reads. No support decision was cached.
  A second implementation of record checks risks diverging from
  [D21's inventory rules](#d21-check-a-selected-argument-at-an-independently-supplied-pin).
  The separate storage work on `dm/graph-storage` covers batched publication
  and independent inventory checks in D28 and D29. Revisit validation reuse
  in the store if repeated checks still dominate.
- **Restoring the retired comparator.** The tuned comparator overlapped
  challenge and solution builds, reused library work and ran six checkers
  in parallel. Across twelve rounds on eight cores, median Poisson creation
  plus replay fell from 15.43 s with the original comparator to 2.81 s.
  The checkers verify an implication. Praxic must still establish its
  premises, as in [D12](#d12-check-a-conditional-theorem-separately-from-its-application).
  Maintaining a second route would duplicate work without extending those
  checks to ordinary Lean projects. Revisit as an explicit additional audit
  if a study requires independent kernels and can record which implication
  they checked.

## Other options under consideration

- **Require a separate language for research arguments.** Leave this
  optional while testing whether a new agent can reassess a finding.
  In a local check of [Lara v0.3.8 example S4](https://github.com/ARA-Labs/Lara/blob/v0.3.8/examples/S4/example.lara#L98-L123),
  removing only the link from the audit to the comparison premise
  restored support for the comparison. The audit itself was still
  present. The checker can evaluate a declared dispute, but an agent
  still has to identify the relevant evidence. Start with explicit
  links and versioned assumptions. Test Lean separately for reusable
  deductions. Revisit a dedicated checker if agents repeatedly mishandle
  competing justifications or objections to objections, and measure the
  cost of creating and reviewing its inputs.
- **Infer scientific validity from dependency changes.** A changed input
  can flag affected work. Whether a conclusion survives depends on the
  scientific criterion. Revisit automation for a specific declared check
  with examples of both harmless and consequential changes.

## D27. Test research handoffs across changes of question

Keep the [field studies](../examples/field_studies/README.md) outside the
product. A first researcher installs the local package. Successors receive
a fresh installation and frozen submissions. This separates initial setup
friction from the cost of continuing research. Add a third researcher when
there is a new decision to make, such as ranking additional classifiers by
participant or choosing a controller within a decision-time budget.

Use near-upright balance on a bounded cart. In a development pilot a
linear feedback controller completed 64 of 64 five-second trials with one
newton per unit of inferred disturbance and 38 of 64 with three. Use three
to expose failures. This is a chosen stress level, not a physical conversion.
The pilot used the first 128 training paths, seed 42, discrete linearization
at upright and LQR state weights (10,100,100,1,1,1), input weight 0.01,
with commands clipped at 20 N. Revisit if performance saturates or failures
dominate. Testing swing-up or applying commands after measured delays remains
untested. The current timing comparison only screens candidates by latency.

## D28. Batch records and index direct links

**Adopted.** Keep canonical JSON, record IDs, inventory pins and loose
blobs. Put records in one SQLite database using Python's standard library.
Append each logical group and its lookups in one transaction. Reuse the
last parent check within that transaction. Index kinds, direct links and
workflow run names. Resolve Lean dependencies only within projects reached
by a query. Keep scientific interpretation in the readers.

The storage study at `656ccc5` on `dm/storage-lab` isolated the cost of
syncing each record separately and decoding the project for every query.
For 250 prepared readings and their group, committing each SQLite row
separately took 2.94 s. Committing the same rows together took 36.8 ms.
On 5,000 readings, remembering just the last parent saved 4,999 checks.
Remembering all 5,001 parents saved only one more.

A separate check of the implementation on WSL with Python 3.14 used a
keyed CSV with 5,000 readings, an unrelated study and a cached workflow
step. One run on `8b3fae0` took 67.9 s to select the readings, 944 ms to
review a pinned claim about one reading and 398 ms to withdraw the file and read
its status. Three runs during development took 0.75 to 0.94 s, 18 to 19 ms
and 18 to 30 ms respectively. These timings exclude interpreter startup,
initial capture and independent verification. Other workloads and
filesystems may give different results.

In a separate 135 MB project, 1,024 unrelated notes each contained
128 KiB of text. A pinned review decoded one claim. The Linux process
read counter increased by 386 KB, including the inventory and SQLite
metadata. Independent verification checked the entire inventory in 1.7 s.

**Rejected.** Hashing and loading the database for every local read makes
unrelated studies part of every lookup. Publishing an external fingerprint
after the database commit lets a crash leave a stale fingerprint.
Recomputing the full pin on every append and rebuilding every project's
Lean links on an edit force small writes to process unrelated records.
See [rejected designs](storage.md#rejected-designs) for the failure cases.

**Deferred.** Compression, batching small blobs, caching CSV selections
and reusing derived data within one Lean project could help specific
workloads. Revisit them when storage, publication, parsing or dependency
resolution dominates a real study. See
[deferred optimizations](storage.md#deferred-optimizations) for the
evidence each would need and the [lab reports](storage.md#original-measurements).

Local queries check the records they reach and trust local lookups. A
missing lookup can hide a withdrawal. The inventory pin alone cannot
authenticate an index. Verification and rebuild scan canonical records,
check parents and reconstruct lookups independently of the sender.
An edited handoff with the withdrawal mislabeled and both lookup tables
removed still returned the withdrawal during verification. A process
killed during a batch left only the previous commit after recovery.
Computing a pin still reads all eligible IDs in sorted order. Keeping that
cost on requests for a snapshot preserves existing pins without sorting
and hashing the inventory on every append.

This replaces the loose record format from [D10](#d10-start-with-a-local-recorder-and-evidence-checker).
Opening a legacy project fails with `legacy_store`. Keep using `8b3fae0`
for those directories. There is no automatic conversion. A trace raises
`corrupt` when it encounters damaged bytes. It no longer reports a
project-wide `unreadable_records` list. See [storage and recovery](architecture.md#storage-and-identity).

## D29. Check the inventory once for a support decision

**Adopted.** Use the same private reconstruction as `verify` for
`review --require supported`. The extra full record check is worth paying
when acceptance depends on the answer. Ordinary review remains an indexed
inspection of a trusted local project.

**Rejected.** Relying on saved indexes for a support decision is unsafe
even at the expected pin. Deleting one withdrawal link left the record
IDs and pin unchanged. A review requiring support then accepted a Lean
conclusion whose premise had been withdrawn.

A SQL trace showed two inventory hashes for one ordinary review and three
for a support gate. Resolving a display name and then opening a selection
could also hash the same inventory three times. Reuse the initial view for
name lookup, traversal and selection checks. A name search still scans
record bodies in pages. The first page has no lower bound so even a
corrupt empty ID reaches validation.

For a decision, validate the requested IDs, expansions and support flag
before rebuilding. Keep the checked pin and publication counts only for the
lifetime of the private read-only database. Each finding and replay pass
checks its own evidence. Capture the source file identity before SQLite
opens it. Check for replacement or a concurrent commit on exit, including
when a failed gate would return a report. A change invalidates that report.

The [transaction tests](../tests/test_record_transactions.py) count
inventory scans and exercise replacement, concurrent writes and missing
links. The [client tests](../tests/test_core.py) cover invalid requests
and a Lean conclusion with a withdrawn premise. Revisit the remaining
linear scan if it dominates ordinary reviews in representative projects.

## D30. Run the offline suite by file in CI

**Adopted.** Keep one [unittest suite](../CONTRIBUTING.md) that runs
without third-party packages. CI uses pytest and up to eight xdist workers,
keeping each file together so expensive class fixtures run once. Exercise
text commands through the CLI parser in process. Keep fresh processes for
stdin, binary output, workflow execution, recovery and installed CLI checks.

On one 16-CPU Linux host the original Python 3.14 command took 97 seconds
on a clean copy of `e2ce760`. With bytecode caching, shared CLI helpers and
parallel execution, local runs took 21 to 29 seconds. Limiting the process
to two CPUs took 48 seconds. These runs had different levels of host load.
All 472 test names and their outcomes matched across Python 3.11, 3.12
and 3.14, including 86 optional skips.

Run CI on 3.11 and 3.14 and lint once. This saves one full run at the
cost of missing regressions specific to intermediate versions. Keep
Python 3.11+ support. Revisit the matrix if a version-specific failure
appears, and the worker count if contention makes timing tests unreliable.

On the same host, file grouping with four workers took 19.68 seconds
and eight took 15.62 seconds at `015bedf`. An experiment that scheduled two
tests first by name and grouped classes by their fixture definitions took
12.37 seconds with eight workers (median of three runs). We dropped that
hook because renaming tests or inheriting a fixture could silently change
scheduling. The revised suite with file grouping took 14.26 seconds and
34.02 seconds with affinity limited to two CPUs in single Python 3.14 runs.
Revisit scheduling if a few slow files dominate CI.

## D31. Reuse saved dispatch evidence and test partial reuse on a fixed graph

**Adopted.** Five dispatch tests inspect separate copies of the same
cold, duplicate and warm runs. Copying the saved evidence lets each test
damage its own store without rerunning the scheduler. Keep real processes
for execution, timeouts and recovery. Revisit sharing if a test needs the
original source or scheduler files.

Check launch counts on a four-task graph with one unaffected task. A
separate verifier test substitutes a cached task without changing the
count. The capability suite can now change its random graph or seed
without changing either expectation.

In isolated copies, focused tests detected 13 of 30 deliberately introduced
faults before the extra checks and all 30 afterward. Cases included ignoring
an executable change, accepting a truncated stream, trusting a substituted
task and allowing a payload to finish outside its recorded interval. These
handpicked cases cover cache, dispatch, receipts and workflow evaluation
only.

## D32. Share Lean builds only within a batch of drafts

[D33](#d33-reuse-a-read-only-base-across-draft-checks) extends reuse across
calls and isolates the candidates in a batch.

**Adopted.** [Draft checks](exchange.md#try-several-proofs-or-group-known-targets)
compile the base once for several alternatives. They return compiler messages
and leave no records. Import still rebuilds all local modules and runs the
kernel and inspector. Replay starts fresh too.

A cache keyed by source and transitive imports reused a theorem after a file
read by `include_str` changed. The kernel checked the old elaborated equality
and a clean build rejected the new one. The [regression test](../tests/test_lean_drafts.py)
changes that file after a successful draft and requires import to reject it.
Revisit cross-project reuse only if every input to elaboration can be accounted
for. When goals are known together, a single project already shares a build
without depending on a cache.

On a shared Linux host with Lean 4.37.0, six failed terms followed by a
valid proof took a median 5.22 seconds with repeated imports, 2.71 with
the experimental draft script and 2.79 with the public helper. Six rounds
rotated all three paths. Each started with an exported goal and a prepared
inspector, included fresh final import and produced the same project ID.
Skip drafting for a known solution to avoid compiling it twice.

## D33. Reuse a read-only base across draft checks

**Adopted.** A [Python draft session](exchange.md#adapt-a-proof-after-each-diagnostic)
builds the captured base once and checks each alternative in a fresh sandbox.
The earlier batch let a rejected draft leave files for its successor. Separate
sandboxes prevent that, and a real candidate file supports code that checks
its own path. Import and replay have no access to the session.

In the [prototype study](lean-incremental-study.md), reusing the base paid
off after two failed attempts on a small example. Rebuilding the base from
scratch on any captured change avoids tracking undeclared dependencies.
Keep the session local to one Python process. Revisit the cost of copying
base files if measurements on larger projects show that it dominates.

## D34. Share allocations and publish evidence locally

**Adopted.** The [workflow evaluation](../examples/workflow_evaluation/README.md)
needs thousands of tasks, dynamic fan-out and a cap on jobs. The fixed
local graph and serial adaptive controller each cover part of that work.
Keep the computation identity, staging, capture, cache verification and
scientific records in Praxic. Use a common resource policy for the live
[pool](pools.md) and the simulator. The concurrent allocation cap is a
study parameter. A login process may replenish jobs, but all Slurm jobs
can run calculations and any worker can publish a branch decision.

Keep the transactional SQLite store local. Export frozen materials
and verified reuse candidates before execution. Workers serialize only
the acceptance of small events by atomically linking a file at the next
sequence number. Publish the checked history locally in one transaction
and verify the same record projection from the archive. This avoids
remote database contention. The cost is staging bytes plus a shared
metadata operation per claim, result and heartbeat. By default new cache
entries in another pool become visible at the next preparation. An export interrupted
after recording a submission once left that run ID unusable. A durable
preparation marker now identifies the original snapshot until the plan
is readable by workers. It cannot authorize rebuilding an active queue.
Copying every output for a matching interpreter also made unrelated
dynamic submissions depend on each other's files. Include initial commands,
previous branches of this decision program and explicitly reusable steps.

Validate each transition before the winning link, including the bytes
referenced by a complete attempt receipt. An injected damaged receipt
could otherwise poison all later reads of an append-only journal.
Replaying the transition uses the same checks. Identify an ambiguous
link reply by the inode of the writer's private file. Equal data alone
cannot distinguish two writers.
An interrupted worker can return after takeover. The new token fences its
late result, but cannot undo a second external effect. Automatically retry
only explicitly repeatable work. Keep other uncertain outcomes and their
aliases blocked until investigation.

In an isolated single-host Slurm trial, eight jobs completed a 72-task
graph with 55 discovered leaves while the project was disconnected.
Killing a worker left one failed job and one retry. Under load, using
only the payload estimate to admit work near an eight-second deadline
led to interrupted commands. The first implementation reserved the
largest observed staging, capture and overrun cost for that class,
rounded up to seconds. D39 revises that estimate. This can
leave capacity idle. A loaded repeat completed all 72 tasks without
interruptions. Revisit the estimate if outliers regularly waste allocations.

Cap retry growth and durations inferred from peers at the longest compatible
class walltime. With a 60-second CPU class and a longer GPU class, a CPU-only
task evicted after 45 seconds previously requested 67.5 seconds and could
never run again. Keep the task's own estimate and observed eviction time as
lower bounds, even if they rule out every class.

DelftBlue required an explicit partition and memory per CPU. Keep the
class budget in total MiB and round up only the Slurm request. Two
single-CPU jobs on separate nodes shared the BeeGFS journal. Both ran
commands, including work released on the other host. The login host
used a local disk for SQLite and an offline copy verified on a third
machine. These checks cover a small workload. Network partitions and
metadata costs at scale remain unmeasured. Revisit the transport if
larger trials show lost progress or excessive contention. A network
service for claim ordering remains an untested alternative.

### D34 follow-up. Fail pinned work when its allocation ends

[Placement](pool-placement.md) adds single-node NUMA claims, worker class
targets and `local_to` locality. A NUMA claim needs a class promise,
`numa_cores`, because the planner must decide which class to request
before any allocation reports its layout. Without a promise, an
unsatisfiable request would keep spending the allocation budget. A worker
that breaks the promise refuses to join. The cost is a refused Slurm job
on sites that do not keep allocations on one node. CPU choice is a fixed
best-fit rule, so the offline verifier can recompute every claim.
[D39](#d39-verify-recorded-allocations-independently-of-scheduling-choices)
later separated verification from the live picker.

A task pinned with `local_to` fails when its allocation drains, exits or
is lost. Rerunning a successful upstream could repeat its external
effects, and running elsewhere would ignore the unstaged state the pin
stands for. An idle pinned worker stays only while other work runs or a
job is pending, so two idle pinned workers cannot keep each other alive.
Local tests modelled two NUMA nodes by replacing the sysfs layout, killed
an upstream worker and checked the moved and spread receipts offline.
DelftBlue workers also recorded single-CPU NUMA placements. Revisit the hold
rule if pinned work is often lost to idle retirement on real clusters.
An automatic upstream rerun for `repeatable` tasks remains an untested
alternative.

### D34 follow-up. Launch multi-node commands as steps from the batch host

A multi-node worker is one Slurm job of the class's node count. Its worker
stays on the batch host and starts each multi-node command as an exclusive
`srun` step with one rank per node. Decisions run on the batch host. The
alternatives were one worker per node coordinating through the journal,
or one job per command. The first needs a cross-node barrier in the
journal before every launch. The second pays the queue delay for every
command and loses the shared queue. Exact node counts keep single-node
work off expensive multi-node allocations.

The request keeps the command's executable and `argv` and adds the rank
shape to its conditions. `srun` is pinned and recorded beside the
identity. Ranks receive only the request environment plus Slurm, PMI and
PMIx variables, so settings a program needs appear in `argv`. Revisit the
allowlist if an MPI runtime needs another scheduler-provided variable.
The fake Slurm tests include a missing rank report and a timed-out step.
A two-node Open MPI reduction on DelftBlue returned the expected sum
through PMIx. In a separate two-node job, forced cancellation after both
ranks reported left a cancelled Slurm step and an empty staging directory.
The fake Slurm tests also kill a payload wrapper independently of its job.
Remote memory accounting and multi-node GPU steps remain untested.

## D35. Keep the local runners and use native pools for distributed work

The fixed local file graph has per-node locks and a small execution
contract. The ordered workflow lets an interactive Python loop decide
what to do after each result. Keep both. Use the native pool when workers
need to discover branches, share allocations or continue after a worker
ends. All three expose results through the project. Saved experiments
can now name a pool and preserve its frozen decision program.

The separate `dm/workflow-parsl` prototype uses long-lived workers that
execute Parsl apps. The native worker uses the standard library and
Slurm tools and replays claims from a shared file journal. Keeping
execution here avoids adding a runtime dependency on compute nodes and
keeps admission and offline verification on the same state transitions.
The cost is maintaining process supervision, placement and recovery.
There is no matched performance comparison. Revisit this choice if
an equal-budget comparison shows a substantial reliability, maintenance
or throughput advantage for the Parsl implementation.

The [DelftBlue trials](../examples/workflow_evaluation/README.md#native-results)
exposed an early drain when a worker joined between Slurm checks. Cache
the submitted job records, then subtract workers in the current journal
prefix every time work is offered. Caching the resulting count let an
allocation hold two places. The resumed trial reached eight active
workers and finished every remaining command once.

Record budget changes and cancellation as events so an old snapshot
retains the limits it actually saw. Reserve compute and capture capacity
before launch. This can serialize work near a limit, but a lost process
cannot silently restore spent capacity. Sharing across submissions is
opt-in because the producer queues must remain accessible and recovery of
an uncertain command needs its original journal. A checked prefix lets a
follower publish first. Revisit this retention cost after measuring large
overlapping studies. A shared transactional service remains untested.

The experimental native plan and receipt now include placement, budget
and partial-publication fields. Use revision `c71f6f8` to inspect queues
from the previous trial. Existing research data is left in place.

## D36. Recover shared work and account for each active claim

Killing a producer between ticket creation and its journal entry left a
follower waiting indefinitely. Let a waiting worker recover the producer
in the producer's own journal. That preserves the order of ownership and
the evidence for a completed command. A follower must have write access
to every queue in the group. A lost non-repeatable command can still
require investigation. Revisit this arrangement if studies need to share
results across trust boundaries.

The original budget reservation could assign the entire capture allowance
to one tiny command and then prevent a decision after an exact fit. The
new journal grants additional time or bytes only to a current claim.
Divide scarce compute time across ready work, return unused time at
completion and reserve scarce storage before each write. An exact fit
leaves decisions and lookups eligible when they have enough resources.
This adds journal traffic and the initial time share can be too short
when tasks have very different costs. Revisit the split with measurements
of deadline failures and metadata cost on larger studies.

An allocation that records a hit cannot supply the producer's private
state. Resolve local children to the original execution in this queue
and fail if there is none. Automatically rerunning a producer might
repeat external effects. Recovery of a whole repeatable group remains
untested.

The experimental receipts now include reservation grants, references
to Spack locks, worker interpreter paths and per-rank observations.
Use revision `16483b7` to inspect the earlier trial. No existing research
data was migrated.

### D36 follow-up. Keep recovery safe across clusters

Two concurrent step cancellations under a slow fake controller ran
serially and stopped the worker's heartbeats. Signal every payload
promptly and wait for cleanup outside the journal loop. The main thread
keeps ownership of journal writes and does not release a claim until its
cleanup finishes.

Slurm job numbers can refer to unrelated jobs on different clusters.
Only a committed loss and a matching cluster name authorize a recovering
peer to cancel a step. [D40](#d40-keep-native-receipts-verifiable-across-retries-and-handoffs)
also allows explicit cluster routing and retries after failed cleanup.
An unknown cluster can delay cleanup until a peer
on the producer's cluster recovers or accounting confirms the end. For
shared submissions with a replacement job, polling adds a ledger write
while Slurm confirms that the job is queued. This lets a follower wait
through queue delays and still detect abandoned submissions. Revisit
that cost if scheduler polling dominates filesystem traffic.

### D36 follow-up. Make room for renewals and handle discarded producer queues

With six core-seconds available, a newly released child took all the
returned time. An older two-second reservation expired even though the
commands needed less than five core-seconds in total. Share returned
time with unfinished claims whose deadlines were shortened. The same
four commands finished in three local trials using about 4.86 core-seconds
each. A parallel pool also reserves small captures on demand even if
only one task is ready. This can add journal writes for a serial chain.
Revisit the estimates if those writes or short renewals dominate runs.

A deleted producer directory used to crash the next worker that found
its ticket. Store the producer's permission to repeat in the immutable
ticket. Without both parties' permission a missing queue leaves an
uncertain outcome. This assumes trusted writers and does not replace
retention of a queue needed to publish a result. Revisit the protocol
if sharing must outlive the group of concurrent submissions.

The journal reader derives initial reservations from the plan and the
event order. Use revision `5b56999` to replay budgeted trials made before
this change. No queues were rewritten.

Reusing a discarded queue's path for another submission also left a
stale ticket. A follower with a cached journal tried to append events
from the new submission to its old history. Check the immutable plan's
file identity before each lookup and reopen the plan when it changes.
The extra metadata read avoids decoding the full plan on every poll.
Revisit the check if shared filesystem metadata costs become significant.

## D37. Defer the remaining Poisson scheduler and workflow comparisons

The [local workflow checks](../examples/workflow_evaluation/README.md)
at Praxic `adf232b` and a locally modified Poisson `44ec91d` produced the
same 72 commands and 55 leaves with eight workers. Both runners recovered
from worker loss in their respective tests. These checks establish basic
behavior. They do not measure throughput or memory pressure at cluster scale.

**Large declared outputs (resolved in D38).** A native command producing
exactly 16 MiB succeeded. One extra byte caused `output_error`. Of 2,131
HDF5 files in the local Poisson results, 137 exceeded that limit. The
largest was 40,769,438 bytes.

**Deferred work**

* **Memory pressure.** Keep peak-based reservations and bounded OOM
  retries. Poisson also uses input-size predictions, live pressure
  sampling and preemption. Revisit if representative runs show avoidable
  kills or idle capacity. Preemption would need safe retry rules.
* **Workflow authoring.** Keep explicit tasks and recorded expansion
  decisions. Revisit lazy futures, branch selection and automatic
  parameter discovery when porting a branching study reveals repeated
  orchestration code. Preserve the ability to inspect decisions offline.
* **Cache lifecycle.** Defer automatic eviction and pinning. Revisit
  when retained data strains a study's storage budget and there is a
  way to distinguish disposable copies from evidence needed for replay.
* **Short-task overhead.** Keep the current staging and verification
  path. A single seven-stage warm run took about 189 ms in the native
  pool and 11 ms in Poisson. Repeat in alternating order and separate
  startup, staging and verification costs before optimizing.
* **Cluster comparison.** Defer a matched DelftBlue study until both
  runners can handle its actual outputs. Use the same allocation limits,
  inputs and failure scenarios. Compare verified results, utilization,
  wait times and total cost before choosing a runner on performance.

## D38. Stream declared files and budget actual capture sizes

D37 found that the diagnostic buffer size rejected real research files.
The old implementation read complete files into memory, estimated storage
from the same constant and loaded every output before calling an expansion
function. These choices made file size part of scheduling and replay.

Remove the 16 MiB declared output, 64 MiB input/import, 256 MiB combined
input and 1 GiB executable ceilings. Hash files incrementally. Stage private
copies and check their digests before use or publication. Expansion functions
can inspect names without loading data and stream selected outputs with
`copy_to`. Explicit requests for bytes still allocate the whole file.
Keep 16 MiB per diagnostic pipe because these buffers reside in memory
and commands can emit diagnostics indefinitely.

Use the optional pool storage budget to grant each capture its measured size
before writing. Lost or failed captures can spend all granted bytes. This
costs journal operations and permits tasks to run before discovering a
shortfall. It also avoids guessing output sizes to reserve space. Scratch
files and temporary copies still require disk space. Revisit reservation
hints if late failures waste significant compute time.

A local test combined the eight largest Poisson HDF5 files into a
326,155,504-byte artifact under a 192 MiB address-space limit per process.
A downstream command reproduced an independently computed SHA-256. The
cold pool charged exactly the file and 64 digest bytes. Warm reuse charged
zero. Import, ordered copying and replay from a rebuilt store also passed.
The test checked byte transport only. A separate 1 GiB plus one byte sparse
executable matched the digest from `sha256sum`.

Requests now pin diagnostic and file limits separately. This changes cache
keys and pool replay. Use revision `8786cd3` for pre-change queues and
receipts. Start new runs for the new contract. No records are migrated.

### Other limits reviewed

**Follow-up.** D39 resolved the expansion and CPU limits. [D45](#d45-separate-evidence-validity-from-execution-resources)
resolved the plan, source, file count and argument limits. The table below
records the behavior at the time of D38.

The following thresholds have no justification I could find in the decision
log. Keep them pending measurements. Alternatives below are untested.

| Existing behavior | Reason to revisit |
| --- | --- |
| Expansion decisions get 30 seconds and reserve at most 64 MiB. The reservation does not enforce memory use. | If analysis of large files times out or oversubscribes memory, give decisions explicit resource requests. |
| Ordered plan JSON and native expansion source each have a 1 MiB cap. Native plan JSON lacks the same check. | Measure large generated plans and parser memory before choosing a common metadata policy. |
| Requests limit file counts to 1,024 and command lines to 4,096 arguments and 1 MiB. | Test high fan-in workflows and Linux launch failures before changing these checks. File counts still affect metadata even with streaming. |
| The payload accepts up to 65,536 CPU cores. | Compare with actual allocation and affinity constraints before relying on this ceiling for validation. |

Step and task budgets, retries and worker walltimes already have caller
overrides. Keep these separate from fixed implementation limits. The
remaining Poisson comparisons in D37 stay deferred.

**Fail-fast evaluation.** Under concurrent suite load the live check once
observed `good_child`. A fixed delay on `good_root` cannot establish when
the other worker committed the failure of `bad_root`. On hosts with two
workers the native fixture now releases `good_root` only after observing
that commit. A single worker cannot race its own completion handling.
The independent payload journal still checks for forbidden launches.


## D39. Verify recorded allocations independently of scheduling choices

**Adopted.** Pool plan version 2 pins the thread variables, diagnostic limit,
grace period and default time and memory settings. Claims include their
timeout, memory, CPU and device assignments. Check these against the task,
free resources, NUMA layout, deadline and study budget. Replay never needs
the current CPU picker, learned memory estimate or timeout sharing formula.
Slurm records the launch transcript and checks its allocation contract
separately from the code that formats new commands.

A slow command previously reduced every subsequent task's walltime on
that class. Subtract the measured command duration to estimate wrapper
costs, then halve the old estimate at each successful observation. Keep
that estimate in live planning. A task may specify its own expansion
timeout and memory. Validate CPU counts against the actual assignment
instead of a fixed 65,536-core ceiling.

**Coordination.** Workers renew one lease by atomic rename. A peer can
only expire the generation whose silence it measured. Incremental journal
readers serve local and Slurm controllers and their budgeted commands.
A private socket carries deadline extensions and one combined storage
request after capture sizes are known. Keep hard caps because a soft
admission check could allow all concurrent tasks to spend the same bytes.
The submitter and local launcher still need one host with working file locks.

**Reuse.** A cache filter bounds which previous outputs are staged. Publication
checks inputs, captures and actual hits once per storage location and operation.
Followers retain producer events in incremental chunks and publish one
prefix per producer. Order shared executions by task dependency so even
reciprocal queues can publish together in one transaction. This costs
scratch space, but accepted results survive producer cleanup. Same-allocation dependencies still require a declared
input. Only the producer's actual worker may satisfy them. Allocation
retention is a live scheduling choice and never supplies scientific evidence.

**Compatibility.** Inspect experimental version 1 pool queues and receipts
with their producing revision (for the final native prototype, `b18acb4`).
Earlier local records keep their original single-limit identity. A cold
and a cached graph written by `main` at `e8271fc` both passed inspection
with the new reader. No existing records are rewritten.

## D40. Keep native receipts verifiable across retries and handoffs

**Evidence.** A partial run exposes successful steps and carries every
capture required by its journal. This includes failed commands in an
automatically imported producer snapshot. Republish older partial runs
that lack those references from their original queues. A retry owns its
own request, even if it ends in a cache miss. Check candidate producer
snapshots independently so a damaged sibling cannot invalidate an
otherwise complete comparison.

**Sharing.** Retain live sharing as an opt-in way to avoid duplicate work
before publication. It costs extra copying and requires trusted, writable
queues. Use ordinary published results when that trade-off is unnecessary.
A follower records a history chunk only after copying all referenced
bytes. Read Slurm accounting against a stable journal prefix and recheck
producer publication under the study lock.

**Budgets.** Keep the grant channel for hard limits on core-seconds and
captured bytes. A command can outlive its estimate, and concurrent writers
can otherwise each spend the same free space. Offer released time early
and record the deadline the command actually used. Missed renewals follow
the bounded retry policy. Derive the walltime limit from the allocation
for both commands and decisions. A decision interrupted by that limit
can retry with the same command outputs, even if its late result is
available during recovery. Scratch space still requires a filesystem quota.

**Placement and recovery.** Preserve NUMA capacity across backfill and
consider remaining walltime when checking pinned tasks. Local launchers
identify each child by its assigned worker token. The first controller
claims one host so ledger locks only need to work there. Target the
recorded Slurm cluster, use event order across clock changes, and request
step memory per node. Retain reports after a failed cancellation and
drain the affected allocation. Peers can retry cleanup without blocking
their leases.

A two-node DelftBlue MPI job verified the memory rule. Its four-core,
1000 MiB allocation per node used 250 MiB per CPU for the batch request.
A one-core step requesting 512 MiB per node ran on both nodes, returned
the expected reduction and passed offline inspection.

## D41. Preserve uncertainty when a retry or diagnostic capture cannot proceed

A manual retry used to replace an unknown outcome with a failure or
cancellation even when the pinned allocation was gone or the study
could no longer fund an attempt. Check eligibility before appending
the decision and during replay. In a `fail_fast` pool, a permanent
failure or an ineligible retry elsewhere prevents all work from resuming.
Check every failure before accepting a retry in that mode. Keep cache
lookups available where the plan permits them. The lifetime allocation
count can still be extended. Inspect older journals with impossible
retries using the revision that wrote them.

A denied storage grant for diagnostics must leave the interruption visible.
Keep the reason in the receipt and omit the streams without spending any
bytes. A declared file changing size during capture after a successful
exit is an output error. A storage system error still propagates separately.

A temporary gap in lease visibility cannot prove worker loss. A peer
checks once per sweep and requires a full interval of continuous
observation before expiring a generation. Repeatedly unreadable markers
report corruption without taking ownership away from the worker.

Slurm reproduction and cgroup discovery now decode the same octal escapes
in Linux mount paths. This keeps a non-ASCII mount name from hiding a
shared filesystem under a local parent during the evidence copy check.

## D42. Keep retry decisions and native execution identity stable

Adding a variable to the foreground capture environment made a published
native run fail verification. Versions 2 and 3 of the native format use
the same fixed base environment, `LC_ALL=C` and `PATH=/usr/bin:/bin`.
Worker launch, command checks and replay use that definition. Changing
those values requires a new execution contract. An archived version 2
fixture from `e266246` checks the original record IDs and retry projection
even when foreground defaults change.

A scheduling probe can afford to miss. Authorizing an investigated retry
has different consequences. With four bytes of capture capacity, a seed
and an interrupted command consumed two bytes each. Caching just the
seed let the operator authorize a retry that could never start. The
result then appeared cancelled. Version 3 ties each authorization to the
last attempt token and checks for a candidate specific to the task when
the budget cannot fund a command. Version 2 decisions without a token
keep their original interpretation for replay.

An exact key can exclude valid results when a different worker observes
a different library or device. A command line alone admits unrelated
inputs. For variable identities the queue stores a second digest retaining
the fixed inputs, requested observation names and device count. It permits
a lookup only. A hit still requires the full policy check. A shared ticket
can appear after authorization, so an opted-in content lookup can proceed
without a local candidate. If the retry ends before execution or reuse,
the original uncertainty still protects followers from duplicating work.

Keep one reducer for the journal. Allocation constraints and process
receipt checks depend on recorded facts. Live readers learn estimates
only after a transition commits. The archive reader can verify the same
event stream without constructing those estimates or collecting probes.

## D43. Defer locking around SQLite journal inspection

**Interim fix.** SQLite can unlink `records.db-journal` while Praxic
checks its path before opening the database. On Linux tmpfs, three
immediate retries still produced three false `unsafe_path` errors in
183,600 inspections during concurrent writes. A regular file with zero
links tells us the old journal disappeared. A replacement may already
occupy the name.

Recheck that name immediately, then after 1, 2, 4, 8 and 16 ms if it
still reports zero links. Apply the usual [file checks](../tests/test_store.py)
to any replacement. If the check never resolves, stop with `io_error`.
A repeat stress run passed all 307,400 inspections. The delay gives the
writer time to finish, but cannot guarantee progress.

**Deferred.** Revisit a shared lock for inspection and an exclusive lock
for journal removal if these errors recur under normal workloads. First
check lock ordering across initialization, commit, rollback on close
and crash recovery. Measure how long readers wait during large batches.
An advisory lock only coordinates clients that participate.

## D44. Run field studies serially and allow parallel jobs within each study

Orbit and Pendulum depend on host timings. The coordinator waits for each
case to finish by default. Separate coordinator invocations can still overlap.
The launcher no longer sets BLAS, OpenMP or Lean thread counts. Those settings
limited inner parallelism while leaving workflow job counts independent.

In [Electricity](../examples/field_studies/team.md), two first-stage researchers
share a starting commit but have separate Git databases. This keeps unpublished
refs private at the cost of transferring bundles.

An earlier smoke test split 16 logical CPUs evenly. Both sandboxes reached
four overlapping jobs with sleeping workers, but the fixed split prevented
researchers from choosing how to share capacity. Both now inherit the
launcher's CPU affinity and negotiate resource use through the arbiter.
Log initial affinity separately from observed job counts. A researcher
can narrow placement or defer heavy work while the other trains a model.

Real training load and research usability remain unmeasured. Revisit placement
if nested threads cause contention, memory pressure prevents concurrent fits
or workflow records show that the forecasts rarely overlap. Reconsider a
shared lock if independent suite launches disturb timing measurements.

## D45. Separate evidence validity from execution resources

**Adopted.** A fixed threshold that rejects research work needs a named
failure it prevents, evidence for the value, a boundary test, a documented
error and a condition for revisiting it. Say whether it governs evidence
validity, resource use or display. Mark provisional values as such. A
replay check must agree with the writer independently of Python settings.
This supersedes the pending thresholds in D38. D39 already replaced the
fixed expansion requests and CPU ceiling.

### Removed limits and observed failures

* A selection with a 131,073-character field could pass in one interpreter
  and fail in another. Praxic now parses the documented CSV dialect in
  blocks. Temporarily changing Python's CSV limit would affect other threads.
  The parser matched strict Python CSV on 97,656 short inputs. Copying to
  verified scratch first costs disk space and an extra pass. A 32 MiB input
  with wide unused fields peaked at 2.26 MiB of traced Python allocations.
  A filtered scan selected row 1,000,001 in 2.24 seconds. Remove the old
  input row ceiling and the separate 100-digit CSV integer key ceiling.
  Keep validating skipped fields and cap the number of retained results.
* One 4,096 × 4,096 × 4,096 roster would generate over 68 billion keys.
  Check the product against the maximum possible complete selection before
  expansion. Refusal took 0.11 seconds and 1.37 MiB of traced allocations.
  Counting header names once took 0.15 seconds for 200,000 columns.
  Sample errors instead of building every missing-key label.
* A native workflow with 10,000 distinct inputs summed them to 49,995,000
  and passed offline inspection. Its plan occupied 891,937 bytes and its
  request 940,995 bytes. Linux ran 4,097 short arguments but rejected one
  140,000-byte argument on a 4 KiB page host. Remove the 1,024-file,
  4,096-argument and 1 MiB command, ordered plan and expansion source
  checks. Linux decides at launch with the actual environment. Report
  `E2BIG` without retry. Plans and source still need memory. Revisit
  manifests if staging or metadata costs dominate high fan-in runs.
* Manager diagnostics read only a regular log's tail. Capturing two
  16 MiB streams with scratch spill used 2.9 MB of peak traced recorder
  allocations. The child RSS measurement excludes the wrapper. A tmpfs
  scratch directory consumes memory even when Python allocations stay low.
* Shallow Poisson verification checked 128 MiB under a 96 MiB process
  address-space limit. Deep checks stage one file at a time and still need
  numerical arrays in memory. Both paths agreed on five archived meshes.

### Observable changes and operating costs

* **Record reads and writes.** Count JSON containers from the root, skipping
  brackets in strings, before invoking the recursive decoder. Convert large
  integer tokens through exact decimal arithmetic. This preserves canonical
  bytes and Lean literals even when Python permits only 640 digits. Neither
  the CSV reader nor the integer codec changes process-wide settings.
  Readers reject excessive nesting or integer length with `invalid_json`
  for record JSON. Writers refuse unrepresentable values with `invalid_value`.
* **[Selection](selections.md).** Allow temporary space for the larger of
  the CSV table and CSV roster. A failed copy reports `io_error` and cannot
  publish partial results. The reader retains keys and requested cells,
  which can themselves be large. Review caches four table and column
  combinations. Different columns can require another scan. Selection
  refuses more than 10,000 readings before roster expansion. A roster
  exceeding 10,000 keys reports `invalid_roster`. Coverage still requires
  exact agreement. For mismatches the message gives counts and the details
  sample up to 1,000 missing and 1,000 extra keys.
* **[Launch](workflows.md) and [preview](bindings.md).** Remove `max_files`
  from the preview response. Linux counts the environment and imposes both
  per-string and aggregate constraints that depend on the execution host.
  Local launches report `launch_failed` for `E2BIG`. Check step stderr for
  a remote rank. Pass long lists through a staged file. Operators must
  still provide enough memory to parse plans and compile expansion source.
* **[Diagnostics](pools.md).** Spill retained pipe prefixes to temporary
  storage before the combined capture grant. The storage budget charges
  retained bytes at capture. Scratch space is additional. Stream overflow
  still makes an otherwise successful workflow step an `output_error`.
  Look up stderr by execution and verify its entire digest while keeping
  only the excerpt. A symlink or pipe at the manager log path produces a
  diagnostic error. The log excerpt never establishes scientific support.
* **[Poisson verification](poisson-check.md).** Shallow checks hash every
  HDF5 byte and keep the eight-byte signature. Deep checks open a verified
  private copy, so allow scratch space for the largest HDF5 file in addition
  to memory for numerical arrays. Neither path modifies the evidence store.

### Retained limits and reasons to revisit them

These are local measurements, not guarantees of performance. Allocation
figures from Python tracing exclude native allocations and kernel caches.

| Boundary | Reason and review condition |
| --- | --- |
| 256 nested JSON containers and 4,300 digits per stored integer | Bound parsing and conversion before host stack size or Python integer settings decide validity. A 700-digit record previously failed at a Python setting of 640. The range covers the largest supported scaled reading and Python's usual 4,300-digit range. Revisit for a concrete deeper document or larger exact result. |
| 1,024 decimal coefficient digits, absolute exponent 2,048 and scale up to $10^{1024}$ | Bound exact arithmetic and expansion of short exponent notation. Converting 100 boundary values took 0.009 seconds. Reassess the combined output size before extending any factor. |
| 10,000 readings, 16 key columns and 4,096 values per list | A narrow preview grew from 2.1 MiB at 1,000 readings to 20.6 MiB at 10,000. Each reading embeds its key and selection metadata. Keep the width and list limits provisionally until a wider workload measures publication and replay costs. A complete roster needs at least one reading per key. |
| 128 direct premises, 16,384 proposition characters, 128 nested parentheses and 1 MiB generated proof module | Provisional bounds on the short proof interface and repeated validation. Resolving 128 simple premises took 0.040 seconds. Tokenizing a full-length proposition took 0.039 seconds. Wrapping a near-limit term used 4 MiB of traced allocations. These measure Python processing only. Revisit with a real larger proof and compiler measurements. |
| 16 GiB virtual address space per Lean process | A small Lean 4.37 import mapped about 9.74 GiB at 1.43 GiB RSS. 4 GiB failed the inspector build and 12 GiB failed broader fixtures. 56 Lean tests passed at 16 GiB. Keep lower inherited limits. Revisit with larger projects or another release. Aggregate resident memory needs a host cgroup. |
| 90-second default Lean deadline, 64 MiB per file and 512 MiB temporary filesystem | Bound runaway work and scratch writes independently of memory. Review against representative compile times and generated files. |
| 16 MiB per diagnostic pipe, spill above 64 KiB, excerpts of 4,096 bytes and 40 lines | Bound retained diagnostic storage, buffer one pipe read and keep failure reports small. Revisit if diagnostics become research data. Declare those as output files today. |
| 4 MiB Adiak snapshot | Bound a process-supplied metadata document. A synthetic 4 MiB text value took 12 MiB of traced allocations to read and decode. Revisit with a larger real library inventory. |
| 4,096 path bytes, 255 per component and 256 characters per capture token | Keep staged names within the local Linux path conventions and request identifiers small. Host filesystems may impose tighter limits. Revisit for a new filesystem or token format. |

Explicit job, timeout, retry, allocation and storage budgets remain operator
choices. Uniqueness, provenance, digest, scope and completeness checks still
apply regardless of scale. D39's historical receipt identity remains intact.
No existing data is rewritten. Old documents deeper than 256 containers or
records written with a relaxed integer setting beyond 4,300 digits require
their original reader.

### Verification

The offline suite ran 870 tests on each of Python 3.11 and 3.14, with
775 passes, 95 skips and no failures per version. A separate 107-test
subset ran with `PYTHONINTMAXSTRDIGITS=640` on both versions, with 97
passes and 10 skips each. Real Lean 4.37 and archived Poisson checks are
reported above. The Slurm rank tests used a simulated cluster. Live Slurm
launch behavior was not verified in this review.

To repeat the main boundary checks from the repository root, run

```sh
PYTHONINTMAXSTRDIGITS=640 python3 -m unittest \
  tests.test_evidence_limits tests.test_selection tests.test_store \
  tests.test_science tests.test_bindings tests.test_instrument_reframe \
  tests.test_poisson_check
python3 -m unittest tests.test_capture tests.test_streaming_artifacts \
  tests.test_native_experiments tests.test_native_pool tests.test_native_multinode \
  tests.test_lean_sandbox
```
