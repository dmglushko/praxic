# Comparing a reproduced run

Use `compare_reproduction` to check whether two saved runs recorded equivalent
branch outputs. Each argument can point to a run directory or its `report.json`.

```sh
praxic compare original replay --all-outputs --atol 1e-9 --rtol 1e-6 --json
```

For a fresh execution, use [isolated replay](replay.md).

```python
from praxic import compare_reproduction

result = compare_reproduction("original", "replay/report.json", atol=1e-9, rtol=1e-6)
if result["status"] == "incomplete":
    print(result["issues"])
elif result["status"] == "different":
    for change in result["changes"]:
        print(change["choices"], change["path"], change["kind"])
```

A `match` says only that the recorded results agree. Comparing a report with
itself can match. The comparison cannot establish that the experiment ran
independently, that the linked files exist or have the reported contents, or
that the results satisfy a review protocol.

## What counts as a match

Branches pair by the complete mapping of choice names to exact string labels.
Different branches can have different sets of choices. A single branch with
no choices is valid. Branch order, indices, timing and cache locations do
not determine equivalence. If both runs recorded a [decision digest](choices.md)
for a selected value, they must agree even if the labels and results match.
A difference is reported as `decision_value` at the named choice. Options
may be reordered between independent runs.

`decisions.checked` counts compared values. `unchecked` counts values without
a digest on one or both sides, including older reports and opaque values.
`lost` counts the subset where only the baseline had a digest. A file-only
comparison can still match with unchecked values. Losing a known digest in
an isolated replay makes that replay incomplete.

The comparison visits every named output. Mapping order does not matter.
Sequences compare in order, and lists and tuples are distinct. Escaped
`$map` keys are literal. Records compare by type name and recursively by
data, without loading classes. Tagged paths compare as literal path strings
and differ from plain strings. Artifacts compare by exact `content_id` and
`size_bytes`, ignoring location. No linked file is opened.

Booleans, strings and null compare strictly. Integers and finite floats
compare numerically. Both tolerances default to zero. A pair $a,b$ agrees if

$$
|a-b| \leq \max(\mathrm{atol}, \mathrm{rtol}\max(|a|,|b|)).
$$

Invalid tolerances raise `ValueError`. Supply finite nonnegative numbers,
excluding booleans.

## Reading the result

The JSON-compatible dictionary contains `status`, `baseline_sha256`,
`reproduced_sha256`, `baseline_branches`, `reproduced_branches`, `atol`,
`rtol`, `decisions`, `changes` and `issues`. Digests cover the exact report bytes and
are null for unreadable files. Counts are null for unvalidated reports.

- `match` has no changes or issues.
- `different` lists changes relative to the baseline. Each has `choices`,
  `kind` and `path`. A `missing_branch` or `extra_branch` has an empty path.
  For `missing`, `extra`, `type` and `value`, the path starts at the output
  name and uses string keys and zero-based integer indices. For example,
  `["samples", 2, "a.b"]` identifies the literal key `a.b` in the third sample.
- `incomplete` gives side-specific issues and suppresses all changes. Use
  complete, successful, non-dry saved runs in the current report format with
  nonempty named outputs. Check for duplicate JSON keys, repeated choice
  mappings, invalid or repeated indices, malformed tags, non-finite numbers
  and unsupported encodings. Keep absolute paths out of choice names, labels
  and output keys because those fields appear in change descriptions.
