# Design decisions

For a change of direction, keep the old entry, link its replacement and
record the evidence that changed the decision.

## D10. Start with a local recorder and evidence checker

**Adopted.** An external agent chooses experiments. Start with an
isolated Python 3.11+ standard-library CLI, immutable JSON records,
SHA-256 blobs and an in-memory index. Keep submission retries distinct
from intentional repetitions. Inspection never executes project code.

The first milestone runs a small generator and traces an accuracy claim
into a second study. A file can retain its correct digest while an agent
transcribes 102 as 101. Require a built-in extractor to recover the
exact value from the cited location. Check the impact of a calibration
correction even if the author omitted the objection link. Preserve prior
assessments, independent support and unrelated results. Validate blobs
per query so one corrupt file cannot disable all inspection.

The [benchmark](comparisons.md) and [optional Lean verifier](formal.md)
share the store. Tie local approval
order to snapshot and approval IDs. Independent coverage remains unknown
without an external inventory or witness. See [D13](#d13-keep-workflow-resume-separate-from-result-reuse)
for local execution. Defer remote scheduling and automatic
dispute resolution. Revisit them if measured coordination costs or a
case requiring resolution of nested objections justify the added scope.

## D11. Count original executions and separate chronology from coverage

**Adopted.** A replayed timing can be linked after approval even though its
source predates the target. During review a single run could also fill
multiple repetitions. Each comparison now follows the timing to its original
execution, counts it at most once and checks the approval against that
origin. Reuse remains useful for checking the output bytes. See
[comparison controls](../tests/test_ratio.py) and [approval, retry and
coverage tests](../tests/test_reconciliation.py).

The first version only compares process elapsed time. It does not infer a
distribution of future runtimes. Excluding a timeout may remove the slowest
case and therefore prevents a fresh comparison. Revisit this rule for a
specific analysis that models censored measurements.

## D12. Check a conditional theorem separately from its application

**Adopted.** A proof of a weaker statement is of little use to a reviewer.
A correct theorem applied to an invented observation is equally misleading.
Seal a separate [Lean target](formal.md), including exact evidence IDs and
a case mapping, then run the comparator explicitly. Each proof check has a
permanent result. Current application still depends on the referenced
artifacts and effective assumptions.

The [controls](../tests/test_formal.py) reject swapped IDs with equal values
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
ID on each match. [Calibration tests](../tests/test_calibration.py) change
the working script, retrieve the original version and follow its claims.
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

A [saved plan](experiments.md) names the scheduler that produced its runs.
Inspect those runs with their original checks. To run the computation
locally, derive a new plan from the recorded materials. Keep the archived
receipts and their original plan IDs intact. The launchers and comparison
scripts are in the [comparison revision](evaluation.md#reopen-a-comparison-implementation) (`1693c41`).

The Slurm trial used a single CPU on one host. Revisit distributed execution
with a representative workload that needs either per-stage accounting or
shared allocations across many short tasks.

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
declaration its own immutable file, including intermediate lemmas. Follow
the elaborated type and proof separately. A [worked example](lean-projects.md)
traces a conclusion through a helper theorem to three workers. Withdrawing
the interpretation leaves the numerical observation and its proof intact.

Two instruments can report the same value. Use distinct opaque readings
and check each exported equality against its own Result. A copied integer
can have a checked agreement without acquiring that history. Importing an
axiom records an unresolved Assumption. Accepting it is a separate decision
with its own reasoning and evidence.

The [tests](../tests/test_lean_project.py) cover equal readings, private
lemmas, missing premises and competing justifications. This stores many
files and rebuilds the project on replay. Revisit storage after measuring
a larger development. Full Mathlib builds remain untested.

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
A new selection publishes its group last. Cache verified data within one
request and recheck in the next. See [selection tests](../tests/test_selection.py).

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
