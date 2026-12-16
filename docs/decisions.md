# Design decisions

D1 through D9 describe the previous implementation preserved on
`dm/pre-ai-first`. [D10](#d10-start-the-new-design-with-a-local-recorder-and-evidence-checker)
starts the new design. The final
section separates proposals from experiments. For a change of direction,
keep the old entry, link its replacement and record the evidence that
changed the decision.

## D1. Keep result-dependent choices in Python

**Adopted** in `4958e80` and `e4f5034`. A refinement step may need a
computed error before it can choose the next mesh. Requiring every branch
up front would exclude this case. A cold [plan](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/execution.md) can therefore
be partial. Show the unresolved read and provisional counts. Keep static
[workflows](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/workflows.md) available when the connections are known.

## D2. Separate request identity from result identity

**Adopted** in `4958e80` and `54e82ae`. Rebuilding a generator can change
its executable while leaving its dataset byte-identical. Keying downstream
work on the entire upstream history would throw away valid reuse.
Conversely, ignoring executable changes could skip a necessary run.
Declare dependencies and inspect the request. Byte equality alone cannot
establish scientific equivalence between differently encoded datasets.

## D3. Check what a replayed choice means

**Strengthened** in `367273d` and `5585909`. A selected index and label
can stay fixed while an option's value changes. Check the ordered labels
and supported value digests, including unselected options. See
[choice replay](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/choices.md) for the limits on custom values. Keep this
separate from [executing a saved experiment again](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/replay.md).

## D4. Require evidence appropriate to the claim

**Adopted** in `13b1713` and `0ae0d08`. Reusing a solve also reuses its
recorded time. Counting that as a fresh timing inflates the sample size.
Use the [measurement audit](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/measurements.md). Likewise, if both methods
omit the same hard case, pairing observed rows will hide the omission.
Use a [protocol](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/review-protocol.md) to declare expected coverage before
making a completeness claim. Keep exploratory CSV review available.

## D5. Keep domain adapters and execution authority separate from inspection

**Adopted.** A domain package can supply its own stage defaults and
validation rules. [General modules](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/modules.md) declare their own ports
and dependencies. Treat imported code as trusted executable code.
The [evidence server](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/agents.md) reads saved results. Running a proposed
[job](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/agent-jobs.md) requires a separate service and approval path.
Do not add execution as a side effect of reading a report.

## D6. Resolve main to a commit before updating

Pip skipped a remote update when two commits had the same development
version. Installing a temporary checkout replaced the code but left
`pip freeze` pointing at a deleted directory. The [updater](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/installation.md)
pins the Git commit, resolves dependencies and forces a reinstall of
Praxic alone if the installed revision still differs. This can require a
second fetch. Revisit when each published build has a distinct version.

## D7. Keep Studio separate from project execution

Qt launched workflow jobs with its own interpreter. The Poisson project
pins another runtime, and WSLg made it hard to observe popup rendering.
The [web pilot](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/web-studio.md) serves bundled assets on loopback and runs
the existing CLI with a bound interpreter. Branch and cycle tables load
from original reports without converting them. A second interface adds
maintenance work. Keep both existing editors until the [migration checks](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/studio-migration.md)
cover the workflows they own. Revisit the frontend stack if the graph or
review interactions outgrow the current dependency-free implementation.

## D8. Retire the separate Qt Studio

The web application now routes the previous editor commands to browser
views and uses the headless configuration, authoring, study and queue
APIs. A Chromium run edited settings, executed six workflow branches,
generated a citation and reran one point using cached requests. Maintaining
another renderer duplicated state and required native libraries on WSL.
Keep the command aliases and file formats. Revisit the browser approach
if the project-directory boundary, browser support or accessibility blocks
a demonstrated workflow. The separate Poisson application remains the
reference for domain-specific features.

## D9. Expand graph templates and save comparison boundaries

The [solver rehearsal](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/examples/imports/) exposed two different
stopping criteria with the same numeric value. A shared tolerance
would have hidden the difference. Use two ordinary checker stages with
shared reference bindings and a separate recorded acceptance rule.
The [signal example](https://github.com/dmglushko/praxic/tree/dc6cbc88a25757bb167d009cb1a2bea17ec311a9/docs/composites.md) also needs the individual stages
to remain visible when a change invalidates only one pass. Expand
templates into a finite graph at insertion. A captured command sequence
can instead use one scratch directory and one cache entry.

Expansion keeps the existing runner, cost traces and artifact identities.
An insertion has no live link to later template edits. File boundaries
also limit resident execution. Revisit nested runtime calls when a
demonstrated workload needs live updates or resident objects between
stages. Neither alternative has a comparative trial here.

## D10. Start the new design with a local recorder and evidence checker

**Adopted.** Build separately from the
existing application. An external agent chooses experiments. Start with
an isolated Python 3.11+ standard-library CLI, immutable JSON records,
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

## Considered, with no recorded comparative trial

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
- **Build on an existing workflow engine.** The original discussion
  considered Snakemake, Nextflow and redun. We have no head-to-head result
  ruling them out. Revisit with one adaptive experiment, a cold partial
  plan, an executable change producing identical output and a saved
  comparison. Measure how much application glue each requires.
- **Infer scientific validity from dependency changes.** A changed input
  can flag affected work. Whether a conclusion survives depends on the
  scientific criterion. Revisit automation for a specific declared check
  with examples of both harmless and consequential changes.
- **Require a complete research environment at adoption.** Keep the
  small packages usable independently. Test the cost of onboarding with
  new users before introducing a mandatory service or editor.
