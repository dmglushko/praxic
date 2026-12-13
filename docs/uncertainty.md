# Summarize paired differences across replicates

[`review_protocol`](review-protocol.md) pairs a baseline and a candidate
method within each declared case. When the cases include a replicate
identifier, such as a random seed, `paired_uncertainty` groups the paired
differences of each condition across its replicates and reports their
mean, spread and a bootstrap interval of the mean.

Try the [paired Monte Carlo example](replications.md).

```sh
python examples/replications.py --out runs/paired
praxic uncertainty runs/paired --protocol examples/replications-review.json --replicate seed
```

```python
from praxic import paired_uncertainty

result = paired_uncertainty("runs/solvers", "solver-review.json", replicate="seed")
print(result["status"])                    # complete, unmet or incomplete
for group in result["groups"]:
    summary = group["summary"]
    if summary is not None:
        print(group["match"], summary["mean"], summary["interval"])
    for caution in group["cautions"]:
        print("  ", caution)
```

## How it works

1. `review_protocol(source, protocol)` runs exactly once. It reads the
   data, applies every protocol check, selects the actual observation of
   each method that meets the target or budget, and pairs the methods
   within each declared case. Its result is the only input to the summary
   and is returned unchanged under `result["review"]`, together with its
   row indices, `source_sha256` and protocol `sha256`.
2. `replicate` must be one of the protocol's `review.match` columns.
   Cases that agree on every other match column form one group. With
   `match: ["dataset", "seed"]` and `replicate="seed"`, each dataset is a
   group and its seeds are the replicates.
3. Within a group each replicate contributes one paired delta, the
   candidate value minus the baseline value of the review metric, taken
   from the same case. The metric is `cost` when the protocol sets a
   `target` and `quality` when it sets a `budget`.
4. Each complete group gets its own summary. Groups are never pooled.

Identifiers keep their JSON type, as in the review: `1`, `1.0`, `true`
and `"1"` are different groups or replicates, and a saved artifact is
identified by its content ID. CSV fields are strings, so a protocol for CSV
data declares replicate values as strings.

## Options

| Option | Default | Rule |
| --- | --- | --- |
| `replicate` | required | A column listed in the protocol's `review.match`. |
| `confidence` | `0.95` | A number strictly between 0 and 1. |
| `resamples` | `10000` | An integer from 1,000 to 1,000,000. Each tail of the interval must hold at least 10 resampled means, so `resamples * (1 - confidence) / 2 >= 10`. |
| `seed` | `0` | An integer. |

Invalid options raise `ValueError` before any data is read. A replicate
that is not a match column raises `ValueError` once the protocol is
parsed. An invalid
protocol raises `ValueError` and an unreadable file `OSError`, as in
`review_protocol`. A request that would take more than 20,000,000
bootstrap draws in total (`resamples` times the number of summarized
pairs) raises `ValueError` after the review; lower `resamples` in that
case.

## Result

The result is strict JSON: no `NaN` or infinity.

| Field | Meaning |
| --- | --- |
| `format`, `version` | `"praxic-paired-uncertainty"` and `1`. |
| `status` | `complete`, `unmet` or `incomplete`, see below. |
| `issues` | The review issues, plus any summary issue. |
| `replicate`, `group_by` | The replicate column and the remaining match columns. |
| `metric`, `better` | The compared column and whether lower or higher values are better for it. A cost comparison is always `lower`. |
| `delta` | Always `"candidate minus baseline"`. |
| `method`, `confidence`, `resamples`, `seed` | How the intervals were computed. |
| `assumptions` | Fixed statements of what the summary assumes. |
| `groups` | One entry per group, in the order of the protocol's cases. Empty when the status is `incomplete`. |
| `review` | The complete `review_protocol` result. |

Each group has:

| Field | Meaning |
| --- | --- |
| `match` | Values of the `group_by` columns. `{}` when the replicate is the only match column. |
| `status` | `complete`, or `unmet` when some replicate has no delta. |
| `replicates` | Replicate values in declared order. |
| `pairs` | Per replicate: `replicate`, the selected `baseline` and `candidate` observations (source row `index`, `progress`, `quality`, `cost`), `delta` and `direction`. |
| `unmet` | Replicates without a delta and which side (`baseline`, `candidate`) missed the bound. |
| `counts` | Number of `improved`, `regressed` and `unchanged` pairs. |
| `summary` | `null` for an unmet group. Otherwise `n`, `mean`, `std`, `standard_error` and `interval` (`lower`, `upper`, `confidence`). |
| `cautions` | Plain statements about limits of this group's summary. |

`std` is the sample standard deviation (divisor `n - 1`) and
`standard_error` is `std / sqrt(n)`. Mean and variance are computed
exactly from the deltas and rounded to a float once, so large integer
costs and values of very different size are not rounded away. A statistic
outside the float range is reported as `null` with a caution. A delta that
cannot be converted to a float at all makes the result `incomplete`.

### Status

| Status | Meaning |
| --- | --- |
| `complete` | The review was `comparable` and every group has a summary. |
| `unmet` | The review was `unmet`: some replicate has no admissible observation within the target or budget. Its delta is unknown and is never treated as zero. Groups that contain such a replicate have `summary: null`. Groups without one are summarized. |
| `incomplete` | The review was `incomplete` (missing or undeclared cases, failed checks, unreadable data), or a delta could not be summarized. `groups` is empty. |

## The interval

The interval is a percentile bootstrap of the mean. For each of
`resamples` rounds, the replicate pairs of the group are drawn with
replacement, `n` at a time, and their mean delta is recorded. Resampling
whole pairs keeps each baseline and candidate observation together. The
bounds are the `(1 - confidence) / 2` and `(1 + confidence) / 2` quantiles
of the resampled means, interpolated linearly between order statistics.
A group with a single replicate has no spread and no interval. When all
deltas are equal, the interval is that single value.

The intervals are deterministic. Each group draws from its own generator,
seeded from `seed` and the group's typed identity, and resamples the
replicates in a canonical order. The same data, protocol and options give
the same result, and reordering cases or adding another group does not
change a group's interval. The pseudo random generator is Python's
`random.Random`, so a different Python implementation could give other
draws.

## What the summary does not claim

- Replicates come only from the declared replicate column. Repeated
  timings of one stage, cache hits and the progress series within one case
  are never counted as replicates. The review selects a single observation
  per method and case, and two rows with the same case and progress make
  the result `incomplete`.
- The bootstrap treats the replicates of a group as independent and
  exchangeable. A distinct seed label does not show that. Replicates that
  share a cached stage, a data split or a hardware state can be correlated,
  and the interval would then be too narrow.
- With few replicates the percentile interval tends to be too narrow, and
  only a small number of distinct resamples exist. Groups with fewer than
  10 replicates carry a caution saying so.
- Zero observed spread does not mean zero uncertainty.
- Groups are summarized separately and never averaged together. An
  interval that excludes zero for one group says nothing about the others.
- Nothing here is a significance test or a correction for comparing many
  groups.
