# Pair randomized methods by seed

[The experiment](../examples/replications.py) estimates the integral of
$x^8$ on $[0,1]$. The exact value is $1/9$. Which method gives a smaller
absolute error after eight function evaluations?

Run from the repository root with Praxic installed. Use a fresh cache to see
the difference between computing the estimates and loading them again.

```sh
export PRAXIC_CACHE_DIR="$(mktemp -d)"
python examples/replications.py --out runs/cold
python examples/replications.py --out runs/warm
praxic verify runs/cold examples/replications-checks.json --json
praxic review runs/cold --protocol examples/replications-review.json --json
```

The cold run computes 24 branches. The warm run reuses all 24. Either run
gives the same verification and review outcomes.

## Read one pair

Each method starts a fresh random generator with the same string seed,
such as `seed-01`. For draw $i$ from 0 through 7, plain Monte Carlo evaluates
the function at $u_i$, a uniform draw on $[0,1)$. Stratified Monte Carlo
uses $(i+u_i)/8$, placing one point in each of eight equal intervals.
Both estimates average the eight function values.

The [review protocol](../examples/replications-review.json) matches on
`case` and `seed` and lists all 12 expected pairs. It records progress as
`samples` and measures cost as `evaluations` counted inside the integrand.
The budget sets an upper limit. An equality constraint also catches a
method that used fewer calls. The [column declaration](../examples/replications-columns.json)
preserves seed labels such as `seed-01` when exporting to CSV.

A pair's `delta` is stratified `absolute_error` minus plain `absolute_error`.
For `seed-01`, the error fell from 0.05244 to 0.03838, giving a delta of
about -0.01406. Stratification improved seven
pairs and lost five. The [verification checks](../examples/replications-checks.json)
pass for both methods on every seed. They check eight calls and absolute
error below 0.125 per branch. That threshold is specific to this example
and gives no guarantee for a new seed.

## What counts as a replication?

The two estimates within a pair share random draws and are dependent.
Treat the 12 separately seeded streams as independent replications for
this experiment. Distinct seeds alone do not prove independence.
The warm run adds no observations. All pairs use one integrand and one
budget, so the win count says little about other functions or budgets.

## Estimate a paired difference and check an exported table

```sh
praxic uncertainty runs/cold --protocol examples/replications-review.json --replicate seed
praxic table export runs/cold runs/observations --columns examples/replications-columns.json
praxic table check runs/cold runs/observations --columns examples/replications-columns.json
praxic uncertainty runs/observations/table.csv --protocol examples/replications-review.json --replicate seed
```

The mean of the 12 paired differences is about -0.0273. The default 95%
bootstrap interval is approximately [-0.0463, -0.00865]. The interval
summarizes the observed pairs under the independence assumption. It gives
no guarantee that stratification improves every seed.

Both inputs give the same estimate. The [table check](tables.md) rederives
the CSV and its cell-level provenance from the original report. Keep
the expected column declaration and source digest with your study.
Reviewing a CSV directly can only use the values in it.
