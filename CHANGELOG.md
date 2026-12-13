# Changes

## 0.8.0

- Select a [workflow point](docs/workflow-selection.md) in Studio or the CLI.
  Guard it against changes to the saved workflow. Limited and selected
  [static sweeps](docs/workflow-paths.md) skip excluded combinations.
- [Explore and verify figures](docs/figures.md) with a source branch for
  every marker. Check [single-result citations](docs/citations.md) and
  coverage in both Praxic and standalone Review.
- [Record notes and inspect evidence](docs/study-studio.md) in Studio.
  Share selected files, [merge notebooks](docs/study-merge.md) and keep
  draft notes when another writer updates the study.
- [Read-only MCP](docs/agents.md) can return citations, verify them and
  inspect links between notes. Sharing a note's text requires an operator
  opt-in and a request for a specific entry.

## 0.7.0

- Pick a package and optional features in the [setup window](docs/offline-install.md).
  Verify offline kits before installation. Terminal setup remains independent of Tk.
- [Compare shared settings](docs/config-compare.md) against machine limits in
  Studio or the CLI. Guard imports against changes to the previewed files.
- [Develop modules in Studio](docs/module-studio.md). Edit declarations and
  source, check Python syntax, compare fresh outputs with [reference cases](docs/conformance.md)
  and share a verified inventory. The standalone Cache package also runs these checks.
- Share a [locked catalog](docs/catalog-exchange.md) in one file. Inspection
  and restore use the same bytes as the integrity check.
- [Prepare an agent job](docs/approvals.md) from a saved workflow with explicit
  raw data consent and operator-selected limits. The default allows one plan
  and zero runs.

## 0.6.0

- Build and confirm a [batch in Studio](docs/queue-studio.md). Monitor it
  from another window or the CLI. Pause admissions, continue, cancel,
  delay retries and resume verified successes. Individual supervisors
  enforce timeouts even during large input checks.
- Share [versioned starter projects](docs/starter-library.md) with an
  offline library. Verify their SHA-256 pins before creating an editable copy.
- Check [units, data types, shapes and coordinate frames](docs/port-contracts.md)
  when connecting declared file ports. Edit file properties in Studio.
- Plan [resident computations](docs/resident-graph.md) in both Praxic and
  the standalone Resident package. Choose device transfers explicitly
  and release temporary handles after their last use.

## 0.5.0

- Create one of six [running projects](docs/starters.md) with `praxic new`.
  Edit typed connections and parameter sweeps in [Studio](docs/workflow-studio.md)
  or through [Python](docs/authoring.md).
- Limit new requests during workflow runs, inspect saved branches and
  [check the effect of changes](docs/impact.md). A changed declaration
  during a checked run makes the saved evidence incomplete.
- Check Python distribution pins for modules. Queue both scripts and
  workflows with fingerprints for declared inputs and code.
- Preview a [project handoff](docs/project-handoff.md), transfer optional
  settings and selectively share [study evidence](docs/study-exchange.md).
- Allow an operator to approve a fully pinned workflow on the separate
  [MCP jobs server](docs/agent-jobs.md).

## 0.4.0

- Configure a project or a machine with [Studio or the CLI](docs/settings.md).
  The optional desktop window and [offline Review](docs/visual-review.md)
  use a dark theme. Both use the same operations as the CLI.
- Choose one of six [scientific presets](docs/presets.md). Build
  [typed workflows](docs/workflows.md) and share modules through a
  [local catalog](docs/catalog.md) or an [offline project](docs/project-handoff.md).
- Install [Resident](packages/resident) on its own for CPU and GPU object
  reuse. Transfer [verified cache entries](docs/cache-exchange.md) and
  [package wheels for disconnected machines](docs/offline-install.md).
- Plan and run trusted scripts with a [stage budget](docs/launch.md).
  Schedule [local jobs](docs/queue.md) and generate [Slurm scripts](docs/slurm.md).
- Link claims and changing evidence in [study notebooks](docs/studies.md).
  Replay flags changed measurement defaults.
- Keep read-only evidence tools separate from the opt-in
  [approved jobs MCP server](docs/agent-jobs.md).

## 0.3.0

- [Replay packaged experiments](docs/replay.md) with an empty cache and
  independent checks. Compare every saved output with `compare --all-outputs`.
- Record [adaptive decisions](docs/choices.md) and detect changed values
  behind stable labels. Choices now need distinct string labels.
- Calculate [paired uncertainty](docs/uncertainty.md) across declared
  replicates, with a [Monte Carlo example](docs/replications.md).
- [Export and check CSV tables](docs/tables.md) with per-cell provenance.
- Add read-only MCP tools for reproduction comparison and paired uncertainty.

## 0.2.0

- Install [Cache or Review independently](docs/installation.md). Run one
  command with `Cache.run` or `praxic exec` and reuse its results in experiments.
- Check methods against a versioned list of cases, references, units and
  constraints with `praxic review --protocol`.
- Inspect possible downstream file dependencies and audit fresh measurements
  across runs. Each measured execution gets an ID to track reuse.
- Add JSON summaries and optional branch limits to local experiments.
- Expose six read-only tools through the optional [MCP server](docs/agents.md).

## 0.1.1

- Compare two methods at a fixed quality target or cost budget with
  [review](docs/review.md). Use a saved run, a CSV file or Python records.
- Run the [quadrature example](examples/quadrature.py) to compare methods
  on two problems with exact references.
- Preserve the order of positional paths and repeated flags in CLI stage
  identities. Those stages will recompute once after upgrading. Existing
  keys for distinct named flags are unchanged.

## 0.1.0

- Initial standalone runner with an artifact cache, adaptive experiments,
  local workers, an experimental shared-filesystem pool and saved runs.
- Add machine-readable plans, explanations, checks and paired comparisons.
- Include optimization and stochastic simulation examples.
