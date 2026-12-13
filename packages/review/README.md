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

Try the interactive report with a synthetic dataset. It uses a dark
theme and runs offline in a browser.

```sh
praxic-review preset init numerical-simulation demo
praxic-review review demo/observations.csv --protocol demo/review.json --html demo/review.html
```

Study notebooks currently require POSIX. Run `praxic-review --help` to see the CLI. See the [review guide](https://github.com/dmglushko/praxic/blob/main/docs/review.md)
for a worked CSV example.

On POSIX systems, use `praxic-review study pack` to share
[selected notes and evidence](../../docs/study-exchange.md) with a collaborator.
The recipient can inspect and restore them with this distribution alone.

Use `praxic-review cite check RUN CITATION` to verify one saved observation.
Use `praxic-review figure check RUN PLOT` to rederive a combined table and
figure, or pass separate table and figure directories after the run. Both
checks work without running the experiment.
