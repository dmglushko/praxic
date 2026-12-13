# Planning, execution and reuse

## Plan from a script

An experiment passes a Python function to `experiment_main`. Run the script
with `--help` to list its options. `--count --json` executes the Python
control flow and probes the cache without running stages. Plan only trusted
scripts. Even discovery can run arbitrary top-level Python.

- `requests` counts calls and `distinct` counts unique request keys.
  `shared` is the difference. Of the distinct keys, `cached` are already
  available and `new` would have to run.
- A cold plan that needs to read a missing value stops at that read.
  Check `partial`, `warnings` and `resources.provisional` before using the
  counts for scheduling. A placeholder can lead to different downstream
  keys once the bytes are available.
- Set `PRAXIC_PLAN_JSON` to a dedicated output file to collect the same
  data alongside human-readable `--count` output. This file is replaced on
  each request. Planning may initialize an empty cache directory.

Use `--cores 4` to explore branches concurrently, with `--lazy` to overlap
independent stage calls. Use `--select method=greedy` for a subset. Choices
discovered during execution can be renumbered when other paths are skipped.
The [decision record](choices.md) keeps the selected label and a typed digest
of supported values. Ambiguous duplicate labels are refused. Compare runs by
explicit case outputs. `--collect --out DIR` replays the
whole experiment and refuses to compute missing results by default.

## Local CPU limits

With an explicit `machine.max_cores`, local experiments and workflows check
each stage against the effective run budget, even for one core and before
cache reuse. A stage asking for more CPUs or threads fails. For example,
with `execution.cores` set to 8 and `machine.max_cores` set to 1, a call
with `threads=4` fails. A plan still shows the requested resources so you
can see what needs changing.

A call's `resources.cpus` overrides the per-stage and script defaults.
Module resources count as call resources. Praxic sets missing
`OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS` and `MKL_NUM_THREADS` to the
stage allocation in the child. On systems with CPU affinity, the local
launcher restricts the child to that many CPUs within its inherited mask.
The driver keeps its own affinity. Without a machine ceiling, sequential
runs retain their existing thread and affinity defaults.

These controls apply to tracked stage launches. They provide no OS sandbox.
Trusted scripts can start other processes or change their own affinity.
Use OS or cluster controls when you need enforced isolation.

## Limit a local run and read its summary

```sh
python examples/optimize.py --count --max-branches 2 --json
python examples/optimize.py --max-branches 2 --out runs/trial --json
```

A positive branch limit applies to a local plan or execution. It does not
limit stage cost, runtime or resource access. Selected or capped runs are
marked partial even if every requested branch succeeds. The cap is recorded
in the saved report. Use a full run for verification and method comparison.

For a Python experiment, parallel discovery stops after finding enough
branches to fill the cap. A selection can require more dry runs to find
matching branches, preserve their original indices and validate every
requested label. Discovery still checks all options at each choice it
visits. Choices behind a stage output read can appear during execution.

`--json` on a local run prints one summary with branch and stage counts,
failed branch indices, elapsed time, warnings, the report path and bundle
counts. Diagnostic prints from the experiment go to standard error. Check
`status` for `complete`, `partial` or `failed`. A command that stops before
it can produce a summary reports an error and exits nonzero. A successful
partial run exits zero. Pool commands and collection retain their own output.

## Make the cache policy explicit

| Stage policy | Read persistent results | Publish new results |
| --- | --- | --- |
| `use` (default) | yes | yes |
| `read_only` | yes | no |
| `refresh` | no | yes |
| `off` | no | no |

After checking the persistent cache when allowed, all four policies can share
a fresh execution in the same experiment. A call that needs to publish can
only share an execution that publishes. The rules are the same at any core
count.

- A cold `off` or `read_only` followed by `use` or `refresh` runs twice.
  The second call publishes. Each execution counts against the launch limit.
- A cold `use` followed by `refresh` shares the fresh result. If `use` was
  a cache hit, `refresh` runs and replaces the entry. A later `use` reads
  the new entry.
- Concurrent callers can share a publishing execution already in progress.
  Use `run.wait()` on the first output to enforce order in a lazy scope.

A read-only miss can still execute. Use `run_experiment(..., require_cached=True)`
to prohibit that. Use `repeats` and `warmup` on a fresh execution to measure a
stage multiple times. Praxic checks the resulting files for differing bytes
and records discrepancies in the execution metadata. Include `threads` if
thread count affects a result.

Register a command with `Stage.from_cli`. Its default output is `--out PATH`
with extension `.bin`. An empty input or output flag passes a positional
path. Set `info_flag` only for programs that write a JSON metrics file.
Use a JSON object with unique keys and finite numbers. The [measurement
audit](measurements.md) flags fields that vary across measured repeats.
Keep scientific results in declared outputs or metrics. Local stages spool
stdout and stderr to temporary files and retain up to 64 KiB from the end of
each stream for diagnostics. Allow space for the full logs while the process
runs. Direct calls to `LocalExecutor.run` capture the full text unless the
request sets `log_tail_bytes`.

Native library tracking uses `ldd` and `readelf`. It excludes base system
libraries and normally follows direct dependencies only. With no
`readelf`, the fallback may include transitive dependencies.

## What makes a cache hit valid

Pass a path to use its current contents. A `cache.raw_file(path)` or
`run.raw_file(path)` handle records the content ID at creation. Reusing the
handle after an edit raises an error, even on a warm cache. Pass the path
again or create a fresh handle to use the edited file. Keep inputs stable
throughout a run. Praxic checks file signatures for changes during hashing,
before launch and after execution. It does not snapshot external files.

Command settings distinguish `1` from `1.0` and `0.0` from `-0.0`. For a
command that should receive integers in all these cases, use
`Stage.from_cli(..., normalize_settings=True)`. This converts integral
floats to integers recursively for both execution and reuse. Module settings
still use their declared types.

On upgrade, requests containing integers, integral floats or containers
get new keys. String and float subclasses, including string-backed enums,
also get distinct keys. Earlier cache entries could represent a different argument
spelling, including inside a list or dictionary. Other requests keep their
keys. The on-disk record format stays at version 2. A record with a wrong
version or mismatched request key counts as a miss, even if its output
hashes are valid. Start a fresh pool with the same version on every worker.
For local `Stage.from_cli` entries Praxic also compares the setting flags
with the recorded command. This detects a 0.8 string-backed enum or float
subclass stored under its plain value. A cache exchange omits commands, and
Praxic cannot reconstruct flags for a custom command builder. Refresh
affected stages before exporting or use a fresh cache if such a mix-up
is possible. The same applies to stale external handles used by older runs.

## Which Python helpers affect reuse?

For a local `@python_stage`, Praxic hashes the defining module or script and
the Python sources in its top-level package. It also reads ordinary `import`
and `from` statements and follows them through local `.py` files, including
package initializers. For example, if `stages_mod.py` imports `scale` with
`from helper import scale`, editing the neighboring `helper.py` changes the
request. A wildcard import from a local package tracks its Python sources
because the package can export submodules through `__all__`. The stage
child's normal Python source loader bypasses cached
bytecode for tracked files, even when size and timestamp still match.
Python stage requests from before this change need to be computed once
with the new cache keys.

Discovery searches under the directory the child puts first on its import
path. That is the script or module directory, or the parent of the top-level
package. The driver parses sources without importing the helpers. It checks
imports inside functions and conditional branches, so even unused imports
can affect reuse. Normal top-level code still runs when the experiment
itself loads, using the driver's own import and bytecode rules. Keep the
source tree stable during an experiment.

Declare dynamic imports, files on other search paths and other code the
scan cannot see with `code_files`. For example, use
`@python_stage(code_files=[Path(__file__).with_name("plugins")])` to track
the Python files in a plugin directory. Use `packages` for installed
distribution versions and pass data files as inputs. Discovery does not
emulate custom import hooks, changes to `sys.path` or the full search
order across namespace packages. Installed stages need explicit helper
dependencies too.

Automatic import discovery rejects symlinks on the local paths it checks.
Use real source paths, or set `hash_package=False` and list **all** helper
sources in `code_files`. This disables both import discovery and the
whole-package hash. Directory declarations skip dot directories,
`__pycache__` and nested directory symlinks. List external targets explicitly.

## Cache size limit

`cache_max_gb`, `PRAXIC_CACHE_MAX_GB` or `Cache(max_bytes=...)` sets a
quota for objects the cache alone holds. Objects hard-linked into saved runs
take no extra space and are neither counted nor evicted. A store that pushes
the total over the quota evicts the least recently used objects that no
live run has leased.

A store does not list every object to check the quota. Processes sharing a
cache keep a byte estimate in `stats/quota.json`, updated under the cache
lock. A store scans and evicts as before when the estimate is missing or
damaged, when `objects/` changed without an update to it, when the estimate
is within 1/16 of the quota or when the estimate expires. Live worker pools
defer eviction. A scan still trims to the quota itself. Stores also rescan 60 seconds after the last scan
and after a number of stores equal to a quarter of the objects, at least 32.

The estimate includes hard-linked objects in case a saved run deletes its
copy. Only the exact scan decides what to evict. A concurrent writer outside
the lock can go undetected when directory timestamps are coarse or the
filesystem caches directory attributes. The cache can then exceed its
quota until the next periodic scan. Run `praxic cache clean --max-gb` for an
immediate trim. A cache kept full scans on every store, as before.

## Worker pools (experimental)

Pool workers share a cache and a filesystem supporting atomic hard links.
Use a fresh run ID. Plan once, start one process per worker with the same
script and environment, then collect. For a small local trial on Linux,
run from the repository root with the virtual environment active.

```sh
export PRAXIC_CACHE_DIR="$PWD/.praxic_cache"
python examples/simulate.py --pool-plan trial --workers 1
python examples/simulate.py --pool-worker trial
python examples/simulate.py --pool-status trial
python examples/simulate.py --pool-collect trial --out runs/trial
```

For a cluster, supply the submission script and job resources appropriate
to the site. Make sure workers see the same inputs, executables, Python
installation and cache. Use `PRAXIC_CACHE_LOCK_MODE=lockfile` when creating a
shared cache where advisory file locking is unsuitable. The cache records
the lock mode and refuses to mix modes. Keep the environment consistent
between the planning, worker and collection jobs. Praxic does not submit
jobs to a scheduler itself.
