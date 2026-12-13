# Start a research project

Install the full Praxic package. From a parent directory, choose a new path
and run the following commands.

```sh
praxic new decay --preset numerical-simulation
cd decay
praxic workflow run workflow.json --out run
praxic review run --protocol review.json
```

Creation writes local files without running the module. Existing paths,
including empty directories, are refused. Omit `--preset` for `generic`.
The project records the selected preset and the `research` profile in
`praxic.json`. Use `--profile quick` to choose another profile. Creation
ignores machine and environment defaults. Normal configuration precedence
applies when running the workflow.

| Preset | Methods and quality measure | Cost |
| --- | --- | --- |
| generic | Mean and median sensor estimates, scored against calibration | Estimation and scoring seconds |
| numerical-simulation | Euler and midpoint decay solvers, relative endpoint error | Right-hand side calls across refinements |
| optimization | Two gradient descent rates, quadratic objective | Objective calls |
| machine-learning | Two logistic training rates, validation accuracy | Training seconds |
| stochastic-simulation | Plain and control variate estimates of the integral of $x^2$ on $[0,1]$, estimated standard error | Sampling and estimation seconds |
| signal-processing | Box and triangular filters, signal-to-noise ratio in dB | Filtering seconds |
| [time-series](time-series.md) | Trailing and weekday means, rolling-origin mean absolute error | Historical observations summed |

Each project runs four branches, two methods at two checkpoints on a
single shared case. Each checkpoint starts from the original input.
Review compares the best recorded quality for each method within the
declared budget. These small examples illustrate measurement and matching.
Timing varies by machine and load. A single paired seed cannot establish
statistical significance.

Read the generated README for controls and assumptions. Inspect
`experiment/experiment.py` before running it. It uses only Python's standard
library. Change `data.json` to try another input. Keep case identifiers in
`workflow.json` and `review.json` consistent with the new input. The workflow
binds sweeps to typed settings in `experiment/module.json`. Each branch saves
a JSON result and exposes quality and cost in the report.

To check reuse with the default research profile, leave code and inputs
unchanged and run `praxic workflow run . --out warm --require-cached`.
Expect four hits, including the original measurements. For a fresh
measurement use a new cache directory and a new output directory.

## Automation

`praxic new DIR --json` returns the project directory, profile, preset,
relative file names and commands to run from inside the project. Python
callers can obtain the same dictionary directly.

```python
from praxic.starters import create_project

summary = create_project("fit", preset="machine-learning", profile="research")
```
