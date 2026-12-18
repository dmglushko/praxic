# Reproduce the Poisson experiments

[Results and recommendations](../../docs/evaluation.md) · [Local execution](../../docs/engines.md) · [Science API](../../docs/science.md)

The shortest path is to inspect the saved handoff. A fresh five-mesh study
runs with [Snakemake](../../docs/engines/snakemake.md) and needs the Poisson programs, three
instruments and Lean. The [comparison guide](../../docs/evaluation.md#reopen-a-comparison-implementation) identifies
the revision containing the six managers’ launchers and Slurm fixture.
You can audit the saved comparison without running a solver or a manager.
For fresh runs, [configure the manager interpreter](../../docs/engines.md) first.
Run these commands in Bash from a trusted Praxic checkout on Linux. Use a new
directory for each study.

## Inspect the saved result

On the machine used for the trial the revised study is under
`$HOME/praxic-lab/verified/revised`. Use the independent inventory digest
in the [evaluation](../../docs/evaluation.md), or one obtained separately
from your research partner. For a different run, substitute its digest.
Read-only review needs no Poisson checkout, manager, active job or network.

```bash
study="$HOME/praxic-lab/verified/revised"
lean="$HOME/.cache/praxic/fieldtrial/lean/lean-4.37.0-linux"
pin=9ee8aab873febb2d74110ad578cdd3665a691d867caf8a88dc4dba4fabc6ce95
key=$(cat "$study/handoff/conclusion.id")
cli=(python3 -B -m praxic_evidence --root "$study/handoff" --json science)
"${cli[@]}" trace "$key" --files --snapshot "$pin" > /tmp/praxic-trace.json
"${cli[@]}" replay "$key" --toolchain "$lean" --snapshot "$pin" --require-supported
```

For the full check, use a Python with NumPy and h5py. It reads the stored
mesh, assembles the systems again, checks quadrature contributions, bounds
the integrated errors at two polynomial orders, checks every row against
its source and replays all seven proof attempts. Keep `report.json` next to
the exported `handoff` directory. The inventory commits to the record set.
It provides integrity relative to that pin. It cannot authenticate the
origin of the pin.

```bash
py="$HOME/.venvs/poisson-praxic/bin/python"
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 "$py" -B examples/science/correct_slab.py \
  "$study" --verify "$pin" --toolchain "$lean"
```

## Run the five meshes again

[study.sh](study.sh) solves each mesh as a Snakemake graph in the
shared Poisson checkout and makes a portable copy of the initial history.
Five further local jobs then consume the stored meshes and solutions. They
correct an unsupported assumption about quadrature without repeating any
solver. Finally, [a new field analysis](../../docs/extend.md) combines
fresh observations and the earlier conclusion in a new Lean proof. The
output includes each history, its inventory digest and a fresh proof replay.
The saved trial ran the five meshes through Parsl. This script uses Snakemake.

```bash
base=$(mktemp -d)
bash examples/engines/study.sh "$base/study"
cat "$base/study/revised/report.json"
cat "$base/study/extended/report.json"
```

`evidence`, `revised/project` and `extended/project` are working projects.
Each separate `handoff` directory holds a portable snapshot. Keep the
inventory digests separately. Set `PRAXIC_CPU` to choose the CPU for every
step (default: the lowest allowed CPU). Set `PRAXIC_WITNESS=1` to include
the [independent intervals](../../docs/independent-integrals.md) and both
withdrawal orders. This requires the exact original mesh and field hashes.
The unchecked model correspondence and the exact rounding calculation are
described in [the derivation](../../docs/slab-integral.md). Use
[the midpoint example](../../docs/science.md#start-with-a-computed-result)
for a three-step, single-host trial without Poisson.

## Check local parallel execution

The four smaller meshes from the five-mesh study can run as independent
branches in a single graph. Use four allowed logical CPUs on distinct
physical cores. Their order assigns a core to each mesh. The commands use
the Poisson checkout and installation
paths described below. Run them from the Praxic checkout, with `base` from
the preceding example.

```bash
project="$HOME/praxic-lab/poisson"
py="$HOME/.venvs/poisson-praxic/bin/python"
trial="$project/scripts/praxic_trial"
cpus=(2 4 6 8)
mask=$(IFS=,; echo "${cpus[*]}")
for jobs in 1 4; do
  run="$base/four-mesh-$jobs"
  OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    PYTHONPATH="$PWD:$project/python:$trial" taskset -c "$mask" "$py" -B \
    "$trial/parallel.py" --engine snakemake --output "$run" --cpus "${cpus[@]}" --jobs "$jobs"
  python3 -B -m examples.engines.parallel "$run" --verify "$base/study/handoff"
done
```

The [check](parallel.py) reopens all 34 stages and 60 edges, checks CPU
placement and compares six output hashes per mesh with the independent
handoff. In archived local version 2 reports, `peak_jobs` counts overlapping stage commands,
`command_peak` counts the programs they started and `solver_peak` counts
only the inner solves. A four-slot request permits a peak of four.
Workload timing determines the actual overlap. Keep the trial directory
intact to recheck the original receipts. To run the optional regression
test, set `PRAXIC_PARALLEL` to the trial directory and
`PRAXIC_POISSON_HANDOFF` to the five-mesh handoff.

## Audit the saved comparison

The trial machine keeps the full comparison under
`$HOME/praxic-lab/verified`. [The audit](audit.py) reopens every store and
native receipt there and checks recorded file identities, measurements,
recovery and the original conditional proof. It needs the private attempt
directories and the native reference named in `matrix/campaign.json`. Use
`--parallel four-mesh` for the final paired experiment. An earlier pilot is
in `parallel`. [publish.py](publish.py) then builds the path-free comparison
data from the saved `results.json`.

```bash
saved="$HOME/praxic-lab/verified"
py="$HOME/.venvs/poisson-praxic/bin/python"
out=$(mktemp -d)
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 "$py" -B -m examples.engines.audit "$saved" \
  --extra --parallel four-mesh --grouped --cost --hdf5 --toolchain "$lean" \
  --output "$out/recheck.json"
"$py" -B -m examples.engines.publish "$saved" "$out/comparison.json"
```

| Directory | What the audit checks |
| --- | --- |
| `switch` | Managers switched within one study. Every reused step points to the first successful execution. |
| `matrix` | Six adapters times all 16 subsets of four instruments. Each pair includes a cold graph, a new warm graph and five deliberately crossed sets of inputs. |
| `acceptance` | Threshold, executable, library and CPU changes, three fresh repetitions, adaptive mesh selection and recovery after killing a node coordinator. |
| `batch` | One P2 graph per adapter under a private one-node Slurm controller, including a killed and reconnected client. |
| `overlap` | Three independent two-degree graphs per adapter. Actual solver intervals on separate CPU masks. |
| `timing` | Eight order rotations on one CPU, one manager at a time. Local Praxic and the original runner are controls. |
| `four-mesh` | Eight order-balanced pairs at one and four requested slots per engine, four independent P2 meshes and an integer reduction. |
| `grouped` | The same four meshes and native analysis inside a single fresh Praxic stage. |
| `cost` | Twelve pairs of fresh P2 solves with and without the Adiak exit probe, plus timers for hwloc, Spack and ReFrame. |

[slurm/tasks.py](slurm/tasks.py) rechecks one saved task-level Slurm trial:
controller and worker logs, scheduler receipts, ReFrame decisions and the
Lean conclusion. Pass the Poisson worktree recorded in its `launch.json`.

```bash
native=$("$py" -c 'import json, sys; print(json.load(open(sys.argv[1]))["settings"]["native"])' \
  "$saved/matrix/campaign.json")
"$py" -B examples/engines/slurm/tasks.py "$saved/task-slurm/local" \
  --project "$HOME/praxic-lab/poisson" --native "$native"
```

For the combined campaign, use the [comparison revision](../../docs/evaluation.md#reopen-a-comparison-implementation)
with its Poisson worktrees and follow its copy of this guide.

## Keep Poisson in charge of the sweep

The [one-stage integration](grouped.py) stages the archived runner, seven
Poisson executables, Gmsh, BLAKE3 and the sweep source. Its [worker](native_sweep.py)
publishes a result table, both native bundles in one uncompressed archive,
and individual mesh and solution artifacts for follow-up analyses. To run
one such study and then check all 24 HDF5 objects against the five-mesh
study, use the same four allowed CPU IDs for the allocation.

```bash
taskset -c 2,4,6,8 "$py" -B -m examples.engines.grouped "$base/group" --cores 4
"$py" -B -m examples.engines.grouped "$base/group" --verify "$base/study/handoff"
```

Snakemake launches the sweep as one fresh step. Praxic sees the
allocation at the wrapper and one execution. Poisson owns the inner graph
and its one- or four-core budget, and keeps the per-stage provenance inside
its reports. Praxic cannot recover or reuse a single inner stage via its own
policy. The integer maximum is a **quadrature reading** for the four smaller
meshes. Use the independent integral analysis for claims about the field.

## Installation layout

- `PRAXIC_LAB` defaults to `$HOME/praxic-lab`. Its `poisson` checkout is
  the Poisson comparison branch descended from `dm/praxic-trial` at
  `2b02538c`. Configure the build before compiling. From that checkout run
  `cmake --preset local -DPython3_EXECUTABLE="${POISSON_PYTHON:-$HOME/.venvs/poisson-praxic/bin/python}"`,
  `cmake --build --preset local --parallel 3`, then test the build.
- `POISSON_PYTHON` defaults to `$HOME/.venvs/poisson-praxic/bin/python`.
  Use the Poisson `requirements-runner.txt` pin for that project. The trial
  used Python 3.14.4, NumPy 2.4.6, SciPy 1.17.1 and h5py 3.16.0.
  Praxic imports its own `praxic_evidence` package separately.
- The trial used Gmsh at `/usr/bin/gmsh`, Debian-style x86-64 BLAS and
  LAPACK paths, PETSc with Open MPI, HDF5 and `taskset`.
- `PRAXIC_FIELDTRIAL` defaults to `$HOME/.cache/praxic/fieldtrial`. Set up
  [Adiak](../../docs/instruments/adiak.md) at `adiak/lib/libpraxic_adiak.so`,
  [hwloc](../../docs/instruments/hwloc.md) on the host, a
  [Spack](../../docs/instruments/spack.md) manifest at `spack/manifest.json`
  bound to the exact solver and [ReFrame](../../docs/instruments/reframe.md)
  in `reframe/venv`. [Lean 4.37.0](../../docs/formal.md#verify-the-proof)
  is in `lean/lean-4.37.0-linux`. `PRAXIC_LEAN_TOOLCHAIN` overrides this
  location for `study.sh`.
- The grouped sweep checks the pinned runner sources in
  `poisson/reference/python`. Extract them once from a Poisson repository
  that contains the pinned commit:

  ```bash
  work="$HOME/.cache/praxic/fieldtrial/poisson/reference"
  mkdir -p "$work"
  git -C "$HOME/praxic-lab/poisson" archive 44ec91d8b4f5e07a42e0ce4fc9477820bd4ba051 -- \
    python/poisson_runner python/poisson_test_solver | tar -xf - -C "$work"
  chmod -R a-w "$work"
  ```

## Run the instrument and saved-data tests

Use a P1 assembled problem from the native reference. The Adiak tests run
a solver on it. Setting `PRAXIC_TRIAL_DATA` also enables read-only tests
against saved scientific data. Some of them run in the Poisson interpreter.

```bash
problem="$(dirname "$native")/cold/run/objects/c3a460b51d50e91a4fd85b41a29108afcee4142a29c9ebdb29ebb96f06e8675d.h5"
PRAXIC_TRIAL_DATA="$saved" bash examples/engines/check.sh "$problem"
```

The filename is the BLAKE3 content ID from the trial host. In another
build, use the `assemble_native` output for degree 1 from
`native/cold/run/report.json`. Keep local workspaces private. Native
provenance can include full paths and arguments.
