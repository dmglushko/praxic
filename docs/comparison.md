# Compare two saved runs

Use `compare_runs` when you can state which branch outputs must agree for a
comparison to make sense. Save both runs with `ExperimentReport.save`. Each
argument accepts a directory or its `report.json` file.

For example, suppose each branch returns a dataset artifact, seed, tolerance
and numeric loss. To check whether loss decreased under the same conditions:

```python
from praxic.comparison import compare_runs

result = compare_runs(
    "baseline",
    "candidate/report.json",
    metric="loss",
    match=["dataset", "seed", "tolerance"],
    better="lower",
)
if result["status"] == "comparable":
    for pair in result["pairs"]:
        print(pair["match"]["seed"], pair["delta"], pair["direction"])
else:
    print(*result["issues"], sep="\n")
```

With seed 7 and loss changing from 0.75 to 0.5, this prints
`7 -0.25 improved`.

## Contract

- `metric` names a finite integer or float branch output. Booleans, numeric
  strings, nested fields and stage timings are excluded. Use `better="lower"`
  or `better="higher"`.
- `match` is a nonempty list of distinct output names excluding the metric.
  Values must be strings, booleans, integers, finite floats or artifacts.
  Scalar type and value must agree exactly. For example, `True`, `1` and
  `1.0` are distinct. Artifacts match by recorded content ID alone. Choice
  labels, branch order and file paths play no role in pairing.
- Invalid declarations raise `ValueError`. The JSON-compatible result echoes
  `metric`, `match` and `better`. It includes `baseline_sha256` and
  `candidate_sha256`, the SHA-256 digests of the report files as read, or
  `None` if unreadable.
- `comparable` requires exactly one branch per matching tuple on each side.
  Each entry in `pairs` gives `baseline_index`, `candidate_index`, the
  `match` values (artifacts appear as `{"content_id": "..."}`), `baseline`
  and `candidate` metric values, `delta` (candidate minus baseline), and
  `direction` (`improved`, `regressed` or `unchanged`). Pairs follow baseline
  report order. There is no aggregate winner.
- `incomplete` returns an empty `pairs` list and explanations in `issues`.
  This includes unreadable or unsupported reports, empty or inconsistent
  branch lists, selected or explicitly limited runs, dry runs, failed
  branches, invalid required fields, ambiguous or unmatched branches and
  unrepresentable deltas.

## What the result establishes

You choose the conditions and metric. Check that they cover the relevant
inputs, units and experimental controls. The comparison checks the saved
fields it uses. It cannot detect omitted conditions or truncation that left
no marker in the report. In particular, older reports can omit a branch
limit. It neither reads nor verifies artifact bytes.

A direction describes an observed numeric change. Cached or reused timings
can describe earlier work. There is no guarantee of fresh measurements,
execution isolation, statistical significance or scientific adequacy.
