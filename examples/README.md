# Praxic examples

Run the examples from the repository root. Only the optional GPU example
needs a third-party array library in addition to Praxic.

```sh
python examples/optimize.py --count
python examples/optimize.py --out runs/tours
python examples/simulate.py --count
python examples/simulate.py --out runs/birthdays
praxic verify runs/birthdays examples/birthday-checks.json
```

Open each run's `report.csv` for the results or `report.json` for the stage
settings and cache keys. Repeat either `--count` command to see how much work
remains. Use a fresh output directory to save another run with the same cache.

## Smoothing study

Run `python examples/smoothing_study.py signal` from the checkout.
The [walkthrough](../docs/study-studio.md) traces a numerical comparison
through method choices, a figure, a selected rerun and a research notebook.

## Island tours

Four tours share one table of fastest travel times between 100 stops.
The experiment reads the table to pick the most central and most remote
starts by total travel time. From each start, it compares a greedy tour
with 2-opt, which reverses stretches of the route to shorten the trip.
With the supplied seed, both 2-opt tours should save over 10% (`savings_pct`)
relative to their greedy tours.

## Shared birthdays

Each of eight seeds generates 5,000 rooms of 23 people with independent,
uniform birthdays over 365 days. The report gives the estimated probability
of a match, the standard error across replications, and the absolute error
against the exact probability (about 0.5073). Check that `absolute_error < 0.01`.

On a cold cache the tour plan is partial because the starting points depend
on the matrix. Use `--count --json` to see which requests the planner can
resolve. After the run, check both starting points with
`praxic verify runs/tours examples/tour-checks.json`.

## Numerical integration

Run `python examples/quadrature.py --out runs/integrals` to compare midpoint
and Simpson integration on two functions with known integrals. Follow the
[review guide](../docs/review.md) to measure cost at a fixed accuracy or
compare errors with a fixed number of function evaluations.

## Paired randomized methods

Use [paired Monte Carlo integration](../docs/replications.md) to compare
two sampling strategies across twelve seeds. Audit a CSV export and
estimate the mean difference with a paired bootstrap interval.

## Modules, memory and scheduling

- [Signal smoothing](modules) connects two research modules with a typed
  workflow. Try the [project handoff](../docs/project-handoff.md) on another machine.
- [Decay](contributions/decay) shows how to contribute an independent solver and preset.
- [Resident signal processing](resident.py) keeps arrays in one process.
  [GPU variance](resident_gpu.py) uses optional CuPy and transfers only a final scalar.
- [A resident signal graph](resident_graph.py) compares planned and observed memory use.
- [Local scheduling](../docs/queue.md) shares resources across scripts and workflows.
  Open [a mixed plan](queue-workflows.json) in [Studio](../docs/queue-studio.md).
  [Slurm rendering](../docs/slurm.md) writes scripts for review.
