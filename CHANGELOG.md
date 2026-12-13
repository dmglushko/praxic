# Changes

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
