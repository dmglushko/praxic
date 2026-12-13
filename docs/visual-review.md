# Inspect a protocol review offline

Use the [quadrature example](../examples/quadrature.py) to see which observations
met a quality target and what they cost.

```sh
python examples/quadrature.py --out runs/integrals
praxic review runs/integrals --protocol examples/quadrature-review.json --html integrals.html
```

Open `integrals.html` directly in a modern browser with JavaScript enabled.
No server, internet connection or plotting package is needed. The file is a
snapshot. To review changed inputs, export to a new filename. The review
uses a dark theme even when your system prefers light mode.

The Python API returns the same dictionary as [`review_protocol`](review-protocol.md).

```python
from praxic.visual_review import write_review_html

result = write_review_html(
    "runs/integrals", "examples/quadrature-review.json", "comparison.html"
)
print(result["status"])
```

Supply a saved run directory, its `report.json` or a CSV path. A protocol can
be a JSON path or a Python mapping. Only a file has a protocol SHA-256.
The destination's parent directory must exist. An existing file or symlink
raises `FileExistsError`. Invalid protocols and unreadable inputs raise errors.

## Read the evidence

1. Choose a case. In the quadrature example both rules reach the target of
   0.001 for `exp`. The selected midpoint observation uses 16 evaluations
   and Simpson uses 5. The candidate minus baseline difference is $5 - 16 = -11$.
2. Follow the circles for the baseline and diamonds for the candidate.
   A dashed line marks the quality target or cost budget. Rings show the
   actual selections. Lines connect admissible observations in progress
   order and do not imply that intermediate values were measured.
   For a budget, the difference compares quality. The protocol determines
   whether higher or lower quality is better.
3. Select a point or its table link with a mouse or keyboard. The detail
   shows the review columns from the saved branch or CSV record. CSV
   indices start at zero after the header and count records, including
   records for other methods. Excluded rows appear in the table with the
   failed constraint names and stay off the chart. On phones, each row
   stacks its values under the method and source link.
   Use Tab to reach a point, then Enter or Space to inspect it. Choose
   **Back to observation** to return focus to the point or table link.
4. Filter cases to **Regressions** or **Unmet bounds**. An unmet bound
   leaves at least one method without a selection and the case without a
   delta. If there are no matches, choose **Show all cases**.
   An **incomplete** review shows diagnostic issues and suppresses
   all comparisons, including any otherwise usable cases.
5. Open **Provenance** for the input hashes and available check results.
   The exporter verifies the source hash before adding the series. If the
   bytes changed between reads, export fails.

The chart uses browser floating-point coordinates and rounded tick labels.
Log quality starts enabled for positive values spanning at least two orders
of magnitude. Use the table to inspect precise values or overlapping points.
Changing the display never changes the review.

The HTML embeds the review result, diagnostics and the two methods' review
fields for every case. Check these for sensitive information before sharing,
including identifiers and any artifact descriptors in match columns.
