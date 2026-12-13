# Compare methods at a common target or budget

A method might be faster at a lower accuracy. To find out whether it costs
less **at the accuracy you need**, give Praxic the observations for both
methods and a quality target. To compare quality **under a spending limit**,
give it a cost budget instead. No experience with the runner is required.

## Try a saved run

The [quadrature example](../examples/quadrature.py) integrates two functions
on the unit interval. The exact answers are known. Each method uses 4, 8, 16
or 32 panels. Cost is the measured number of function evaluations. Quality is
absolute error, where lower is better.

```sh
python examples/quadrature.py --out runs/integrals
praxic review runs/integrals --match case --method method \
  --baseline midpoint --candidate simpson --progress panels \
  --quality absolute_error --better lower --cost evaluations --target 0.001
```

For each integrand, the cheapest qualifying observation used 16 function
evaluations for midpoint and 5 for Simpson. Those counts apply to the
sampled panel counts. The experiment says nothing about untested settings
or elapsed time.

Replace `--target 0.001` with `--budget 17 --json` to see the lowest error
each method achieved using at most 17 evaluations. The JSON includes the
chosen branch indices, panel counts, errors and costs so you can trace the
answer back to the report.

## Try existing data

Save the following as `measurements.csv`. The table can come from any tool.

```csv
dataset,seed,method,round,score,calls
A,01,baseline,1,0.65,8
A,01,baseline,2,0.85,16
A,01,trial,1,0.81,10
A,01,trial,2,0.90,20
```

```sh
praxic review measurements.csv --match dataset seed \
  --baseline baseline --candidate trial --progress round \
  --quality score --better higher --cost calls --target 0.8 --json
```

The trial reached the target in 10 calls. The baseline took 16.
Under a budget of 16 calls the baseline achieved 0.85 and the trial
achieved 0.81. Choosing a different question changes which method wins.

The same function accepts a directory, `report.json`, a CSV path or an
iterable of mappings such as `df.to_dict("records")`.

```python
from praxic import review_methods

result = review_methods(
    "measurements.csv", match=["dataset", "seed"], method="method",
    baseline="baseline", candidate="trial", progress="round",
    quality="score", better="higher", cost="calls", budget=16,
)
for pair in result["pairs"]:
    print(pair["match"], pair["direction"], pair["delta"])
```

## Interpretation

- **Case identity.** Include all conditions that must agree in `match`,
  such as a dataset artifact, the reference version, seed and resource
  allocation. The two requested methods must appear for each observed
  case. Other methods are ignored. Saved artifacts match by content ID.
  Scalar type matters. CSV case fields stay strings, preserving `01`.
- **Observations.** Each case, method and numeric progress value must
  identify exactly one row. Include the replicate ID in `match` for repeated
  observations. Each row should give the total cost to reach that point,
  in the same units across both methods. Numeric fields must be finite.
  Costs must be nonnegative. Use the same quality definition on both sides.
- **Selection.** Bounds are inclusive. At a target, choose the cheapest
  qualifying point, breaking ties by better quality. At a budget, choose
  the best affordable quality, breaking ties by lower cost. A remaining tie
  goes to the smaller progress value. No monotonicity, interpolation or
  extrapolation is assumed.
- **Evidence.** Delta is candidate minus baseline. Lower cost is always
  preferable. Quality uses the declared direction. File input includes a
  SHA-256 digest of the bytes read. Indices refer to saved branches or
  zero-based data records, excluding a CSV header.
- **Limits.** Praxic rejects marked partial runs and failed branches. Plain
  tables have no run metadata. A case missing from both methods, a hidden
  change in units or a cached timing copied into a numeric column cannot be
  detected from the values alone. A [review protocol](review-protocol.md)
  can require specific cases, reference IDs and unit columns.
  Use [verification](verification.md) to
  check fresh stage timings. These comparisons describe observed values
  and do not estimate statistical significance.

| Status | CLI exit | Interpretation |
| --- | --- | --- |
| `comparable` | 0 | Both methods have a qualifying observation for each case. |
| `unmet` | 1 | At least one observed method misses the bound. That case has no delta or direction. |
| `incomplete` | 3 | Invalid or missing observations prevent pairing. No pairs are returned. |

Invalid declarations or unreadable files produce a CLI error with exit 2.
Use [compare](comparison.md) for one-to-one pairing across two saved runs.
