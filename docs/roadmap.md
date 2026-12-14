# The Praxic roadmap

A researcher develops a method on a laptop. A colleague combines it with an
existing method, runs a study on a cluster and shares a figure. A reviewer
selects a point, checks the inputs and repeats just that calculation. Six
months later, the lab changes a reference dataset. Everyone can see which
results, figures and conclusions need another look.

That is the end-to-end test for Praxic. Someone who only wants to cache a
command or compare a CSV file should be able to stop there.

## What to expect

| Stage | What a user can do | State |
| --- | --- | --- |
| 1. Independent tools | Cache one command, branch on results, review an existing dataset and check saved evidence | Available |
| 2. Research projects | Install a preset, contribute a method, configure two machines, move a project and control its resources | Available locally and offline |
| 3. Shared studies | Explore results visually, trace claims, collaborate through a catalog and give an agent bounded tasks | Local tools available, shared services planned |
| 4. Research environment | Edit methods and workflows visually, refresh affected results and manage distributed experiments | Visual editing, local scheduling and impact checks available, distributed management planned |
| 5. Executable publications and discovery | Reproduce figures independently, evaluate new algorithms against protected tests and prioritize experiments by expected value | Research |

The stages overlap. The sections below distinguish working features from
work in development, engineering plans and open research questions. A plan
is not an API guarantee. The [changelog](../CHANGELOG.md) records shipped
interfaces and the [installation guide](installation.md) covers what you
can install today.

## 1. Independently useful components

**Available.** [Cache](../packages/cache) wraps a program and tracks
requests and output bytes. The [runner](execution.md) adds command and
Python stages, conditional choices, shared work and an experimental worker
pool. [Review](../packages/review) accepts reports, CSV and Python records
without a runner. [Read-only MCP tools](agents.md) expose saved evidence.
[Examples](../examples/README.md) cover optimization, quadrature and
replicated simulation.

**Available.** Install [Resident](../packages/resident) for live objects,
Review for [presets](presets.md), or Cache for [cache exchange](cache-exchange.md)
and module commands. The [installer](offline-install.md) prepares offline
kits and refreshes them with a pinned replacement wheel. Component tests
check imports and install the wheels in isolated environments. The [browser interface](settings.md) is optional. Moving to the
full runner preserves cache, report and protocol files.

**Planned.** Maintain one set of versioned contracts for artifacts, stage
requests, resources, decisions, measurements and evidence. Give Analysis,
HPC adapters, agent tools and Studio explicit dependency boundaries. Split
additional distributions where an independent user needs them. Build
wheels, source archives and offline installation kits with a compatibility
matrix, constraints files, examples and migration checks. Publish signed
release artifacts and package-index installs after naming and release
ownership are settled.

**Acceptance test.** On clean machines, install just Review and open a
colleague's results, install just Cache and reuse a calculation, then add
the runner and run the same calculation with zero additional executions.
Test upgrades, mixed versions and unsupported formats explicitly.

## 2. Installation and settings

**Available.** [Studio and the CLI](settings.md) edit portable projects
and local machine defaults. Inspect the source of each effective value,
change individual fields and run [hardware diagnostics](doctor.md).
Profiles cover quick starts, development, research, HPC and publication.
Workflow plans and runs can select a reviewed project file explicitly and
report the effective settings digest.

The table describes the full scope. See the [version 1 fields](settings.md#version-1-fields)
for the current controls.

| Settings area | Scope and intended controls |
| --- | --- |
| Project | Preset, case definitions, units, metric roles, seeds, repetition policy, quality gates and default views |
| Execution | Local or scheduler backend, workers, CPU affinity, threads, RAM, GPU IDs, device memory, wall time, priorities, failure handling and retries |
| Cache and storage | Local and shared roots, quota, eviction, retention, integrity checks, dependency policy, temporary files and permitted transfers |
| Reproducibility | Environment capture, hardware compatibility, source snapshots, deterministic checks, independent replay and evidence retention |
| Development | Source roots, native toolchains, build presets, libraries, language servers, environment selection and module discovery |
| Sharing and agents | Project roots, export policy, trusted publishers, allowed commands, spend limits and confirmation requirements |

**Available.** The [setup window](offline-install.md) selects components
and verifies offline kits. [Configuration comparisons](config-compare.md)
show file changes, effective values and local resource ceilings before import.

**Planned.** Add settings migrations, team policy files and dry-run diagnostics.
Keep secrets in external credential stores. Machine paths, account names,
credentials and scheduler partitions stay out of portable exports.
A command can override project defaults within a machine's limits. A
project cannot silently grant itself more resources or permission to run
code. Record the effective scientific settings in each study.

**Acceptance test.** Move a laptop project to a cluster using a second
machine profile. The settings window, CLI plan and agent plan agree on
the scientific request. Each reports its own hardware limits and explains
any incompatible request before allocating resources.

## 3. Researcher-written modules and connected workflows

**Available.** A [module manifest](modules.md) describes inputs, outputs,
parameters, ranges, resources, files and identity. Scaffold a module,
validate and inspect it without execution, then run it explicitly.
[Workflows](workflows.md) connect compatible named ports and can sweep
settings across several methods. The [draft editor](authoring.md) and
[Studio](workflow-studio.md) validate connections without running code.
Modules can require exact installed versions of Python distributions.
[Port contracts](port-contracts.md) check declarations of units, shapes,
data types and coordinate frames on connections before execution.
The [module editor](module-studio.md) edits the manifest and declared
source files. [Conformance suites](conformance.md) check fresh results
against reference bytes and numerical criteria. Studio can now
[import commands and functions](import-methods.md), compile one supported
[Eigen signature](library-adapter.md), insert [reusable subgraphs](composites.md)
and [compare paths](workflow-studio.md#compare-or-replace-a-path).

**Planned.**

- Check file payloads against declarations with domain readers, add
  explicit unit conversions and track coordinate transformations.
  Show data loss and precision changes before accepting an adapter.
- Add adapters for notebooks, more compiled libraries, containers and services.
  Give C, C++, Fortran, Julia, R and other languages the same file and
  metadata contracts. Keep argument conversion and input validation in one
  place. Show a generated invocation before running it.
- Extend declarative workflows with conditional stages, feedback loops,
  and checkpoints. Keep arbitrary Python
  available for decisions that depend on a value discovered at run time.
- Extend fixture and benchmark coverage across community modules. Compare a replacement against its
  predecessor without rewriting the surrounding workflow.
- Scaffold a development project with build, test, debug and documentation
  commands. Track compiler options, toolchain, generated files and build
  inputs. Integrate with native build systems and editor language servers.

**Acceptance test.** Someone outside the project packages an existing
method, connects it to a compatible evaluator and publishes its tests
without modifying Praxic. An incompatible input is refused with the exact
port and mismatch before an expensive job starts.

## 4. Domain presets and a contribution path

**Available.** [Presets](presets.md) describe cases, controlled variables, methods,
progress, quality, cost, direction, units, scales and constraints. A lab
can customize a text file or generate a [runnable project](starters.md)
for each of the seven presets, with editable code, data and a protocol.
The [time series starter](time-series.md) compares forecasts at rolling cutoffs.
The [contribution guide](../CONTRIBUTING.md) and its
[decay example](../examples/contributions/decay) show how to propose a
new method and validate it on a second installation. [Starter libraries](starter-library.md)
let a lab package its own example and review protocol, pin an exact version
and restore an editable copy through Studio or the CLI.

| Domain | Example study a domain package should support |
| --- | --- |
| Numerical methods and finite elements | Error against a reference, convergence under refinement, conservation, time and memory at fixed accuracy |
| Optimization and operations research | Feasibility, objective gap or best solution at a fixed evaluation budget across instances and starts |
| Stochastic simulation | Paired independent seeds, uncertainty, sample efficiency and stopping rules |
| Machine learning | Fixed dataset and split, validation quality, training budget, hardware and inference latency |
| Signal and image processing | Fidelity against a reference, sampling or resolution, throughput and visual differences |
| Time series and dynamical systems | Forecast horizon, stability, event timing and error over a shared time grid |

**Planned.** Let domains supply data readers, validators, converters,
reference implementations, verification suites, example workflows,
axis labels and default views. Start with declarative files. Give optional
executable extensions an explicit install and trust step. Include schema
versions and migration examples. Check new contributions in CI using small
public fixtures, license and attribution metadata, deterministic tests and
an independent reviewer. Support private catalogs under the same rules.

**Acceptance test.** A new discipline can supply its own terminology,
checks, plots and reference cases without changing the engine. A researcher
can start from plain measurements from a different tool.

## 5. Sharing across machines, teams and institutions

**Available.** Saved reports can retain their artifacts. [Replay
packages](replay.md) carry explicitly selected code and input files.

**Available.** [Project archives](project-handoff.md) list inputs by
digest and omit their bytes by default. [Study archives](study-exchange.md)
preserve linked claims and selected evidence. [Offline catalogs](catalog.md)
support exact locks and [single-file handoffs](catalog-exchange.md) for modules. [Cache exchange](cache-exchange.md)
checks content, detects conflicts and omits the producer's timings.

**Planned.**

1. Export a project with an inventory of code, pinned modules, presets,
   protocols, required data, licenses and environment versions. Choose
   metadata only, selected artifacts or a self-contained snapshot. Show
   the byte count, omitted private files and unresolved dependencies.
2. Install from a local folder, removable disk, Git revision or team
   catalog. Resolve names to immutable digests in a lockfile. Preview
   upgrades and incompatible changes. Allow rollback and offline mirrors.
3. Add a searchable community catalog with maintainers, compatibility,
   worked examples, citations, release signatures, revocation notices
   and reproducibility reports. Keep private projects usable independently.
4. Support read-only shared caches, local write layers, object stores,
   resumable chunk transfer, replication, explicit access control and
   audit logs. Verify content on arrival. A hash checks bytes. Trust in
   the producer is a separate decision.
5. Support shared study branches, comments and review of proposed results.
   Keep the original data owner in control of which inputs leave a site.

**Acceptance test.** A collaborator restores a study without access to the
original home directory, user account, cache or network. A project with
restricted data lists exactly what a local data steward must provide.

## 6. Scheduling and resource management

**Available.** The runner shares in-flight work, evaluates branches in
parallel under a core budget and supports a pool of workers.

**Available.** A [local queue](queue.md) schedules dependencies, priorities,
timeouts, retries with backoff and resumable output for scripts and typed
workflows. Jobs reserve CPUs, memory and visible GPUs. [Studio](queue-studio.md)
and the CLI can pause admissions, continue a batch or cancel it. A saved
plan and file digests bind the launch to the confirmed work.
[Shared resource pools](queue-resources.md) coordinate participating queues
on a Linux host. [Slurm scripts](slurm.md) and [workflow arrays](slurm-workflow.md)
support planning, workers and collection. These have local integration tests with scheduler substitutes.
A real cluster trial is still needed.

**Planned.**

- Support a durable scheduler that survives logout. Cover recurring and
  event-triggered studies, deadlines, fair sharing, dependencies between
  studies and resource reservations across hosts.
- Use measured peaks and hardware topology to advise on thread counts,
  NUMA placement, oversubscription, memory pressure and GPU concurrency.
  Support hard limits through operating system or scheduler controls where
  available. Expose actual usage, queue time and failed work separately.
- Extend Slurm to heterogeneous arrays, preemption, checkpoint recovery,
  status and accounting. Add adapters for other batch systems and remote
  workers. Keep submission a separate, explicit action.
- Prefer workers that already hold expensive inputs. Show transfer cost,
  scratch capacity and cache reuse alongside CPU hours, GPU hours, wall
  time, spend and remaining budget. Replan as branches appear.
- Exercise worker loss, network partitions, clock skew and interrupted
  writes. Recover leases safely and label work whose completion is unknown.

**Acceptance test.** A memory-heavy job and two GPU jobs share a machine
without double allocation. Interrupt a worker and resume only missing work.
Repeat with a real cluster allocation and compare accounting with the
scheduler before claiming production support.

## 7. Data placement, memory and GPU execution

**Available.** [Resident sessions](resident.md) keep objects in one
process, with explicit lifetimes, accounting and release. The
[GPU example](resident-gpu.md) passes a device buffer to another operation
without copying it through host memory or disk. Driver allocations and
temporary library workspaces remain outside session accounting.
[Resident graphs](resident-graph.md) plan per-device peak storage for
declared objects and release intermediates after their last consumer.
Transfers require explicit code. A full device can refuse a stage without
writing its payload to disk. A [Resident stream](resident-stream.md)
processes a larger logical input with one block and a fixed accumulator.

**Planned.** Extend placement to file workflows and remote workers. Policies include
ephemeral host memory, device-only, shared memory, local scratch, durable
cache and remote storage. Specify whether to spill, checkpoint, evict,
recompute or fail when space runs out. Honor no-disk and no-host-copy
constraints even under pressure. Show the planned copies and their cost.

Integrate zero-copy array interfaces, device streams and events, buffer
ownership, pinned memory, allocation pools and multiple devices. Support
chunked arrays and streams larger than memory. Coordinate transfers with
scheduling and acknowledge external allocations. Explicitly materialize
only outputs needed for durable comparison. A handle lost on worker exit
cannot support a future cache hit.

**Acceptance test.** Instrument a multi-stage GPU pipeline on real hardware.
Check the device and buffer identity, transfers and peak memory. Force
insufficient memory and worker loss. Confirm no forbidden intermediate
appears in a temporary directory, saved run, log or transfer.

## 8. Cache correctness, dependencies and adaptive execution

**Available.** Request keys and output identities are separate. A changed
executable can give byte-identical results and preserve downstream reuse.
Praxic tracks declared code and inputs, selected shared libraries and
[adaptive decisions](choices.md). Python stages also track static local
imports. Dynamic imports need explicit declarations. Plans stop at an unknown read.

**Planned.**

- Explain every cache decision with the changed component, affected
  outputs and the next step. Add conservative, development and publication
  policies covering environment, platform, compiler, hardware and runtime.
- Track configuration reads, imports, file access, plugins, dynamically
  loaded and transitive libraries and optional build dependencies.
  Compare observed dependencies with declarations. Warn on gaps and keep
  unobserved paths explicit. A single observed execution cannot prove
  independence from an input.
- Measure hash cost for large data, support chunk identities and manifests
  and test incremental reuse after localized changes. Study symbol-level
  invalidation and canonical representations of structured data. Require
  a named, versioned equivalence rule before weakening byte equality.
- Test repeated outcomes, nondeterminism, stale metadata, interrupted
  writes and contention across filesystems. Provide cache inspection,
  retention previews, repair reports and storage accounting.
- Preserve the branch decision log and compare it with a replay. Detect
  changed labels, values, order, code and environment. Handle loops,
  data-dependent stopping and side effects with explicit checkpoints and
  recorded inputs. Never invent the unseen part of a plan.

**Acceptance test.** Change code, data, a linked library and an irrelevant
setting independently. Compare the reused result with an empty-cache
run. Report unnecessary computation separately from incorrect reuse.

## 9. Review, verification and statistical evidence

**Available.** [Protocols](review-protocol.md) specify expected cases,
bounds, units, constraints and reference identities. [Verification](verification.md)
checks explicit claims. [Measurement audits](measurements.md) separate
fresh observations from reused answers and flag inconsistent metrics.
Evaluations retain their source coverage. [Paired uncertainty](uncertainty.md)
uses declared replications. [Table exports](tables.md) preserve cell
provenance. [Reproduction checks](reproduction.md) compare recorded outputs.

**Available.** [Interactive Review pages](visual-review.md) link methods, curves,
selected observations, unmet bounds, regressions and individual source rows.

**Planned.** Add linked plots and tables, convergence estimates, residual
curves, distributions, Pareto fronts, field viewers, meshes, time-series
playback and side-by-side differences. Let users filter cases, change
axes and units, annotate outliers and save named views. Keep original
observations distinct from fitted or interpolated values. Regenerate only
affected analysis when a result changes.

Extend the evidence model to correlated trials, repeated measures,
heterogeneous machines, sequential experiments, multiple comparisons
and sensitivity to stopping rules. Record exclusions, missing data and
the design behind each estimate. Report byte agreement, numeric tolerance,
domain verification and performance replication separately. Expose
unknowns, conflicting evidence and assumptions individually.

**Acceptance test.** A faster but inaccurate implementation, a changed
reference, an absent case, a cached timing and duplicated samples cannot
produce an unqualified win. Every point in a published view links to the
source, transformation, units, method and decision rule.

## 10. Studio and reactive development

**Available.** [Studio](settings.md) edits the same files as the CLI,
creates runnable starter projects and shows hardware diagnostics. The
[visual editor](workflow-studio.md) connects typed ports, generates
setting forms, edits parameter sweeps, previews commands, launches local
jobs with budgets and writes interactive Review pages. Inspect saved
branches and [trace changes](impact.md) through connected modules.
The [queue window](queue-studio.md) edits local jobs, shows reservations,
opens logs and results and controls active batches.

**Available.** [Module development](module-studio.md) includes source and
manifest editing, syntax checks, local reference tests and sharing.
Select a [figure marker](figures.md) to find its result and rerun one
[workflow point](workflow-selection.md) against the original snapshot.
Studio can add a result to a [research notebook](study-studio.md).

The [workspace browser](workspace.md) finds projects and evidence, drafts
queues and checks figures, tables and citations. A [workflow comparison](impact.md)
can trace changed inputs to specific observations and claims.

**Planned.** Add an experiment builder for comparisons and adaptive decisions. Preview
the equivalent Python invocation. Preserve source
extensions that cannot round-trip through a graphical editor.

Provide build diagnostics, test results, dependency inspection and live
logs across remote workers. When an implementation changes,
preview what becomes stale, what would be reused and what another run would
cost. Refresh cheap local analyses automatically by choice. Require an
explicit budget before launching expensive work. A user selecting an
interesting region of a plot can propose a finer study there.

**Acceptance test.** Add a method, connect it, run a small case, change
one implementation and see the exact effect on a saved comparison.
A colleague can reproduce the workflow without opening a browser.

## 11. CLI, MCP and AI-assisted research

**Available.** The [agent guide](agents.md) describes structured commands
and a read-only server restricted to saved evidence. The server checks citations and
summarizes notebook relationships with text hidden by default. [Inspection](inspection.md)
traces likely downstream file dependencies. The [launcher](launch.md)
supports stage request budgets and timeouts. A separate [MCP job
server](agent-jobs.md) accepts named scripts and workflows with operator-approved
file pins and persistent request limits. Operators can [prepare a pinned job](approvals.md)
from Studio or the CLI. Script and workflow cancellation holds the launch
reservation through process cleanup. Trusted code still has the operating
system permissions of the account running it.

**Planned.** Use the same operations in Python, the CLI, MCP and Studio.
Provide concise summaries, stable identifiers, versioned JSON, pagination,
machine-readable errors, suggested repairs and idempotent retry rules.

| Task | Operations to expose |
| --- | --- |
| Discover | List modules, compatible methods, cases, available evidence and known failures |
| Develop | Scaffold a method, inspect dependencies, build it and run its conformance tests |
| Experiment | Explain a plan, estimate marginal cost, reserve a budget, run, cancel and resume |
| Analyze | Inspect changes, verify claims, compare methods, trace a regression and export a figure |
| Research | Record a hypothesis, attach evidence, find contradictions and propose the next study |

Separate read-only access from execution. Give an execution server an
explicit project allowlist, immutable approved entry points and limits on
jobs, time, storage and compute. Bound output and redact sensitive fields.
Avoid arbitrary shell tools. Record the requesting actor and exact request.
Coordinate multiple agents through shared reservations and durable results.
Keep independent reference cases, scoring rules and verification outside
the candidate's write authority.

**Acceptance test.** Give the same tasks to researchers and agents using
ordinary scripts, the CLI and MCP. Include changed thresholds, missing
pairs, stale timing, duplicate requests and hidden costs. Measure wrong
claims, useful results, total compute, context, elapsed time and human
interventions. Publish failures as well as successes.

## 12. Scientific memory, publications and discovery

**Available.** [Merge study notebooks](study-merge.md) into a new file.
A [single result citation](citations.md) identifies the report, branch,
output and coverage. [Figures](figures.md) can be independently rederived
from a report and a verified table. A saved point can still be checked
after moving those files to a different machine.

**Available.** A [portable study](studies.md) records questions, hypotheses,
observations, contradictory findings and evidence snapshots. Trace which
entries need review when inputs change. A stale dependency says something
needs rechecking. A researcher decides whether the conclusion still holds.
[Study excerpts](study-sharing-studio.md) flag potentially omitted observations,
including contradictory results, even after a merge.

**Planned.** Connect code revisions, datasets, environments, runs,
protocols, figures, discussions and citations. Support signed reviews,
independent replication, private evidence and archival exports. Build
executable publications where selecting a figure reveals its provenance,
reproduction cost and a constrained replay. Separate an author's package
from the environment and tests chosen by a reviewer.

**Research.** Rank potential experiments by expected information,
uncertainty, coverage, marginal cost, cache reuse and remaining budget.
Compare the policy against a grid, random sampling and expert choices.
Let optimization and algorithm-discovery systems propose candidates
through a common evaluation interface. Track negative results, guard
against overfitting to public checks and reserve independent cases.
Require independent replication before promoting exploratory gains.

**Acceptance test.** Replace one reference file and trace every affected
claim and figure while leaving independent studies intact. Rebuild a
publication on another machine and show exactly which checks agree,
disagree or cannot be evaluated.

## How we decide what is ready

For each component, demonstrate a small isolated install, an end-to-end
example and a failure case. Test compatibility with existing clients and
older saved data. Measure cold and warm runs, dynamic branching, storage
use and recovery under interruption. Document platform limits and what
has only been simulated.

For the project as a whole, invite researchers from unrelated disciplines
to package a method and reproduce a colleague's study without help from a
maintainer. Track setup time, manual steps, unexpected recomputation,
incorrect conclusions and the parts they replace with their own scripts.
Use those findings to prioritize the next release. Maintain a public
contribution guide, ownership for each interface, migration notes and a
path to propose changes to shared formats.
