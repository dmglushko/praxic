# Develop Praxic

Praxic needs Linux, Python 3.11 or newer and nothing else. From a checkout:

```sh
python3 -m unittest discover -t . -s tests
python3 -m praxic --help
```

With `pytest` installed, `python3 -m pytest -q tests` does the same. Tests work in
temporary directories, without a network. Those that need Lean are skipped unless
you set `PRAXIC_LEAN` to an unpacked Lean 4.37.0 release. Slurm tests use small
stand-ins for `sbatch`, `squeue` and `scancel`.

To lint, run `ruff check praxic tests examples`.

Backwards compatibility is not required. Prefer the best current design, and do
not add shims for old behavior. Keep examples synthetic, and do not check in
studies, credentials or private inputs.
