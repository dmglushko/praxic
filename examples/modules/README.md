# Researcher modules

Two small modules and a pipeline that composes them. See `docs/modules.md`.

- `smooth/` smooths a `t,value` CSV series (moving mean or median).
- `score/` compares a series with a reference and reports `rmse` and `max_error`.
- `pipeline.py` runs both over 6 smoothing choices with `run_experiment`.

```sh
praxic module inspect examples/modules/smooth
praxic module run examples/modules/smooth --input signal=examples/modules/data/signal.csv --set window=9
python examples/modules/pipeline.py
```

Both scripts are ordinary programs with no Praxic imports; run them by hand with the same flags.
