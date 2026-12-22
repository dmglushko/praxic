# Design decisions

Keep entries short (roughly 10 to 25 lines): state the choice, the evidence
behind it, the trade-off and what would make us revisit it. Keep old entries in
chronological order, link replacements and never delete history. Put extensive
benchmarks, tables or one-off migration audits in the relevant guide or in a
companion file under `docs/decisions/` and link to it from the decision.

If we later doubt an active decision, add an **Open doubt** note at the bottom
of that entry and list it under [Open doubts](#open-doubts) below. Put ideas we
explicitly chose not to decide or build yet under
[Deferred ideas](#deferred-ideas) instead of creating a numbered decision.

## Open doubts

- [D43](#d43-defer-locking-around-sqlite-journal-inspection): Interim retry
  backoff around SQLite journal inspection passed stress tests, but a shared
  lock may be cleaner once lock ordering across commit and crash recovery is
  checked.

## Active decisions by area

### Evidence, claims and scientific reasoning

- [D10](#d10-start-with-a-local-recorder-and-evidence-checker): Start with an
  isolated local recorder, immutable JSON records and built-in evidence checks
  (storage updated by D28).
- [D14](#d14-report-missing-files-separately-from-missing-records): Report
  missing blobs separately from missing records and support digest lookups.
- [D15](#d15-separate-an-unchecked-premise-from-a-proposed-statement): Keep
  unchecked premises, proposed statements and proof records separate.
- [D20](#d20-separate-withdrawing-an-interpretation-from-discrediting-its-source):
  Distinguish scoped retraction of an interpretation from global discredit of a
  source occurrence.
- [D21](#d21-check-a-selected-argument-at-an-independently-supplied-pin): Check
  each selected statement or proof at an independently supplied pin; start new
  assumptions unresolved.
- [D22](#d22-recheck-individual-readings-and-derive-the-handoff-index): Recheck
  individual readings, require a separate roster and derive handoff indexes.
- [D24](#d24-keep-the-public-python-client-in-the-evidence-package): Keep the
  public Python client under `praxic_evidence` so it does not shadow the
  Poisson `praxic` runtime.
- [D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner): Keep one
  science evidence graph, one Lean project route and one local runner.
- [D45](#d45-separate-evidence-validity-from-execution-resources): Separate
  evidence validity limits from execution resources and remove arbitrary scale
  ceilings.
- [D46](#d46-verify-empirical-evidence-at-an-independent-inventory-pin): Verify
  files, selections and runs against an independently supplied snapshot.
- [D47](#d47-name-exported-bytes-by-digest-and-entries-by-scientific-id): Keep
  distinct acquisitions when exporting identical bytes.
- [D48](#d48-derive-transfer-contents-from-the-recipients-inputs): Check the
  exact transfer against the recipient's IDs and pin.
- [D49](#d49-carry-the-complete-pin-with-only-the-blobs-used-by-empirical-checks):
  Send the full pinned inventory with only the blobs needed for offline checks.
- [D50](#d50-publish-decisions-against-the-checked-inventory):
  Check decisions inside the transaction and require explicit trust.
- [D51](#d51-validate-request-shapes-before-dispatch):
  Classify malformed arguments separately from execution and integrity failures.
- [D52](#d52-preview-exact-decisions-in-a-private-inventory):
  Preview corrections by their full content and compare individual arguments.
- [D53](#d53-verify-a-reading-independently-of-its-selection):
  Check an individual value and its own dependencies at a pin.
- [D54](#d54-share-one-versioned-machine-contract):
  Discover and validate operations with the same definitions in `praxic/2`.
- [D55](#d55-explain-stage-dependencies-while-keeping-plan-wide-blocking):
  Explain direct, downstream and plan-only effects without granting support.
- [D57](#d57-persist-one-logical-graph-with-propagation-chosen-per-use):
  Persist one graph of data and Execute operations, with propagation chosen
  per use (replaces D56).

### Storage and identity

- [D28](#d28-batch-records-and-index-direct-links): Store canonical records in
  SQLite, batch logical groups in one transaction and index direct links.
- [D29](#d29-check-the-inventory-once-for-a-support-decision): Rebuild a private
  view from canonical records for support gates and reuse one inventory check.
- [D43](#d43-defer-locking-around-sqlite-journal-inspection): *(Interim)* Use
  bounded backoff retries instead of locking around SQLite journal inspection.

### Lean verification

- [D19](#d19-keep-lean-declarations-and-scientific-judgements-in-one-record-graph):
  Record each Lean declaration and exported reading in the shared evidence
  graph.
- [D23](#d23-bind-lean-targets-and-groups-in-a-versioned-export): Bind Lean
  targets, aliases and groups in a versioned export.
- [D32](#d32-share-lean-builds-only-within-a-batch-of-drafts): Share compiled
  Lean bases only for unrecorded draft checks, never for import or replay.
- [D33](#d33-reuse-a-read-only-base-across-draft-checks): Reuse a read-only
  compiled base across interactive draft checks in isolated sandboxes.

### Execution and pools

- [D13](#d13-keep-workflow-resume-separate-from-result-reuse): Separate
  workflow resume from explicit content or named result reuse.
- [D17](#d17-run-new-file-graphs-with-the-praxic-scheduler): Run new file
  graphs with the Praxic scheduler instead of maintaining external adapters.
- [D18](#d18-release-ready-stages-under-a-local-job-limit): Run ready local
  stages concurrently under a bounded job limit.
- [D34](#d34-share-allocations-and-publish-evidence-locally): Run shared
  worker pools over an atomic file journal and publish verified history locally.
- [D35](#d35-keep-the-local-runners-and-use-native-pools-for-distributed-work):
  Keep the local runners and use native standard-library pools for distributed
  work.
- [D36](#d36-recover-shared-work-and-account-for-each-active-claim): Let
  waiting peers recover lost producers and account for budgets per active claim.
- [D38](#d38-stream-declared-files-and-budget-actual-capture-sizes): Stream
  declared files without fixed size caps and charge actual capture sizes.
- [D39](#d39-verify-recorded-allocations-independently-of-scheduling-choices):
  Verify recorded allocations from journal facts independently of live
  scheduling heuristics.
- [D40](#d40-keep-native-receipts-verifiable-across-retries-and-handoffs): Keep
  partial runs, live sharing, grant channels and cluster placement verifiable
  across retries and handoffs.
- [D41](#d41-preserve-uncertainty-when-a-retry-or-diagnostic-capture-cannot-proceed):
  Keep uncertain outcomes visible when retries or diagnostic captures are
  ineligible.
- [D42](#d42-keep-retry-decisions-and-native-execution-identity-stable): Pin
  the native base environment, tie retry authorizations to attempt tokens and
  keep one journal reducer.

### Evaluation, CI and field studies

- [D25](#d25-check-workflow-performance-against-independently-observed-work):
  Evaluate workflow runners with an independent task inventory and launch
  journal.
- [D27](#d27-test-research-handoffs-across-changes-of-question): Keep field
  studies outside the package and test handoffs with fresh installations.
- [D30](#d30-run-the-offline-suite-by-file-in-ci): Keep one standard-library
  unittest suite and run it by file in CI on Python 3.11 and 3.14.
- [D31](#d31-reuse-saved-dispatch-evidence-and-test-partial-reuse-on-a-fixed-graph):
  Reuse saved dispatch evidence across fault-injection tests on a fixed graph.
- [D44](#d44-run-field-studies-serially-and-allow-parallel-jobs-within-each-study):
  Run field studies serially by default and let researchers negotiate inner
  parallelism.

---

## D10. Start with a local recorder and evidence checker

**Status:** Active (storage updated by [D28](#d28-batch-records-and-index-direct-links))

An external agent chooses experiments. Start with an isolated Python 3.11+
standard-library CLI, immutable JSON records, SHA-256 blobs and an in-memory
index. Keep submission retries distinct from intentional repetitions.
Inspection never executes project code.

The first milestone runs a small generator and traces an accuracy claim into a
second study. A file can retain its correct digest while an agent transcribes
102 as 101. Require a built-in extractor to recover the exact value from the
cited location. Check the impact of a calibration correction even if the author
omitted the objection link. Preserve prior assessments, independent support and
unrelated results. Validate blobs per query so one corrupt file cannot disable
all inspection.

The benchmark and the optional Lean verifier shared the store until
[D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner) retired both.
Tie local approval order to snapshot and approval IDs. Independent coverage
remains unknown without an external inventory or witness. See
[D13](#d13-keep-workflow-resume-separate-from-result-reuse) for local
execution. Defer remote scheduling and automatic dispute resolution. Revisit
them if measured coordination costs or a case requiring resolution of nested
objections justify the added scope.

## D11. Count original executions and separate chronology from coverage

**Status:** Retired by [D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner)

The benchmark targets and their tests remain in revision `d50d0d5`. A replayed
timing can be linked after approval even though its source predates the target.
During review a single run could also fill multiple repetitions. Each
comparison now follows the timing to its original execution, counts it at most
once and checks the approval against that origin. Reuse remains useful for
checking the output bytes. The comparison controls and the approval, retry and
coverage tests were `tests/test_ratio.py` and `tests/test_reconciliation.py`.

The first version only compares process elapsed time. It does not infer a
distribution of future runtimes. Excluding a timeout may remove the slowest
case and therefore prevents a fresh comparison. Revisit this rule for a
specific analysis that models censored measurements.

## D12. Check a conditional theorem separately from its application

**Status:** Retired by [D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner)

The principle stands: Lean projects keep the theorem and its application as
separate proof and justification records. A proof of a weaker statement is of
little use to a reviewer. A correct theorem applied to an invented observation
is equally misleading. Seal a separate Lean target, including exact evidence
IDs and a case mapping, then run the comparator explicitly. Each proof check
has a permanent result. Current application still depends on the referenced
artifacts and effective assumptions.

The controls in `tests/test_formal.py` rejected swapped IDs with equal values
and preserve a successful deduction when later evidence stops supporting one
case. Ordinary integer checks remain usable without Lean. Revisit the current
one-rule integration when a second inference warrants formalization.

## D13. Keep workflow resume separate from result reuse

**Status:** Active

The cooling example chooses the next interval from a reading. Use
[ordered local steps and ordinary Python](running.md#choose-each-step-from-the-last-result) for such choices. A run
ID and step name identify a submission. Reuse requires an explicit policy on a
different submission. A content key covers declared inputs, runtime and output
contract. A study-scoped name can deliberately return older results.
[Tests](../tests/test_workflow.py) change an input and show the difference on a
downstream claim, including after a second cache hit.

In a crash test the child process survived the foreground recorder. Calling
that outcome interrupted could invite a duplicate launch. Use a worker that can
publish its own outcome and [test both deaths](../tests/test_flow_recovery.py).
Resume can submit a request that never reached an attempt. Never automatically
repeat an attempt whose outcome is unknown. A local store cannot detect every
deletion. Check a separate inventory for claims that require completeness.

This trades concurrent scheduling for a smaller recovery protocol. Revisit
external schedulers or additional cache policies when a real study needs
parallel jobs, remote data or a dependency the current key cannot express.

## D14. Report missing files separately from missing records

**Status:** Active

A reviewer identified a missing reference file even though `impact` reported a
complete graph. The original project and the copy with one blob removed had
identical record inventories. Report `missing_blobs` separately and include the
evidence of alternative arguments on affected claims. Keep file presence
distinct from a successful integrity check.

Two requests can use the same generator. Allow a
[digest lookup](agents.md#trace-and-find) to find all
references, including in another study. Keep the specific request ID on each
match. The calibration tests in revision `d50d0d5` changed the working script,
retrieved the original version and followed its claims. Lookups scan the
visible inventory. Revisit indexing when the cost of a scan limits a real study.

## D15. Separate an unchecked premise from a proposed statement

**Status:** Active

A proposal can acquire evidence without changing its ID. A checked conclusion
can be a premise of another proof. Keep proof records separate so that two
derivations of the same statement can have different dependencies. Withdrawing
one assumption can leave a second path intact. Check the proof again on a
transferred project and use an independently recorded inventory digest to
account for withdrawals. See the [guide](agents.md#draw-a-conclusion).

## D16. Keep scientific reuse independent of the selected manager

**Status:** Superseded by [D17](#d17-run-new-file-graphs-with-the-praxic-scheduler); retired by [D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner)

The manager comparison (summarized in D17) found that the same 14 producers
survived five manager changes. Ask each manager to schedule a fresh wrapper and report native
completion. The common worker decides whether to launch the calculation. This
costs a wrapper on warm paths and keeps performance eligibility and provenance
consistent. Preserve the original Poisson route for workloads where that extra
record is of little value.

Configure placement, observations, cache identity and comparison separately.
For example, a reused answer can remain valid across CPU masks while its
original timing is ineligible as a new repetition. Compare the same timer and
probes. The trial kept all adapters optional.

## D17. Run new file graphs with the Praxic scheduler

**Status:** Active

The manager trial ran one Poisson study through Parsl, Snakemake, redun,
Nextflow, AiiDA and the original Poisson runner. All six reproduced the same
numerical files, and all six agreed on error ceilings that a later analysis
found too small on three of five meshes. Agreement between managers says
nothing about the interpretation of a measurement. Placement, scientific identity, staging, recovery and reuse already
belong to Praxic. Maintaining six launch paths adds setup and validation work
to every change in that protocol. Keep one local execution path and retain the
independent evidence readers. This supersedes D16's recommendation to keep all
launchers available.
[D26](#d26-keep-one-evidence-graph-one-lean-route-and-one-runner) later retired
the evidence readers too.

A [saved plan](running.md#save-and-launch-a-plan) names the scheduler that produced its runs.
Inspect those runs with their original checks. To run the computation locally,
derive a new plan from the recorded materials. Keep the archived receipts and
their original plan IDs intact. The launchers and comparison scripts are in the
comparison revision (`1693c41`). The full report and timings are in
`docs/evaluation.md` and `docs/evaluation.json` at revision `087b30b`.

The Slurm trial used a single CPU on one host. Revisit distributed execution
with a representative workload that needs either per-stage accounting or shared
allocations across many short tasks.
[D34](#d34-share-allocations-and-publish-evidence-locally) adds that execution
mode to Praxic.

## D18. Release ready stages under a local job limit

**Status:** Active

The [four-mesh study](../examples/engines/README.md#check-local-parallel-execution)
shares its inputs and reduces the results of four independent branches. The
version 1 runner serialized those branches even when the plan allowed four
jobs. Version 2 uses a bounded pool to wait for worker processes. The same
experiment can now run four solvers concurrently and reproduce all 24 reference
files. Keeping the original worker protocol also let us recover an interrupted
solve with one solver launch.

Use at most four slots by default, bounded by the stage count and available
CPUs. Four fits the demonstrated workload and avoids starting a process for
every ready stage on a large host. Reduce the default for overlapping CPU pins
or a shared CUDA allocation. A job limit cannot bound a program's own threads
or reserve a device. Choose the limit and placement explicitly for threaded
solvers, MPI jobs and accelerators.

Version the scheduler report separately from the input plan. Keep the requested
limit, the scheduler's capacity and measured overlap distinct. The
[timing checks](running.md#inspect-a-run) use one host clock. Revisit
that assumption before scheduling work across machines.

## D19. Keep Lean declarations and scientific judgements in one record graph

**Status:** Active

Let researchers write ordinary Lean and import generated modules when they need
Praxic observations. Give every declaration its own immutable record, including
intermediate lemmas. Follow the elaborated type and proof separately. A
[worked example](lean.md) traces a conclusion through a helper theorem
to three workers. Withdrawing the interpretation leaves the numerical
observation and its proof intact.

Two instruments can report the same value. Use distinct opaque readings and
check each exported equality against its own Result. A copied integer can have
a checked agreement without acquiring that history. Importing an axiom records
an unresolved Assumption. Accepting it is a separate decision with its own
reasoning and evidence.

The [tests](../tests/test_lean_project.py) cover equal readings, private
lemmas, missing premises and competing justifications. The original design
wrote one file per declaration.
[D28](#d28-batch-records-and-index-direct-links) keeps the individual
declaration IDs and publishes a project's records in one transaction. Replay
still rebuilds the project. Full Mathlib builds remain untested.

## D20. Separate withdrawing an interpretation from discrediting its source

**Status:** Active

Before this change a file Result could be retracted and a new one created over
the same artifact with new text. The relabel was fully usable, so the
withdrawal had no lasting effect. Equal bytes from two instruments were also
indistinguishable except by record ID.

[File bindings](architecture.md#files-and-discredits) now name the occurrence behind every file Result,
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
second interpretation in one scope is repeatedly blocked. This rule also
applies when reading previously recorded files while leaving original records
untouched.

## D21. Check a selected argument at an independently supplied pin

**Status:** Active

The same aggregate finding survived through an alternative proof that omitted
checks of the individual components. A single supported flag could therefore
answer the wrong question. [Review](agents.md#check-a-finding) distinguishes a statement, a
particular proof or application, and additional required findings. Each root
has its own support calculation at the same pin. Preserve the cost of checking
all upstream alternatives in the selected replay scope. A fresh check of a
recorded rejection can pass an audit while failing the support gate. See the
[gate controls](../tests/test_core.py).

New authored assumptions start unresolved. Old records retain their historical
trust rules and reviews mark that dependence. An explicit decision costs an
extra record and keeps copied explanations from silently authorizing a new
premise. Revisit these defaults after comparing independent reviewers on the
same cases. Record pins authenticate neither the sender nor later history.

## D22. Recheck individual readings and derive the handoff index

**Status:** Active

Forty measurements selected from one source reproduced the original reading
IDs. A keyed table gave 252 individual readings from 84 triples, and a second
Lean check on the exported copy confirmed the reduction. Recapturing a CSV
under another name once let it certify its own coverage. Require a separate
roster with a different occurrence and digest. This rejects identical copies
even if acquired independently, though a differently encoded copy can still
pass. Revisit this rule if a study requires authenticated inventory provenance.
Require a trusted source digest when exact bytes matter.

Under [D28](#d28-batch-records-and-index-direct-links) selection members and
their group become visible together. Cache verified data within one request and
recheck in the next. Follow the actual producer's inputs and selected outputs
even on cache hits so a discredited source cannot stay usable through a cached
table. Warn before export and rederive summaries from the copy. Partial exports
and compact representations of very large proofs remain untested alternatives.
See [selection tests](../tests/test_selection.py).

## D23. Bind Lean targets and groups in a versioned export

**Status:** Active

Rewriting a goal with aliases failed when the corresponding premise used the
opaque symbols. Export version 2 adds restatements over the aliases and derives
list and triple equalities from each member. It also offers the target
proposition by itself for repairs. The kernel checks the match to a target or
its negation; an unsuccessful tactic has no such meaning. See the
[exchange tests](../tests/test_exchange.py) and the
[negative control](../tests/test_core.py).

An imported target can require carrying earlier modules, including unrelated
declarations. The [export](lean.md#write-your-own-files) lists these files. Existing exports
keep their original rendering so their recorded bytes remain checkable. Revisit
module extraction if the carried files repeatedly prevent sharing. Extracting
isolated declarations without changing their meaning is untested.

## D24. Keep the public Python client in the evidence package

**Status:** Active

A top-level `praxic` package shadowed the separate runtime installed for the
four-mesh trial, causing imports of the runtime's benchmark module to fail.
With `from praxic_evidence import client as px`, both imports worked in one
interpreter and the local run matched the independent handoff. The longer
import keeps ownership of the two packages separate. Revisit it if the runtime
moves to a different namespace. The CLI command remains `praxic`.

## D25. Check workflow performance against independently observed work

**Status:** Active

The Q4 field review found a completed allocation with zero timing tasks, and in
the [local comparison](../examples/workflow_evaluation/README.md) both complete
runners returned the right files on a warm request without launching a payload.
A success code alone cannot distinguish those cases. Use an independent task
inventory, output calculation and launch journal. Keep correctness gates
separate from timing, idle capacity and effort.

The journal adds I/O and assumes trusted code on one host. Require
[Poisson's pool and resource capabilities](../examples/workflow_evaluation/README.md#cluster-requirements)
for a replacement, and compare scheduling quality and maintenance effort after
gathering results without preset weights or thresholds. Revisit the target and
measurements when allocation limits, representative workloads or cluster trials
change. See [D34](#d34-share-allocations-and-publish-evidence-locally) for the
first native pool trials.

## D26. Keep one evidence graph, one Lean route and one runner

**Status:** Active

Three generations of the same ideas lived side by side: calibration records,
three Lean routes and six manager receipt verifiers. Every change to the
science graph had to be checked against all of them. Keep only the science
records, ordinary Lean projects (`science prove` becomes a one-theorem project
shortcut) and the Praxic runner (extended with native pools in
[D34](#d34-share-allocations-and-publish-evidence-locally)). `graph.View`
orients every edge once without rewriting the index.

In a follow-up, compile the Lean inspector in its own sandbox and replay only
the project's local module list in a separate process, cutting the median
five-case Poisson trial from 15.50 s to 9.66 s (replay from 13.41 s to 7.60 s)
while keeping byte-identical records. This adds a compiler dependency and a
small `replayFromImports` adaptation to review at each Lean upgrade.

Retiring the old routes removed 3,400 lines net, but old calibration,
comparator and external-manager records require revision `d50d0d5` to inspect
(status and review surface an `archived` notice). Revisit per-declaration
records if proof-heavy studies make import time or store size a bottleneck.
See the [D26 companion](decisions/D26-lean-verifier-study.md) for migration
costs, follow-up timings and rejected or deferred verifier study options.

## D27. Test research handoffs across changes of question

**Status:** Active

Keep the [field studies](../examples/field_studies/README.md) outside the
product. A first researcher installs the local package; successors receive a
fresh installation and frozen submissions. This separates initial setup
friction from the cost of continuing research. Add a third researcher when
there is a new decision to make, such as ranking additional classifiers by
participant or choosing a controller within a decision-time budget.

Use near-upright balance on a bounded cart with three newtons per unit of
inferred disturbance to expose failures (a chosen stress level, not a physical
conversion: a development pilot completed 64 of 64 trials at 1 N and 38 of 64
at 3 N using the first 128 training paths, seed 42, discrete upright
linearization, LQR weights `(10,100,100,1,1,1)` / `0.01`, clipped at 20 N).
Revisit if performance saturates or failures dominate. Swing-up and delayed
commands remain untested; the current timing comparison only screens candidates
by latency.

## D28. Batch records and index direct links

**Status:** Active

Keep canonical JSON, record IDs, inventory pins and loose blobs, but store
records in one standard-library SQLite database instead of loose files (this
replaces the loose record format from
[D10](#d10-start-with-a-local-recorder-and-evidence-checker)). Append each
logical group and its lookups in one transaction, reuse the last parent check
within that transaction, index kinds, direct links and workflow run names, and
resolve Lean dependencies only within reached projects.

On a 5,000-reading keyed CSV study, selection fell from 67.9 s (`8b3fae0`) to
0.75-0.94 s, pinned review from 944 ms to 18-19 ms, and withdrawal plus status
from 398 ms to 18-30 ms. On a 135 MB project with 1,024 unrelated 128 KiB
notes, a pinned review read 386 KB and full verification took 1.7 s.

Local queries trust local lookups, while `verify` and rebuild reconstruct
lookups independently from canonical records. Computing a pin still scans all
eligible IDs on snapshot requests. Legacy loose-file directories fail with
`legacy_store` (use `8b3fae0` to inspect them; no automatic migration). See
the [D28 companion](decisions/D28-storage-design.md) for rejected designs, deferred
optimizations and full lab measurements, and
[architecture.md](architecture.md#storage-and-identity) for recovery rules.

## D29. Check the inventory once for a support decision

**Status:** Active

Use the same private reconstruction as `verify` for `review --require supported`
while keeping ordinary review as an indexed inspection of a trusted local
project. Relying on saved indexes for a support gate is unsafe even at an
expected pin: deleting one withdrawal link left the pin unchanged and let a
withdrawn Lean conclusion pass.

Reuse the initial view for name lookup, traversal and selection checks instead
of hashing the inventory two or three times. Validate inputs before rebuilding,
keep the private read-only database scoped to the request, and verify the
source file identity on open and exit so concurrent replacement invalidates the
report. See [transaction tests](../tests/test_record_transactions.py) and
[client tests](../tests/test_core.py). Revisit the remaining paged name scan if
it dominates ordinary reviews in representative projects.

## D30. Run the offline suite by file in CI

**Status:** Active

Keep one standard-library [unittest suite](../CONTRIBUTING.md), and run it in
CI with `pytest` and up to eight `xdist` workers grouped by file so expensive
class fixtures run once. Exercise text commands in process and keep fresh
processes for stdin, binary output, workflow execution, recovery and installed
CLI checks.

On a 16-CPU Linux host, local runs fell from 97 s (`e2ce760`) to 14-29 s (34-48
s at 2 CPUs), with all 472 test names and outcomes matching across Python 3.11,
3.12 and 3.14. We dropped a custom fixture-scheduling hook (12.37 s vs 14.26 s)
because renames or inheritance could silently change scheduling. Run CI on
Python 3.11 and 3.14 and lint once. Revisit the matrix if an intermediate
version fails, and worker count or scheduling if contention or a few slow files
dominate CI.

## D31. Reuse saved dispatch evidence and test partial reuse on a fixed graph

**Status:** Active

Five dispatch tests inspect separate copies of the same cold, duplicate and
warm runs so each test can damage its own store without rerunning the
scheduler. Keep real processes for execution, timeouts and recovery. Check
launch counts on a fixed four-task graph with one unaffected task and a
separate cached-task substitution test. Focused fault-injection tests rose from
catching 13 of 30 deliberate faults to 30 of 30 across cache, dispatch,
receipts and workflow evaluation. Revisit sharing if a test needs the original
source or scheduler files.

## D32. Share Lean builds only within a batch of drafts

**Status:** Active (extended by [D33](#d33-reuse-a-read-only-base-across-draft-checks))

[Draft checks](lean.md#try-drafts) compile
the base once for several alternatives, return compiler messages and leave no
records. Import and replay always rebuild all local modules cleanly and run the
kernel and inspector.

A cache keyed by source and transitive imports reused a theorem after a file
read by `include_str` changed, letting the kernel check a stale equality. The
[regression test](../tests/test_lean_drafts.py) requires import to reject that
change. On a shared Linux host, six failed terms plus one valid proof fell from
5.22 s median with repeated imports to 2.79 s with the public helper. Revisit
cross-project reuse only if every input to elaboration can be accounted for.

## D33. Reuse a read-only base across draft checks

**Status:** Active

A [Python draft session](lean.md#try-drafts)
builds the captured base once and checks each alternative in a fresh sandbox
with a real candidate file, preventing a rejected draft from leaving files for
its successor. Import and replay have no access to the session.

In a prototype study, reusing the base paid off after two failed attempts.
Rebuilding from scratch on any captured change avoids tracking undeclared
dependencies. Any proposal to reuse more must handle three counterexamples:

- Showing Lean only the declared inputs can silently change a theorem. A macro
  that tests whether a file exists passes the kernel check either way.
- The same project bytes can yield different reports, for example when a
  definition reads the clock during elaboration.
- A rejected draft can leave a file that lets the next candidate compile.

The study is `docs/lean-incremental-study.md` at revision `087b30b`. Keep the session local to one Python
process; revisit base-copying cost if it dominates larger projects.

## D34. Share allocations and publish evidence locally

**Status:** Active

Keep the transactional SQLite store local and run distributed
[pools](pools.md) over a shared atomic file journal so compute nodes never
contend on SQLite. Export frozen materials and verified reuse candidates before
execution, validate each transition before linking it into the journal, and
publish the checked history locally in one transaction. Share one resource
policy between the live pool and the simulator, and automatically retry only
explicitly repeatable work.

Follow-ups added single-node NUMA [placement](pools.md#resources-and-classes), `local_to`
pinning (failing pinned work when its allocation ends rather than rerunning
upstream effects), and multi-node workers that launch each multi-node command
as an exclusive `srun` step from the batch host.

This costs staging bytes plus shared filesystem metadata operations per claim,
result and heartbeat, and network partitions or scale metadata costs remain
unmeasured. Revisit the file journal transport if larger trials show lost
progress or excessive contention (a network ordering service remains untested).
See the [D34 companion](decisions/D34-native-pool-design.md) for fencing rules,
Slurm/DelftBlue trials, NUMA placement and multi-node step details.

## D35. Keep the local runners and use native pools for distributed work

**Status:** Active

Keep both the fixed local file graph and the ordered interactive workflow, and
use the native pool for dynamic branching, shared allocations and worker-loss
recovery. Native pools use the Python standard library and Slurm tools over the
shared file journal, keeping admission and offline verification on the same
state transitions without adding a runtime dependency on compute nodes (unlike
the `dm/workflow-parsl` prototype).

Record budget changes and cancellation as journal events, reserve compute and
capture capacity before launch, and keep cross-submission sharing opt-in.
Subtract active workers in the current journal prefix from cached Slurm job
records to prevent early drains (verified in the
[DelftBlue trials](../examples/workflow_evaluation/README.md#native-results)).

The trade-off is maintaining process supervision, placement and recovery in
Praxic without a matched performance comparison against Parsl. Revisit if an
equal-budget comparison shows a substantial reliability, maintenance or
throughput advantage for Parsl, or if queue retention costs dominate large
overlapping studies. Use revision `c71f6f8` to inspect queues from the previous
trial.

## D36. Recover shared work and account for each active claim

**Status:** Active

Let a waiting follower recover a lost producer in the producer's own journal so
killing a producer between ticket creation and its journal entry cannot leave
followers stuck. Account for scarce compute and storage budgets per active
claim via grants rather than assigning the entire allowance to one small task,
and resolve `local_to` children only to an original execution in the same queue
(not a cache hit).

Follow-ups moved payload cancellation wait loops out of the journal loop,
restricted cross-cluster step cancellation to committed loss on a matching
cluster, shared returned compute time with shortened claims, and stored
repeatability permission and plan file identity in tickets to handle discarded
or reused producer queues.

This requires shared write access across queues in a sharing group and adds
journal traffic for grants and polling. Revisit if studies must share across
trust boundaries, if grant/renewal traffic dominates runs, or if sharing must
outlive concurrent submissions. See the
[D36 companion](decisions/D36-shared-recovery-and-accounting.md) for full
follow-up details and compatibility revisions (`16483b7`, `5b56999`).

## D37. Defer the remaining Poisson scheduler and workflow comparisons

**Status:** Deferred (remaining items tracked under [Deferred ideas](#deferred-ideas))

The [local workflow checks](../examples/workflow_evaluation/README.md) at
Praxic `adf232b` and a locally modified Poisson `44ec91d` produced the same 72
commands and 55 leaves with eight workers, and both recovered from worker loss
in their respective tests. Those checks establish basic behavior but do not
measure cluster throughput or memory pressure.

The immediate blocker found here (a 16 MiB declared-output limit that rejected
137 of 2,131 local Poisson HDF5 files, up to 40,769,438 bytes) was resolved in
[D38](#d38-stream-declared-files-and-budget-actual-capture-sizes). The five
remaining comparison and optimization areas (memory pressure, workflow
authoring, cache lifecycle, short-task overhead and a matched DelftBlue cluster
comparison) are tracked under [Deferred ideas](#deferred-ideas).

## D38. Stream declared files and budget actual capture sizes

**Status:** Active (pending limits resolved by [D39](#d39-verify-recorded-allocations-independently-of-scheduling-choices) and [D45](#d45-separate-evidence-validity-from-execution-resources))

Remove the 16 MiB declared output, 64 MiB input/import, 256 MiB combined input
and 1 GiB executable ceilings. Hash files incrementally, stage private copies,
and let expansion functions stream outputs with `copy_to` instead of loading
whole files into memory. Keep 16 MiB per in-memory diagnostic pipe. Charge the
optional pool storage budget for each capture's measured size before writing.

A local test combined the eight largest Poisson HDF5 files into a 326,155,504-byte
artifact under a 192 MiB address-space limit, reproduced its SHA-256 downstream
and charged exact bytes (zero on warm reuse). A 1 GiB + 1 byte sparse
executable matched `sha256sum`. Under concurrent test load, the fail-fast
fixture was also tightened to release `good_root` only after observing the
committed failure of `bad_root`.

Charging actual sizes avoids guessing output sizes up front, at the cost of
extra journal operations and discovering shortfalls only after a task runs.
Revisit reservation hints if late failures waste significant compute time.
Pinning diagnostic and file limits separately changes cache keys and pool
replay; use revision `8786cd3` for pre-change queues. See the
[D45 companion](decisions/D45-evidence-and-execution-limits.md#earlier-pending-limits-from-d38-resolved-by-d39-and-d45)
for the historical table of unmeasured limits flagged here.

## D39. Verify recorded allocations independently of scheduling choices

**Status:** Active

Pool plan version 2 pins thread variables, diagnostic limits, grace period and
default time/memory settings, and each claim records its timeout, memory, CPU
and device assignments. Offline replay verifies those recorded facts directly
without needing the live CPU picker, learned memory estimate or timeout-sharing
formula. Slurm records its launch transcript and checks its allocation contract
separately from command formatting.

Estimate wrapper overhead by subtracting measured command duration (halving the
old estimate on each success), allow per-task expansion timeout and memory, and
validate CPU counts against the actual assignment instead of a fixed 65,536-core
ceiling. Workers renew one lease by atomic rename, incremental journal readers
use a private socket for deadline extensions and combined capture grants, and
followers retain producer events in incremental chunks ordered by dependency so
accepted results survive producer cleanup.

This costs scratch space and still requires one host with working file locks
for the submitter and local launcher. Experimental v1 pool queues and receipts
require their producing revision (`b18acb4` for the final native prototype);
older `main` records (`e8271fc`) still pass inspection.

## D40. Keep native receipts verifiable across retries and handoffs

**Status:** Active

A partial run exposes successful steps and carries every capture required by
its journal, including failed commands in imported producer snapshots. Each
retry owns its own request, and candidate producer snapshots are checked
independently so one damaged sibling cannot invalidate an unrelated comparison.

Keep live sharing opt-in (it adds copying and requires trusted writable queues)
and record follower history chunks only after copying referenced bytes. Keep
the grant channel for hard core-second and byte limits, offer released time
early, and derive walltime limits from the allocation for both commands and
decisions. Preserve NUMA capacity across backfill, identify local children by
worker token, target the recorded Slurm cluster, request step memory per node
(verified by a two-node DelftBlue MPI job: 1,000 MiB/node allocation with
512 MiB/node single-core step), and retain reports while draining allocations
after failed cancellations. Scratch space still requires a filesystem quota.

## D41. Preserve uncertainty when a retry or diagnostic capture cannot proceed

**Status:** Active

Check eligibility before appending a manual retry and during replay so an
impossible retry (missing pinned allocation or insufficient budget) cannot
replace an unknown outcome with a failure or cancellation. In a `fail_fast`
pool, check every failure before accepting a retry while keeping permitted
cache lookups available. Inspect older journals with impossible retries using
the revision that wrote them.

A denied diagnostic storage grant leaves the interruption visible in the
receipt without spending bytes; a declared file changing size during capture
after a successful exit is an `output_error`. Require a full interval of
continuous observation before expiring a worker lease generation, and decode
the same octal escapes in Linux mount paths for both Slurm reproduction and
cgroup discovery.

## D42. Keep retry decisions and native execution identity stable

**Status:** Active

Pin versions 2 and 3 of the native format to the fixed base environment
`LC_ALL=C` and `PATH=/usr/bin:/bin` across launch, checks and replay so
foreground capture environment changes cannot break verification (checked by an
archived v2 fixture from `e266246`). Version 3 ties each retry authorization to
the last attempt token and checks for a task-specific reuse candidate when the
budget cannot fund a command, preventing authorized retries that can never
start.

For variable execution identities, store a secondary lookup digest covering
fixed inputs, requested observation names and device count (a hit still
requires the full policy check), and preserve original uncertainty if a retry
ends before execution or reuse. Keep one journal reducer so archive readers
verify the event stream without constructing live estimates or probes.

## D43. Defer locking around SQLite journal inspection

**Status:** Interim

SQLite can unlink `records.db-journal` while Praxic checks its path before
opening the database. On Linux tmpfs, three immediate retries still produced
three false `unsafe_path` errors in 183,600 inspections during concurrent
writes. Recheck the path immediately, then after 1, 2, 4, 8 and 16 ms if a
regular file reports zero links, applying normal
[file checks](../tests/test_store.py) to any replacement and stopping with
`io_error` if it never resolves. A repeat stress run passed all 307,400
inspections.

**Trade-off:** Backoff gives writers time to finish, but adds brief wait time
and cannot guarantee progress under sustained concurrent writes.

**Revisit if:** Inspection errors recur under normal workloads. Before adding a
shared inspection lock and exclusive journal-removal lock, check lock ordering
across initialization, commit, rollback on close and crash recovery, and
measure reader wait time during large batches (advisory locks only coordinate
participating clients).

**Open doubt (2026-12-21):** Still unsure whether a shared lock would be
cleaner than bounded retries; kept in [Open doubts](#open-doubts) until lock
ordering and batch wait times are evaluated.

## D44. Run field studies serially and allow parallel jobs within each study

**Status:** Active

Orbit and Pendulum depend on host timings, so the coordinator waits for each
case to finish by default (separate coordinator invocations can still overlap).
Stop setting BLAS, OpenMP or Lean thread counts in the launcher, and let
[Electricity](../examples/field_studies/team.md) researchers share a starting
commit with separate Git databases while inheriting launcher CPU affinity and
negotiating resource use through the arbiter instead of a fixed 8/8 CPU split.

Real training load and research usability remain unmeasured. Revisit placement
if nested threads cause contention, memory pressure prevents concurrent fits or
workflow records show forecasts rarely overlap; reconsider a shared lock if
independent suite launches disturb timing measurements.

## D45. Separate evidence validity from execution resources

**Status:** Active

Every fixed threshold that rejects research work must have a named failure it
prevents, evidence for its value, a boundary test, a documented error and a
revisit condition, and must state whether it governs evidence validity,
resource use or display. Replay must agree with writers independently of
Python settings such as `PYTHONINTMAXSTRDIGITS`. This supersedes the pending
thresholds in [D38](#d38-stream-declared-files-and-budget-actual-capture-sizes).

Remove arbitrary scale caps that are really host or operator resource limits:
parse CSV in blocks without the row or 100-digit integer ceilings, check roster
product size before expansion, remove the 1,024-file, 4,096-argument and 1 MiB
command/plan/source caps (let Linux report `E2BIG`), spill diagnostic pipes to
scratch and stream shallow Poisson checks. Retain explicit, evidence-backed
validity and safety boundaries (256 JSON nesting, 4,300 integer digits,
10,000 readings per selection, 16 GiB Lean virtual address space, 16 MiB
diagnostic pipes, 4 MiB Adiak snapshots).

No existing data is rewritten; documents deeper than 256 containers or beyond
4,300 integer digits require their original reader. See the
[D45 companion](decisions/D45-evidence-and-execution-limits.md) for all
measurements, observable changes, the full retained-limits table and
verification commands.

---

## D46. Verify empirical evidence at an independent inventory pin

A saved digest cannot distinguish two acquisitions. Reconstruct the inventory
as for statement verification, then check each selected artifact, the whole
producing run and the staged inputs of both sides of reuse. Use the existing
selection checker and scientific support rules. Preserve intact history when
a decision removes support. Keep runtime execution and Lean outside this read.
See [offline verification](agents.md#check-a-finding).

## D47. Name exported bytes by digest and entries by scientific ID

A lightweight transfer contains only the requested files and selection
sources. Derive a versioned manifest after pinned verification. Keep the two
acquisitions of equal bytes distinct and disclose unresolved external files.
Never use a recorded filename as a destination path.

## D48. Derive transfer contents from the recipient's inputs

A lightweight export cannot prove the absence of withdrawals. Recheck
the pinned project using independently supplied IDs, compare the complete
canonical manifest and require exactly the expected regular files. Open
only fixed names and locally derived digests.

## D49. Carry the complete pin with only the blobs used by empirical checks

A subset of record bodies cannot establish current support. Send every
canonical body covered by the pin in content ID order and rebuild the same
private lookups used for projects. Derive the blob set from successful
verification reads so sibling outputs, cache sources and roster evidence
travel with the selection. Compare the exact directory contents. Show
transfer sizes and unrelated metadata exposure before export. This format
serves offline checks only. It grants no new support to a different project.
See [self-contained transfers](agents.md#share-and-reproduce).

## D50. Publish decisions against the checked inventory

A pin checked before publication allowed an intervening append. Check
the pin, occurrence credibility and competing interpretations where
applicable under the same SQLite write transaction as publication. This
can hold the writer while evaluating current interpretations.

Apply D21 to both authoring APIs. New assumptions need explicit trust or
nonempty evidence. Keep historical implicit trust readable. Identical
authoring refers to the same record, including its existing decisions.
Revisit if repeated evaluations need independent identities.

## D51. Validate request shapes before dispatch

Malformed stage objects caused internal errors. String flags silently
enabled options and discovery advertised a null toolchain that validation
rejected. Validate the argument set and JSON types before dispatch and
accept the advertised defaults. Keep domain checks next to their data.
Use the same exit classification for both CLI entry points. A failed
manager is an operational failure. A stale pin is an integrity failure.

## D52. Preview exact decisions in a private inventory

The same omission can describe several decisions with different effects.
A new reason changes a retraction ID, so a later interpretation may have
acknowledged only one of them. Use the same candidate fields and storage
identity as publication in a disposable reconstruction. Compare current
justifications before and after, even for multiple uses of one proof.
An incomplete lookup index hid a withdrawal and made an already blocked
reading appear newly blocked. Rebuilding the index from the pinned records
avoids that error at the cost of a full inventory evaluation. Keep omission
simulation separate and require an explicit write to publish a decision.

## D53. Verify a reading independently of its selection

A reading can occur in more than one selection or none at all. Recheck
the stored extraction rule, source, producing runs and roster dependencies
using the empirical verifier. Use the existing supported gate for decisions.
A selection additionally checks its ordered membership and group coverage.
Verification of one reading therefore cannot establish a group's completeness.

## D54. Share one versioned machine contract

Version 1 mixed flat assessments with wrapped results and overloaded
`lean`. Use a uniform response envelope even for gate failures, a single
`require` option in requests, and separate language and toolchain options.
Declare access, execution and project requirements in discovery. The
global JSON flag uses the same envelope for utility commands.

A run ID alone hid whether a submission recovered work or reused another
producer. Report both separately, with timings only for fresh stages.
A lost worker or lost response can conceal completed work. Preserve
submission identity where known. Distinguish a known publication with an
unreadable receipt from an unconfirmed launch. Never retry
a call to recover a response. See the [contract](agents.md#json-interface).

## D55. Explain stage dependencies while keeping plan-wide blocking

The Electricity study lost January and calendar results after July weather
was withdrawn. Show paths through saved inputs and verified run receipts,
including expansion decisions and the inputs of original cache producers.
Any staged file could have been read. Keep every output of a stage together.
Incomplete receipts and unresolved expansions cannot establish independence.

Keep the conservative plan-wide rule. A path explains exposure, without
predicting a replacement's bytes, cache eligibility or scientific validity.
Revisit narrower support after comparing proposed substitutions with actual
runs. See [stage effects](agents.md#correct-the-record).

## D56. Keep execution out of the experimental logical graph

**Status:** Superseded by [D57](#d57-persist-one-logical-graph-with-propagation-chosen-per-use).
Execution stays outside the graph. Named definitions and the in-memory
prototype are gone.

Start the [prototype](architecture.md#experimental-logical-graph) with data
and applications of named definitions. A datum can exist before any attempt
to obtain its value. Record every logical input even when a caller already
has the output. Affected data require reconsideration and may still evaluate
to the same values.

In `tests/test_logical.py` the same target requires three, one or zero
applications depending on the supplied values. Questioning a root still
reaches the target in all cases. This tests traversal only. The prototype
accepts declarations and cannot establish that a program respects them.
Revisit the single producer per datum if independent justifications need
to support the same datum. Existing evidence and workflow contracts remain
in force.

## D57. Persist one logical graph with propagation chosen per use

D56 named an abstract definition for each application, so questioning a
program needed a query separate from questioning data. Make every operation
a concrete Execute and its code an ordinary input. Questioning a binary then
reaches both the results it computed and the checks made about it.

Let each input either propagate changes or carry an assumption saying why
they do not matter. Keep ignored inputs in tracing, cycle checks and removal.
Mark affected data pending in the graph, because a caller that loses the
result of an edit could not recover it. Clear marks one datum at a time.

Use the standard library's SQLite in a separate file with our own semantics.
A graph service or a Rust or C++ engine adds a dependency or a build without
a measured need: tracing 100,000 chained operations took about a second.
`tests/test_logical.py` compares random edits with a separate set-based model
and covers deep and diamond graphs, rollback, a killed writer and file damage.

The graph trusts declarations. It cannot detect a missing input or a false
assumption. It has no history, runner, early cutoff for unchanged content or
link to evidence records. Existing evidence and workflow contracts remain in
force. Revisit the engine if real graphs make traversal the bottleneck, and
the single producer if one datum needs independent justifications.

## Deferred ideas

Ideas we considered and explicitly chose not to decide or build yet. Add new
deferred ideas here instead of opening a numbered decision.

- **Separate language for research arguments.** Leave optional while testing
  whether a new agent can reassess a finding from explicit links and versioned
  assumptions. In a local check of
  [Lara v0.3.8 example S4](https://github.com/ARA-Labs/Lara/blob/v0.3.8/examples/S4/example.lara#L98-L123),
  removing only the link from the audit to the comparison premise restored
  support even though the audit remained present; an agent still has to
  identify the relevant evidence. Revisit a dedicated checker if agents
  repeatedly mishandle competing justifications or objections to objections,
  and measure the cost of creating and reviewing its inputs.
- **Infer scientific validity from dependency changes.** A changed input can
  flag affected work, but whether a conclusion survives depends on the
  scientific criterion. Revisit automation for a specific declared check with
  examples of both harmless and consequential changes.
- **Memory pressure and preemption (from D37).** Keep peak-based reservations
  and bounded OOM retries rather than Poisson's input-size predictions, live
  pressure sampling and preemption. Revisit if representative runs show
  avoidable kills or idle capacity (preemption would need safe retry rules).
- **Workflow authoring sugar (from D37).** Keep explicit tasks and recorded
  expansion decisions rather than lazy futures, branch selection and automatic
  parameter discovery. Revisit when porting a branching study reveals repeated
  orchestration code, while preserving offline inspection of decisions.
- **Cache lifecycle (from D37).** Defer automatic eviction and pinning. Revisit
  when retained data strains a study's storage budget and there is a way to
  distinguish disposable copies from evidence needed for replay.
- **Short-task overhead optimization (from D37).** Keep the current staging and
  verification path. A single seven-stage warm run took about 189 ms in the
  native pool and 11 ms in Poisson; repeat in alternating order and separate
  startup, staging and verification costs before optimizing.
- **Matched DelftBlue cluster comparison (from D37).** Defer a matched
  DelftBlue study until both runners handle actual outputs under the same
  allocation limits, inputs and failure scenarios. Compare verified results,
  utilization, wait times and total cost before choosing a runner on
  performance.
- **[Binary layout metadata](decisions/field-study-requests.md#2-describe-binary-outputs) (medium).**
  Describe the saved bytes first. Defer numerical extraction until an
  independent reader can check the conversion.
- **[Withdrawal and replacement previews](decisions/field-study-requests.md#3-explain-withdrawal-impact-and-preview-input-replacement) (hard).**
  After [D55](#d55-explain-stage-dependencies-while-keeping-plan-wide-blocking),
  preview input substitutions and compare reuse predictions with actual reruns
  before relaxing plan-wide blocking.
- **[Cross-project provenance](decisions/field-study-requests.md#4-import-evidence-across-projects) (hard).**
  Start with a frozen, verified import. Live support needs a policy for
  missing parents, later withdrawals and divergent histories.
- **BLAKE3 hashing for records and blobs.** Keep SHA-256 while using Python's
  standard library with no extra dependency keeps record and snapshot hashing
  simple and compatible across stores. Revisit BLAKE3 if profiling shows blob
  hashing (rather than disk I/O or Python startup) dominates real multi-gigabyte
  studies, noting that changing the hash changes every content-addressed ID.
