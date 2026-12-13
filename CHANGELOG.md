# Changes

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
