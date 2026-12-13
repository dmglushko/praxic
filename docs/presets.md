# Start a review from a domain preset

A preset describes the columns and units for a comparison. A [review
protocol](review-protocol.md) commits to the two methods, expected cases
and a quality target or cost budget. Choose those for your study before
you examine results.

## Try a synthetic comparison

```sh
praxic preset list
praxic preset show machine-learning --json
praxic preset init machine-learning demo
praxic review demo/observations.csv --protocol demo/review.json --json
```

With standalone Review, use `praxic-review` in place of `praxic` and
`praxic_review.presets` in place of `praxic.presets`. All four preset
commands accept `--json`. List returns the full catalog in JSON mode.
Show prints a copyable JSON definition in either mode.

The destination must be new. It contains an editable `preset.json`, a
snapshot `review.json`, two synthetic rows in `observations.csv` and a
`README.md`. Both methods have identical measurements. The example budget
equals their synthetic cost. These values demonstrate the file format and
carry no scientific recommendation.

| Preset | Match columns | Progress | Quality | Cost |
| --- | --- | --- | --- | --- |
| `numerical-simulation` | problem | refinement | relative_error, lower | evaluations |
| `optimization` | instance, start | iteration | objective, lower | evaluations |
| `machine-learning` | split, seed | epoch | accuracy, higher | training_time |
| `stochastic-simulation` | scenario, seed | draws | standard_error, lower | elapsed |
| `signal-processing` | recording, noise | pass | snr, higher | elapsed |
| [`time-series`](time-series.md) | series, split, horizons | lookback | mae, lower | terms |
| `generic` | case | step | score, higher | elapsed |

Check each definition against your study. For example, a small standard
error alone says nothing about estimator bias. Replace placeholder units
such as `objective units` with the units of your objective.

## Make a local preset

```sh
praxic preset show generic > sorting.json
```

Edit the JSON with a text editor. For a sorting experiment, change
`title` to `Sorting`, set `match` to `{"array": "Input array identifier."}`
and describe the algorithms in `method.description`. For an additional
correctness check, append the following object to `constraints`.

```json
{"name": "correct", "column": "sorted", "op": "==", "value": 1}
```

Add `"synthetic": {"sorted": 1}` at the top level. Supply an actual
correctness indicator in each real observation.

```sh
praxic preset validate sorting.json --json
praxic preset init sorting.json sorting-demo
praxic review sorting-demo/observations.csv --protocol sorting-demo/review.json
```

Any local path works. Use `./generic` to read a file named like a built-in.
Praxic parses JSON without importing or executing the file. Editing a
definition leaves existing protocols untouched.

## Bind your own protocol

```python
from praxic.presets import load_preset, preset_catalog, preset_protocol

templates = preset_catalog()  # fresh dictionaries, keyed by slug
template = load_preset("machine-learning")  # also accepts a path or dictionary

def training_protocol(expected_rows, seconds):
    return preset_protocol(
        template, baseline="current", candidate="proposed",
        cases=expected_rows, budget=seconds,
        units={"progress": "epochs", "quality": "fraction", "cost": "s"},
    )
```

Pass a nonempty list of distinct match dictionaries, one per expected
case, for example `[{"split": "synthetic", "seed": "01"}]`. Use strings
for CSV cases. Pass exactly one finite `target` (quality) or nonnegative
`budget` (cost). The three unit labels must match the template exactly.
Change the template first if your measurements use different units.
The returned dictionary can go directly to `review_protocol` or be saved
with `json.dump`. Review checks `progress_unit`, `quality_unit` and
`cost_unit` on each selected method's rows. No conversion takes place.

## Preset version 1

Use `preset show generic` for a complete example. Unknown fields,
duplicate keys and nonfinite numbers are rejected.

- `format` is `"praxic-preset"`, `version` is integer `1` and `title` is
  a nonempty label.
- `match` maps each case column to its explanation. `method` has a
  `column` and a `description`. All observation columns must be distinct.
- `metrics` contains `progress`, `quality` and `cost`. Each has `column`,
  `description`, `unit`, `direction` and `scale`. Directions are
  `increasing` for progress, `higher` or `lower` for quality and `lower`
  for cost. Scale describes recorded values (`linear` or `logarithmic`).
  Review uses the recorded numbers directly and does not check ordering
  over time.
- `settings` maps at least one setting name to guidance for the researcher.
  Record actual settings separately. Add settings to `match` when they
  distinguish cases.
- Optional `constraints` use the [protocol syntax](review-protocol.md#constraints).
  Built-ins check whole progress counts. Edit or remove this check for
  continuous progress.
- Optional `synthetic` maps numeric observation columns to example values.
  Metrics default to 1. Supply values for any additional numeric constraint
  columns. Validation requires the synthetic pair to pass Review. It does
  not assess the scientific suitability of the comparison.
