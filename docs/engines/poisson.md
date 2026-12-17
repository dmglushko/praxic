# Original Poisson runner

This adapter puts the original `poisson_runner` behind the same command plan
as the other managers. The common worker still owns scientific results and
reuse. Run Poisson's own experiment separately to measure native cache hits.

## Set up the reference

The field trial already has this environment. To recreate it, use a fresh
directory and a Poisson repository containing the pinned commit. The manager
needs Python and Poisson's built BLAKE3 library. The test environment uses
Python 3.14.4 and BLAKE3 1.8.7. Worker dependencies stay with the worker.

```bash
set -euo pipefail
work="$HOME/.cache/praxic/fieldtrial/poisson"
revision=44ec91d8b4f5e07a42e0ce4fc9477820bd4ba051
mkdir -p "$work/reference"
python3 -m venv --without-pip "$work/venv"
git -C "$HOME/poisson-praxic" archive "$revision" -- \
    python/poisson_runner python/poisson_test_solver | tar -xf - -C "$work/reference"
chmod -R a-w "$work/reference"
```

From the Praxic repository root, run the tests or submit a trusted plan with
an existing, unique, absolute `run_dir`. Each command must use an absolute
executable path. The adapter verifies the Python sources in both packages
before import because the trial checkout has a different runtime under the
same package name. It leaves the worker's `PYTHONPATH` unchanged.

```bash
work="$HOME/.cache/praxic/fieldtrial/poisson"
export PRAXIC_POISSON_PYTHON="$work/reference/python"
export POISSON_BLAKE3_LIB="$HOME/praxic-lab/poisson/build/libpoisson_blake3.so"
export PYTHONPATH="$PWD"
"$work/venv/bin/python" -B -m unittest discover -s tests -p test_engine_poisson.py
"$work/venv/bin/python" -B -m praxic_evidence.engines.poisson /absolute/path/to/plan.json
```

## Execution and records

One `run_experiment(cores=1)` branch calls `run_stage` once per node.
Poisson's local executor launches the exact argv without a shell. Even with
`jobs > 1` this adapter stays serial. Poisson's parallel engine can pin CPUs,
set thread variables and retry preempted stages. The serial path preserves
worker placement and fails on the first error. Native lazy futures, parameter
sweeps, repeated measurements and Slurm pools are outside this comparison.

Poisson needs a file output per stage. It publishes a small JSON manifest
after a successful command. Each child's native inputs are its parents'
manifest artifacts. A manifest records the node ID, SHA-256 of compact JSON
argv and the parent content IDs. It identifies the planned command and edges.
The worker supplies evidence about actual solver inputs, libraries and results.
Poisson hashes the worker executable with shared-library scanning disabled.

Forced `refresh` writes native records into the submission's own directory
without reading earlier results. Poisson can still merge identical requests
within an experiment, so the unique node ID is the stage name in each request
key. The adapter requires a native `MISS` for every node before writing
`engine.json`. This status says the worker ran. The worker may still have
reused scientific results. Request and report files omit raw argv and keep Poisson's
timings, resource measurements, host and selected thread and Slurm metadata.
Failed commands can expose diagnostics on stderr.

- `engine.json` links each node to a request key and manifest content ID.
- `poisson/cache/requests/<key>.json` records native inputs, code hash and execution.
- `poisson/run/` contains the JSON and CSV reports and bundled manifests.
  Read this directory with `poisson_runner.load_run` from the same archive.
