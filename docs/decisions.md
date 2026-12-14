# Design decisions

This log reconstructs choices visible in shipped behavior. The final
section separates proposals from experiments. For a change of direction,
keep the old entry, link its replacement and record the evidence that
changed the decision.

## D1. Keep result-dependent choices in Python

**Adopted** in `4958e80` and `e4f5034`. A refinement step may need a
computed error before it can choose the next mesh. Requiring every branch
up front would exclude this case. A cold [plan](execution.md) can therefore
be partial. Show the unresolved read and provisional counts. Keep static
[workflows](workflows.md) available when the connections are known.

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
[choice replay](choices.md) for the limits on custom values. Keep this
separate from [executing a saved experiment again](replay.md).

## D4. Require evidence appropriate to the claim

**Adopted** in `13b1713` and `0ae0d08`. Reusing a solve also reuses its
recorded time. Counting that as a fresh timing inflates the sample size.
Use the [measurement audit](measurements.md). Likewise, if both methods
omit the same hard case, pairing observed rows will hide the omission.
Use a [protocol](review-protocol.md) to declare expected coverage before
making a completeness claim. Keep exploratory CSV review available.

## D5. Keep domain adapters and execution authority separate from inspection

**Adopted.** A domain package can supply its own stage defaults and
validation rules. [General modules](modules.md) declare their own ports
and dependencies. Treat imported code as trusted executable code.
The [evidence server](agents.md) reads saved results. Running a proposed
[job](agent-jobs.md) requires a separate service and approval path.
Do not add execution as a side effect of reading a report.

## D6. Resolve main to a commit before updating

Pip skipped a remote update when two commits had the same development
version. Installing a temporary checkout replaced the code but left
`pip freeze` pointing at a deleted directory. The [updater](installation.md)
pins the Git commit, resolves dependencies and forces a reinstall of
Praxic alone if the installed revision still differs. This can require a
second fetch. Revisit when each published build has a distinct version.

## D7. Keep Studio separate from project execution

Qt launched workflow jobs with its own interpreter. The Poisson project
pins another runtime, and WSLg made it hard to observe popup rendering.
The [web pilot](web-studio.md) serves bundled assets on loopback and runs
the existing CLI with a bound interpreter. Branch and cycle tables load
from original reports without converting them. A second interface adds
maintenance work. Keep both existing editors until the [migration checks](studio-migration.md)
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

The [solver rehearsal](../examples/imports/) exposed two different
stopping criteria with the same numeric value. A shared tolerance
would have hidden the difference. Use two ordinary checker stages with
shared reference bindings and a separate recorded acceptance rule.
The [signal example](composites.md) also needs the individual stages
to remain visible when a change invalidates only one pass. Expand
templates into a finite graph at insertion. A captured command sequence
can instead use one scratch directory and one cache entry.

Expansion keeps the existing runner, cost traces and artifact identities.
An insertion has no live link to later template edits. File boundaries
also limit resident execution. Revisit nested runtime calls when a
demonstrated workload needs live updates or resident objects between
stages. Neither alternative has a comparative trial here.

## Considered, with no recorded comparative trial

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
