# Reproduce an experiment in a clean environment

Use replay to ask two questions separately. Does another execution give
the same answers? Do both executions meet the declared requirements?
For example, two runs could both beat an error threshold while returning
different answers. Conversely, reproducing a wrong answer should still
fail the checks.

## Try it

Run from the repository root with the full package installed. Execution
requires Linux or WSL with Bubblewrap (`bwrap`), user namespaces and the
`--disable-userns` option. On Debian or Ubuntu the system package is called
`bubblewrap`. Only run experiments you trust.

```sh
python examples/optimize.py --out runs/tours
praxic replay pack runs/tours --script examples/optimize.py \
  --protocol examples/tour-checks.json --out runs/package
praxic replay check runs/package
praxic replay run runs/package --out runs/reproduced --timeout 120 --memory-mb 1024
praxic run status runs/reproduced/run --stages --verify
```

The example discovers four tours. The replay starts with an empty cache,
computes a shared travel-time matrix once and reuses it on three branches.
All five stage output files must be present in the new bundle and pass their
BLAKE3 checks. The cost of the new matrix is measured only once.

Each command accepts `--json`. To [compare two existing reports](reproduction.md)
without executing anything, use `praxic compare A B --all-outputs` or the
same command under `praxic-review`.

## Prepare and check the package

`pack` copies the original `report.json` as `baseline.json`, the verification
protocol as `protocol.json` and the declared project files under `files/`.
These are the only inputs to the replay. The project root defaults to the
current directory. Set `--root` to change it. Repeat `--input` for each
additional file the script needs, including local modules, native executables
and data. For example, `--script analysis/main.py --input analysis/model.py
--input data/observations.csv` preserves all three paths relative to the root.
The script runs with that root as the working directory. Use regular files.
The project, run or package root may be a symlink, such as `runs/latest`.
Praxic rejects symlinks below those roots, traversal and directory inputs.

When an experiment returns `run.raw_file(...)`, include that file as an
input. Replay checks its BLAKE3 identity and size against the declared
snapshot. The report preserves the original `/project/...` path from the
isolated process. Keep the package for those inputs. A later `run status`
outside the isolated process can list those external paths as missing.

`manifest.json` records the script, each file's SHA-256, its executable flag,
and the digests of the baseline and protocol. Packing and checking do not
execute the experiment. Inspect the package before sharing it. The baseline
can contain local paths, command arguments, host details and other private
data, and the declared files can include source or research data.

Keep the printed manifest digest with your experiment declaration, separately
from the package. Pass it to both `check` and `run` using
`--expect-sha256 DIGEST`. Otherwise anyone able to replace the entire package
can replace the manifest too. `run` makes a new snapshot, checks the bytes
it copied and only mounts declared project files. Extra files placed in the
package are ignored. `ready` means the package was readable and consistent.
Check `baseline_status` separately.

## What runs

Praxic launches the script with `--out`, `--bundle stages`, `--cores` and
`--json`. Use a script that calls `experiment_main`. The process gets a new
cache, temporary home, network namespace, private process namespace, declared
read-only project files and a disposable output directory. It can read the
system binaries and libraries and uses the caller's base Python, Praxic and
BLAKE3. Other packages from your virtual environment are not installed into
the replay environment. The original report and protocol stay with the
parent process. Do not explicitly include them as experiment inputs.

| Option | Default | Scope |
| --- | --- | --- |
| `--timeout` | 120 seconds | Wall clock for the child process including setup |
| `--memory-mb` | 1024 MiB | Address space per process |
| `--scratch-mb` | 512 MiB | Temporary filesystem including cache, also the individual file limit |
| `--cores` | 1 | CPU affinity and runner budget |

These limits allow repeatable small local runs. They do not impose an
aggregate memory, process count or total host output quota. Replay uses
libraries from the current host and cannot recreate a previous hardware or
software environment exactly. If Bubblewrap is unavailable, Praxic does
not fall back to executing the script directly. Interpreters that depend
on additional library paths or site-specific environment setup may not
start in this environment.

Allow space for thread stacks and library mappings when increasing
`--cores`. A process can run out of address space before it uses that much
physical RAM. Concurrent replays in the same allocation can compete for
the same CPUs, since each selects the first available cores. Use separate
allocations when timing comparisons matter.

## Read the evidence

Open `evidence.json` in the new directory. It contains the manifest digest,
execution details, both verification results, differences by branch and
output, and measurement counts. Logs go to `stdout.log` and `stderr.log`.
A successful execution leaves the new saved run under `run/`. Use a new
destination on each attempt. The execution record includes Python and
BLAKE3 versions, the installed Praxic version when available, and
`praxic_source_sha256` for the exact Praxic source snapshot mounted in the
child. The digest distinguishes local changes even at the same version.

- `pass` (exit 0) requires matching results, passing checks on the baseline
  and replay, and consistent measurements and artifacts.
- `fail` (exit 1) records a changed result or a failed check.
- `incomplete` (exit 3) flags missing evidence, for example a timeout,
  failed process or a cache hit with no fresh producer in this replay.
- Invalid options, package integrity errors and unavailable prerequisites
  return exit 2 before executing the experiment.

`--atol` and `--rtol` default to zero. They apply to numeric output comparisons
only. They cannot relax an independent verification check, change an
artifact's content ID or hide a changed decision value.

The parent compares the default repetition count, warmups and cache
policy recorded in each run. A mismatch or loss of recorded defaults makes
an otherwise successful replay incomplete. The result appears under
`measurements.policy`. Older baselines without configuration give
`unrecorded`. These defaults do not certify every per-stage override.
Include matching portable project settings with `--input praxic.json`
when the baseline used them.

The parent checks the report after execution. It cannot prove the method
is correct, establish the origin of the original report, or prevent a
dishonest script from inventing results. Review the code, keep independent
copies of the checks and manifest digest, and use a separate trusted
verification environment for stronger guarantees.
