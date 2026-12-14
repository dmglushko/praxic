# Praxic

Praxic runs computational experiments in Python. Wrap an executable or a
Python function as a stage, read its result, then decide which experiments
to run next. Save the results so someone else can check a claim or compare
two implementations.

Suppose you rebuild a data generator. Praxic reruns it because the executable
changed. If the generated dataset has the same bytes, an expensive analysis
that reads it can still use its cached result.

Read [the architecture](docs/architecture.md) to follow one experiment and
[the decision log](docs/decisions.md) for trade-offs and open alternatives.

The [platform roadmap](docs/roadmap.md) covers researcher-written modules,
scientific presets, Studio, shared studies, GPU execution, scheduling,
agent tools and executable publications.

## Choose a starting point

- **Already have results?** Install [Praxic Review](packages/review) to
  compare CSV files or inspect saved runs using just the standard library.
- **Want to cache one program?** Install [Praxic Cache](packages/cache).
  Wrap a command with `Cache.run` or try `praxic-cache exec`.
- **Working in RAM or on a GPU?** Install [Praxic Resident](packages/resident).
  Keep intermediate objects in one process. A [resident graph](docs/resident-graph.md)
  plans peak memory and releases intermediates after their last use.
  [Stream inputs](docs/resident-stream.md) larger than device memory in blocks.
- **Building an experiment?** Use the full runner for Python stages,
  [typed modules](docs/modules.md), adaptive branching and parallel work.
  Use [Studio](docs/workflow-studio.md) to edit, run and share a workflow visually.

For [local web Studio](docs/web-studio.md), run `python3 tools/install.py user`
once from a checkout on Linux or WSL. In a trusted project, run `praxic init`
to create its runtime and `praxic studio` to open it. To inspect saved results
with no setup in the project, run `praxic studio DIR` directly.

From a checkout, run `python tools/install.py gui` for the
[setup window](docs/offline-install.md). Choose just the component you
need, add optional tools or prepare an offline kit for a second machine.

The [installation guide](docs/installation.md) has direct GitHub installs
for each package, optional dependencies and a worked example with GNU sort.
The small packages share on-disk caches and reports with the full runner.

## Create a working project

Using Python 3.11 or newer in a Linux or WSL virtual environment, create
a numerical study with two methods and two refinement levels.

```sh
python -m pip install git+https://github.com/dmglushko/praxic.git
praxic new decay --preset numerical-simulation
cd decay
praxic workflow run . --out run
praxic review run --protocol review.json --html review.html
```

Each of the [seven starters](docs/starters.md) includes source code, inputs, a
workflow and comparison rules. The [time series example](docs/time-series.md)
compares forecasts at successive cutoffs. Try changing one method and rerunning
into a new output directory. You can [edit the workflow in Python](docs/authoring.md)
or [schedule it alongside a script](docs/queue.md). To give a colleague
your own starting point, share a [versioned lab starter](docs/starter-library.md).

## Start with a preset

On Linux or WSL, use Python 3.11 or newer in a virtual environment.
This example needs no checkout, compiler or workflow code.

```sh
python -m pip install 'praxic @ git+https://github.com/dmglushko/praxic.git'
praxic configure
```

Select a profile and preset, then choose **New project**. Work in a
[visual editor](docs/workflow-studio.md) with typed connections, parameter
sweeps and a review of the proposed work before it runs. The
[settings window](docs/settings.md) keeps shared defaults in **Project**
and local CPU, GPU and cache limits in **Machine**. Use **Workspace** to
[browse a workspace](docs/workspace.md), open a starter library or
[manage a local queue](docs/queue-studio.md).

Already have a working method? [Import a command or Python function](docs/import-methods.md),
[combine stages](docs/composites.md) and [compare two solvers on the same system](examples/imports/)
without editing manifests.

![Praxic Studio editing a signal-processing workflow](docs/images/workflow.png)

For headless use, run the same operations
from a terminal in a fresh directory.

```sh
praxic doctor
praxic config init --profile research
praxic config set preset optimization
praxic preset init demo
praxic review demo/observations.csv --protocol demo/review.json --html demo/review.html
```

Open the HTML file offline. The synthetic rows demonstrate the format.
Replace them and the protocol before drawing conclusions about a method.

## Run an experiment on Linux or WSL

Use Python 3.11 or newer. The core package needs only `blake3` at runtime.
Install from GitHub to use Praxic in another project.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install git+https://github.com/dmglushko/praxic.git
```

For the examples, clone the repository and install it in an active virtual
environment. Run these commands from a new checkout.

```sh
git clone https://github.com/dmglushko/praxic.git
cd praxic
python -m pip install .
python examples/optimize.py --count --json
python examples/optimize.py --out runs/first --json
python examples/optimize.py --count --json
python examples/optimize.py --out runs/second
praxic inspect runs/first --stage travel_times
praxic explain runs/second --against runs/first
praxic measurements runs/first runs/second
praxic verify runs/first examples/tour-checks.json --json
praxic compare runs/first runs/second --match matrix start method --metric travel_time --better lower
```

The [tour experiment](examples/optimize.py) picks two starting points by
reading a travel-time matrix. On an empty cache the plan stops at that read
and reports `partial: true`. The first execution discovers four combinations
of starting point and method. The next plan can see all four, with no new
stage executions needed.

The checks ask whether 2-opt saves over 10% at **each** start. The comparison
pairs tours by the matrix's content ID, starting point and method. Running
the same code twice should give four unchanged pairs. Try changing the
tour implementation and saving a third run.

The [birthday simulation](examples/simulate.py) uses eight explicit random
seeds. It estimates the probability of a shared birthday and reports the
standard error and the difference from the exact probability.

```sh
python examples/simulate.py --out runs/birthdays
praxic verify runs/birthdays examples/birthday-checks.json
```

## Develop and share a method

Try the [contribution example](examples/contributions/decay) in a checkout.
Open the [module editor](docs/module-studio.md) to change a parameter,
inspect the Python implementation and run a reference suite.

```sh
praxic-studio --module examples/contributions/decay/modules/decay
```

![Praxic Studio inspecting a method and its allowed options](docs/images/module.png)

The [module checks](docs/conformance.md) also work with standalone Cache.
Use a [locked catalog archive](docs/catalog-exchange.md) to send selected
versions to another lab. [Preview portable settings](docs/config-compare.md)
to see how a new machine will apply its limits.

## Collaborate on a workflow

The [smoothing workflow](examples/modules/workflow.json) connects two
modules and compares six combinations of method and window size.

```sh
praxic workflow plan examples/modules
praxic workflow run examples/modules --out runs/smoothing --record-impact
praxic impact check examples/modules runs/smoothing/workflow-snapshot.json
praxic review runs/smoothing --protocol examples/modules/workflow-review.json --html runs/smoothing.html
praxic project pack examples/modules -o smoothing.praxic --protocol examples/modules/workflow-review.json
```

The [handoff](docs/project-handoff.md) includes module code and hashes of
the required inputs. Raw input bytes stay local by default. Share versions
through a [module catalog](docs/catalog.md), send [selected cache results](docs/cache-exchange.md)
package [selected study evidence](docs/study-exchange.md) or prepare an
[offline installation](docs/offline-install.md).
The [contribution guide](CONTRIBUTING.md) walks through an independent
numerical method and its tests.

## Compare methods at the same accuracy

The [integration example](examples/quadrature.py) compares midpoint and
Simpson quadrature. For each function, find the least expensive observed
setting that met the error target.

```sh
python examples/quadrature.py --out runs/integrals
praxic review runs/integrals --match case --baseline midpoint --candidate simpson \
  --progress panels --quality absolute_error --better lower --cost evaluations --target 0.001
```

Use `--budget 17` in place of `--target 0.001` to ask which method reached
the lowest error with at most 17 function evaluations.
Export the same study as an [interactive page](docs/visual-review.md).

```sh
praxic review runs/integrals --protocol examples/quadrature-review.json --html runs/integrals.html
```

![Interactive Review comparing integration methods](docs/images/review.png)

[Review](docs/review.md) also works with ordinary CSV files or Python
records, so you can use it with data from other tools.

For a repeatable comparison, [declare the expected cases, units and
constraints](docs/review-protocol.md) in advance. This also catches a case
that both methods skipped.

```sh
praxic review runs/integrals --protocol examples/quadrature-review.json --json
```

## Compare randomized methods

[Paired Monte Carlo](docs/replications.md) compares two sampling strategies
with the same eight evaluations on each of twelve seeds. The uncertainty
command resamples pairs, keeping the two estimates for each seed together.

```sh
python examples/replications.py --out runs/paired
praxic uncertainty runs/paired --protocol examples/replications-review.json --replicate seed
praxic table export runs/paired runs/table --columns examples/replications-columns.json
praxic table check runs/paired runs/table --columns examples/replications-columns.json
```

[Exported tables](docs/tables.md) keep a record of the source report,
branch and transformation for each cell. The checker rebuilds the table
from the report and checks both files. Ordinary CSV reviews still work.

## Trace a result to a study

From the checkout, run a small [smoothing study](docs/study-studio.md).
Open the notebook, follow an observation back to its hypothesis and
check the evidence. The figure, table and citation can be checked with
the standalone Review package.

```sh
python examples/smoothing_study.py signal
praxic cite check signal/runs/first signal/median-5.json
praxic figure check signal/runs/first signal/table signal/figure
praxic-studio --study signal/study.json
```

In [Studio](docs/workflow-studio.md), select a [figure marker](docs/figures.md)
to find its original branch. Rerun just that point, or record the
observation in a [shared notebook](docs/study-sharing-studio.md).

After a reference dataset changes, [check which results need review](docs/impact.md#find-the-results-and-claims-to-review).
The workspace follows a run to its exported table, figure, observations
and dependent claim. Select the claim to open that note in Studio.

```sh
praxic impact check signal signal/runs/first/workflow-snapshot.json --workspace signal
praxic-studio --workspace signal
```

## Write an experiment

Save this as `squares.py` and run `python squares.py --out runs/squares`.
Python stages execute in a child interpreter, so put their definitions in
an importable file and guard the entry point.

```python
from praxic import compare, experiment_main, load_value, python_stage

@python_stage
def square(inputs, *, n):
    return n * n

def experiment(run):
    n = compare("number", [2, 3, 5])
    result = square(run, n=n)
    if not run.dry_run:
        return {"n": n, "square": load_value(result)}

if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
```

Praxic replays the experiment function to explore choices. Keep side effects
inside stages. Pass files as inputs and random seeds as settings. For native
programs, map arguments to flags with `Stage.from_cli`. This example wraps
GNU sort and returns a file artifact.

```python
from praxic import Stage, run_experiment

sort = Stage.from_cli(
    "sort", binary="sort", input_flags={"source": ""},
    output_flags={"out": "--output"}, output_specs={"out": ".txt"},
)

def experiment(run):
    return {"sorted": run.run_stage(sort, inputs={"source": "data.txt"}, env={"LC_ALL": "C"})}

run_experiment(experiment).save("runs/sorted")
```

## When can a result be reused?

- A **request key** covers the stage name, code fingerprint, inputs, settings,
  output formats and explicit environment. Native stages track the executable
  and applicable direct shared libraries on Linux. Use `code_files` or
  `version` for dependencies Praxic cannot see, such as a dynamically loaded
  plugin. Inherited environment, hardware and external services can affect
  results. Declare dependencies that matter.
- An **artifact ID** is a BLAKE3 digest of the bytes produced. Later stages
  consume that identity. `praxic explain RUN --against EARLIER --json` shows
  what changed, even after cache eviction.
- A **timing** belongs to the execution that measured it. Use
  `cache="refresh"` to measure again. A cached or shared result cannot
  satisfy a fresh timing check. For independent replications, make each
  seed part of its request.

The default cache is `.praxic_cache`. Set `PRAXIC_CACHE_DIR` to a dedicated
directory to share work across checkouts. Use `praxic cache status`,
`praxic cache inspect` and `praxic cache clean --max-gb 10` to inspect or
limit it. Cleanup can evict results needed by unbundled runs.

## Save and check evidence

A saved run contains `report.json`, two CSV tables and any bundled artifacts.
By default Praxic tries to hard-link returned artifacts on the same filesystem.
Bundle intermediate files too before moving the run or retiring the cache.

```sh
praxic run bundle runs/first --stages
praxic run status runs/first --stages --verify
```

- [Verification](docs/verification.md) checks recorded numbers against a
  versioned JSON protocol. Exit codes are 0 for pass, 1 for fail, 2 for
  invalid input and 3 for incomplete evidence.
- [Comparison](docs/comparison.md) requires unique matching pairs. Declare
  which outputs identify equivalent cases and which direction is better.
- [Inspection](docs/inspection.md) traces possible downstream file dependencies.
- [Measurement audits](docs/measurements.md) separate fresh measurements
  from reused results and flag inconsistent outputs.
- The [optional MCP server](docs/agents.md) gives agents read-only access to
  evidence under a directory you choose.
- [Isolated replay](docs/replay.md) runs declared files with a new cache
  under Bubblewrap, then compares results and verifies both reports.
  [Output comparison](docs/reproduction.md) also works on existing reports.
- [Choice records](docs/choices.md) detect changes behind a branch label.
- [Execution](docs/execution.md) covers cache behavior, workers and planning.
- [Command guide](docs/commands.md) covers planning, launching, and checking runs.
- [Local queues](docs/queue.md) reserve resources across experiments.
  [Pause, resume and inspect them in Studio](docs/queue-studio.md).
  Multiple queues can [share a local resource pool](docs/queue-resources.md).
  Prepare [Slurm scripts](docs/slurm.md) or a [workflow array](docs/slurm-workflow.md)
  for review before submission.
- [Study notebooks](docs/studies.md) show which claims depend on changed evidence.
- [Approved jobs over MCP](docs/agent-jobs.md) give an agent a separate,
  bounded interface to trusted experiments. [Prepare a job](docs/approvals.md)
  with exact file pins and plan-only access by default.
- [Roadmap](docs/roadmap.md) describes the next experiments and open questions.

Use trusted scripts, binaries, caches and saved runs. Praxic runs code with
your permissions. Reports can include paths, hostnames, arguments, settings
and environment details. Review them before sharing. Verification checks the
report you supply and cannot independently establish how it was produced.

## Development

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

The native tests use a C compiler, `ldd` and `readelf`. Install the optional
`dataframe` extra for pandas exports. Praxic is in alpha and is distributed
under the [Apache License 2.0](LICENSE).
