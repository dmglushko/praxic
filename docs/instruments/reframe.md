# Check saved Poisson solve times with ReFrame

The optional adapter runs a local ReFrame performance test on saved worker
measurements. It never schedules a solver, selects a host or authorizes reuse.
It assumes the caller recorded the right durations, execution IDs, freshness
and conditions. The check cannot authenticate those claims or establish that a
chosen reference is scientifically appropriate.

## Run the examples

From the repository root on Linux x86-64, use CPython 3.11 through 3.14.
The [wheel hashes](../../examples/instruments/reframe/requirements.txt) pin
[ReFrame 4.11.0](https://pypi.org/project/reframe-hpc/4.11.0/) and its dependencies.
Start with an empty environment for the first install.

```bash
repo=$PWD
base=$HOME/.cache/praxic/fieldtrial/reframe
examples=$repo/examples/instruments/reframe
python3 -m venv "$base/venv"
py=$base/venv/bin/python
PIP_CACHE_DIR="$base/pip-cache" "$py" -m pip install --only-binary=:all: \
    --require-hashes -r "$examples/requirements.txt"
"$py" -m pip check
out=$(mktemp -d)
for name in single hardware
do
    PYTHONPATH="$repo" "$py" -B -m praxic_evidence.instruments.reframe \
        "$examples/$name.json" "$out/$name.json"
    cat "$out/$name.json"
done
PRAXIC_REFRAME_PYTHON="$py" python3 -B -m unittest discover -s tests -p test_instrument_reframe.py
```

For an offline install from the field trial's saved wheels, add
`--no-index --find-links="$base/wheels"` to the pip install command.

Both examples use synthetic timings. [single.json](../../examples/instruments/reframe/single.json)
passes at 0.11 s. In [hardware.json](../../examples/instruments/reframe/hardware.json),
the first measurement equals the 0.375 s limit and the second exceeds it.
Change both samples to `Example CPU B` to apply the 0.5 s limit and pass both.

## Set the comparison policy

Supply one group of comparable solves per UTF-8 JSON request.

- Provide exactly `repetitions` samples, a positive integer count. Each needs a
  unique, nonblank string `id` without surrounding whitespace, positive numeric
  `seconds` and literal `fresh: true`. Use the original worker execution ID.
  If supplied, `cached`, `cache_hit` and `reused` must each be false.
- List the metadata fields that must agree in `match`. This nonempty list may
  include custom fields such as a mesh digest or solver build ID. Missing, null
  or empty values are ineligible. Comparisons preserve JSON types and array
  order. The standard fields are a nonblank `cpu_model`, a nonempty `affinity`
  array of distinct nonnegative CPU IDs and positive integer `threads` and
  `degree`. Leave a field out of `match` to allow it to vary.
- Give a positive `reference_seconds` and nonnegative fractional `tolerance` for
  a common limit. For hardware-specific limits, replace those two keys with
  `references`. Each row contains both numbers and a `when` object. Use the same
  nonempty subset of `match` fields in every row, with distinct exact values.
  An unlisted target is ineligible. There is no wildcard or fallback.

Every eligible repetition must satisfy
$t_i \le t_{\mathrm{ref}}(1+\mathrm{tolerance})$. There is no averaging,
lower limit or retry. ReFrame uses floating-point seconds. The adapter rejects
nonfinite numbers, integer timings or limits outside the exact range through
$2^{53}$, duplicate JSON keys and policies with an overflowing threshold.

## Read the result

Check the process exit code first. Exit zero means the adapter evaluated the
request. Read `passed` and `status` in the output.

| Status | Passed | Meaning |
| --- | --- | --- |
| `pass` | true | Every native metric passed. |
| `fail` | false | ReFrame reported a performance failure. Inspect `observed` by sample ID. |
| `ineligible` | false | `reasons` lists evidence problems. No native test ran and `report` is null. |

Malformed input, invalid policy, unavailable tools and missing or inconsistent
native reports exit nonzero with a diagnostic. Disregard any older output at
the same path. Use different input and output files in existing directories.

For eligible samples a fixed local job reads only the numeric times with
`/bin/cat`. ReFrame extracts them as `solve_1`, `solve_2`, etc. Its
[custom reference index](https://reframe-hpc.readthedocs.io/en/stable/regression_test_api.html#reframe.core.pipeline.RegressionTest.reference)
selects from the full table using the recorded target. The index is SHA-256
of the compact, sorted, ASCII-escaped JSON `target` object, or of `{}` for a
common limit. `matched` records the full comparison context.

The summary gives the selected reference, `threshold_seconds`, tool version,
[native exit code](https://reframe-hpc.readthedocs.io/en/stable/manpage.html#exit-status)
(0 or 4), input and report SHA-256 digests and an absolute `report` path.
Archive that separate, unmodified ReFrame JSON file with the request and
summary. Its host, user and job times describe the local check. Its temporary
stage and log paths expire after the check. Each invocation uses a private
directory, built-in local configuration and no results service or shared cache.
