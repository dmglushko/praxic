# Forecast daily demand

Run this [starter](starters.md) with the full package in a new directory.

```sh
praxic new demand --preset time-series
cd demand
praxic workflow run workflow.json --out run
praxic review run --protocol review.json
praxic workflow run . --out warm --require-cached
```

The last command should reuse all four branches. For a data-only example,
`praxic-review preset init time-series template` creates a [Review
template](presets.md) with placeholder observations. It does not run forecasts.

## Rolling-origin validation

The synthetic daily counts in `data.json` repeat a weekly pattern of
10, 12, 14, 16, 18, 8 and 6 items. Add 0, 4, 1, 5 and 2 respectively
to every day of weeks one through five.

At each cutoff, issue all three forecasts together. Lead one is the
first unseen day. Day indices start at zero and the ranges below include
both endpoints.

| Cutoff | One week of history | Two weeks of history | Scored days |
| --- | --- | --- | --- |
| 14 | 7 to 13 | 0 to 13 | 14 to 16 |
| 21 | 14 to 20 | 7 to 20 | 21 to 23 |
| 28 | 21 to 27 | 14 to 27 | 28 to 30 |

Earlier targets become known by the next cutoff. No forecast sees a
target from its own window, even at lead three. Progress is the lookback
in weeks. Every checkpoint scores the same nine targets.

- `trailing-mean` averages the entire history once at each cutoff and
  repeats that estimate for all three leads.
- `weekday-mean` averages the previous one or two observations for the
  same weekday as each forecast. At cutoff 14 with two weeks of history,
  the first prediction averages days 0 and 7 to get 12 items. Day 14
  has 11 items, so the absolute error is 1.

## Read the results

Each branch saves its forecasts by cutoff. Divide the sum of the nine
absolute errors by nine to get MAE in items. Cost counts historical
observations used as terms in the means, including repeated use across
cutoffs. It excludes scoring, slicing and elapsed time.

| Method | Lookback in weeks | Absolute error sum | MAE (rounded) | Terms |
| --- | ---: | ---: | ---: | ---: |
| trailing-mean | 1 | 30 | 3.333 | 21 |
| trailing-mean | 2 | 17.5 | 1.944 | 42 |
| weekday-mean | 1 | 30 | 3.333 | 9 |
| weekday-mean | 2 | 13.5 | 1.500 | 18 |

With a budget of 42 observations, Review selects two weeks for both
methods. These validation scores helped select the lookback. Reserve a
later test period to estimate performance after selection.

For your own data, preserve daily spacing and check when values actually
become available. Fit transformations separately on each history window.
Keep the `series`, `split` and `horizons` identifiers in `data.json`,
`workflow.json` and `review.json` consistent. The identifiers label the
case. Edit `experiment/experiment.py` to change the cutoffs or leads.
