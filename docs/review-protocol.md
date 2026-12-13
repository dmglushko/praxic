# Declare a review protocol

[`review_methods`](review.md) compares the cases it finds in the data. It
cannot tell when a case is missing from both methods, when a reference
dataset changed under the same name or when a column switched units. A
review protocol is a JSON file that states in advance what a complete
review contains. Praxic checks the data against it and pairs the methods
only when every check passes.

## Try it with the quadrature example

```sh
python examples/quadrature.py --out runs/integrals
praxic review runs/integrals --protocol examples/quadrature-review.json --json
```

```python
from praxic import review_protocol

result = review_protocol("runs/integrals", "examples/quadrature-review.json")
print(result["status"])                 # comparable
print(result["protocol"]["sha256"])     # SHA-256 of the protocol file
print(result["source_sha256"])          # SHA-256 of report.json
for pair in result["pairs"]:
    print(pair["match"], pair["baseline"]["cost"], pair["candidate"]["cost"])
```

[`quadrature-review.json`](../examples/quadrature-review.json) asks for the
function evaluations each rule needs to reach an absolute error of at most
0.001. It declares both integrands, so a run that skipped `x4` for both
methods would be reported as incomplete instead of silently comparing one
case. Both cases give 16 evaluations for midpoint and 5 for Simpson, the
same pairs `review_methods` returns for that run.

## Format

```json
{
  "format": "praxic-review-protocol",
  "version": 1,
  "name": "solver-comparison",
  "description": "Optional free text.",
  "review": {
    "match": ["dataset", "seed"], "method": "method",
    "baseline": "old", "candidate": "new",
    "progress": "round", "quality": "score", "better": "higher",
    "cost": "calls", "target": 0.8
  },
  "units": {"progress": "rounds", "quality": "accuracy", "cost": "model calls"},
  "unit_columns": {"cost": "cost_unit"},
  "reference_column": "dataset_digest",
  "cases": [
    {"match": {"dataset": "A", "seed": "01"}, "reference": "<64 lowercase hex digits>"},
    {"match": {"dataset": "A", "seed": "02"}}
  ],
  "constraints": [
    {"name": "score_in_range", "column": "score", "op": "<=", "value": 1},
    {"name": "converged", "column": "converged", "op": "==", "value": 1, "on_failure": "exclude"}
  ]
}
```

| Field | Required | Meaning |
| --- | --- | --- |
| `format`, `version` | yes | Must be `"praxic-review-protocol"` and `1`. Other versions are rejected. |
| `name` | yes | Nonempty label, echoed in the result. |
| `description` | no | Free text, ignored by the checks. |
| `review` | yes | The keyword arguments of `review_methods`, with exactly one of `target` or `budget`. The same validation applies. |
| `units` | yes | Unit labels for `quality` and `cost`, and optionally `progress`. |
| `unit_columns` | no | For any role in `units`, a data column that must hold exactly that unit label in every observation. |
| `reference_column` | no | Data column holding a reference digest. Required when any case declares `reference`. |
| `cases` | yes | Every expected case. Each `match` object gives a value for every `review.match` column and nothing else. |
| `cases[].reference` | no | Expected digest for that case, 64 lowercase hex digits. |
| `constraints` | no | Numeric checks on single observations. |

Every object rejects unknown fields, so a misspelled key is an error rather
than an ignored setting. JSON files with duplicate keys or `NaN` and
`Infinity` are rejected.

### Cases and replicates

The declared cases are the complete list. Put replicate identifiers such as
a seed in `review.match` and declare one case per replicate. Values compare
with their JSON type: `"01"`, `1`, `1.0` and `true` are four different
values. CSV fields stay strings, so a protocol for CSV data must declare
case values as strings. A saved artifact is declared as
`{"content_id": "<64 hex digits>"}`, the form the review result uses.

Praxic reports, for the baseline and candidate rows only:

- a declared case with no observations of either method
  (`missing case {...}: no observations of both methods`) or of one method;
- an observation whose case is not declared (`row N has undeclared case {...}`).

Rows for other methods are ignored, as in `review_methods`.

### References and units

When a case declares `reference`, every baseline and candidate observation
of that case must carry the same digest in `reference_column`. The data
value may be the hex string itself or a saved artifact, in which case its
content ID is compared. A missing or different value is an issue. Cases
without `reference` are not checked. The reference column must not also be
a match column.

Units in `units` are always echoed in `result["checks"]["units"]`. Praxic
can only verify units that the data records: a role listed in
`unit_columns` is checked row by row by exact string equality. Without a
unit column the units are a declaration and are not verified. The
quadrature example declares units but has no unit columns.

### Constraints

Each constraint names a column and an operator: `<`, `<=`, `>`, `>=`, `==`,
`!=` with a finite numeric `value`, or `integer` (a whole number) with no
value. CSV text is read as an integer or float first, as for the review
fields. A missing, non-numeric or non-finite value fails every constraint.
Constraints apply to baseline and candidate observations of declared cases.

`on_failure` decides what a failure means:

- `"invalidate"` (default): the observation is treated as bad data. The
  review is `incomplete` and returns no pairs.
- `"exclude"`: the observation is inadmissible. It still counts as present
  for the case check and still takes part in duplicate detection, but it is
  never selected. If no admissible observation of a method meets the bound
  for a case, that case is `unmet`, with the issue
  `no admissible observation of 'name' meets the requested bound for {...}`.

`result["checks"]["constraints"]` lists the failing row indices for every
constraint, and `result["checks"]["excluded_rows"]` lists the excluded rows.

## Result

`review_protocol(source, protocol)` accepts the same sources as
`review_methods`: a run directory, `report.json`, a CSV file or an iterable
of mappings. The protocol is a path to a JSON file or an already decoded
mapping. The result has every field of a `review_methods` result plus:

- `protocol`: `format`, `version`, `name` and `sha256`, the SHA-256 of the
  exact protocol file bytes (`null` for a mapping).
- `checks`: the number of declared cases, observations read, cases with a
  reference, units, unit columns, constraint failures and excluded rows.
  It is `null` when reading or parsing the data failed before the checks ran.

`source_sha256` is the SHA-256 of the exact data file bytes (`null` for
records). The data is parsed once. The checks and the pairing use the same
parsed rows, and an iterator is consumed only once.

Pairs follow the order of `cases`.

| Status | Suggested CLI exit | Meaning |
| --- | --- | --- |
| `comparable` | 0 | All checks passed and both methods meet the bound for every declared case. |
| `unmet` | 1 | All checks passed, but at least one method has no admissible observation within the bound for some case. |
| `incomplete` | 3 | The data could not be read, observations were ambiguous, or a case, reference, unit or invalidating constraint check failed. No pairs are returned. All check issues are listed, not only the first. |

An invalid protocol raises `ValueError` with a message starting with
`protocol:`. An unreadable protocol or data file raises `OSError`. A command
line front end should report both as usage errors (exit 2), matching
`praxic review`.

## Limits

A protocol makes omissions and declared mismatches visible. It cannot check
what the data does not record: units without a unit column, a reference
digest that the producer copied instead of computing, or a cached timing in
a numeric column. Use [verification](verification.md) for fresh stage
timings. Like `review_methods`, the result describes observed values and
does not estimate statistical significance.
