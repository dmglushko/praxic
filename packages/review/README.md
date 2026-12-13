# Praxic Review

Compare methods from a CSV file, Python records or a Praxic saved run. No
runner, native build or additional dependency is needed for review,
comparison, inspection or measurement audits. Requires Python 3.11 or newer.

Install from the repository root with `python -m pip install ./packages/review`.
Use `python -m pip install './packages/review[verify]'` for verification of
BLAKE3 evidence as well.

```python
from praxic_review import review_protocol

result = review_protocol("observations.csv", "protocol.json")
print(result["status"], result["issues"])
```

Run `praxic-review --help` to see the CLI. See the [review guide](https://github.com/dmglushko/praxic/blob/main/docs/review.md)
for a worked CSV example.
