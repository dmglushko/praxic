# Publish checks for a researcher module

Ship a small JSON suite with your [module](modules.md) so another researcher
can check a known result on their own machine. Try the
[decay suite](../examples/contributions/decay/checks/suite.json) from the
repository root.

```sh
praxic conformance validate examples/contributions/decay/checks/suite.json
praxic conformance run examples/contributions/decay/checks/suite.json --json
```

`validate` reads the suite, manifest, declared files and fixtures. It checks
all cases without importing the module, running it or checking its installed
dependencies. Review the paths and the code before running a suite. Relative
paths can reach parent directories.

**Only run trusted modules.** `run` executes local code with your permissions.
It installs nothing. If any case is invalid, no program starts. Otherwise each
case runs in order with a new private temporary cache, even when two cases have
identical inputs and settings. Praxic discards the cache after each case.
The program can still modify other files. An execution error is recorded and
Praxic continues with the remaining cases.

## Write a suite

Save this as `checks/suite.json` beside a `modules/` directory and a
`rates.json` fixture, using the layout of the [example](../examples/contributions/decay/README.md).

```json
{
  "praxic_conformance": 1,
  "module": "../modules/decay",
  "cases": [
    {
      "name": "fast Heun",
      "inputs": {"rates": {"path": "../rates.json"}},
      "settings": {"case": "fast", "method": "heun", "steps": 4},
      "metrics": {
        "calls": {"value": 8},
        "error": {"value": 0.0172526073883873, "atol": 1e-14}
      }
    }
  ]
}
```

Four Heun steps use eight derivative evaluations. For rate 2 the estimated
fraction remaining is $0.625^4$. Subtracting $e^{-2}$ gives the expected error.
Derive targets independently and choose tolerances appropriate to the method.

- Use UTF-8 JSON with version `1`. Unknown fields and duplicate keys are errors.
  Give each case a unique nonblank name. Include at least one case.
- Resolve the module folder or `module.json` and input paths relative to the
  suite file. Use forward slashes. Each input takes a fixture object with
  `path` and optional `sha256`, or a nonempty array for a multiple input.
  Copy the fixture digest from `validate --json` after reviewing the data.
  Bare files cannot satisfy ports requiring provenance contracts.
- Supply settings as typed JSON values. Omitted settings use manifest defaults.
  Omit `inputs` or `settings` if none are needed.
- Include at least one declared output or metric per case. For byte-exact
  results use `"outputs": {"endpoint": "<BLAKE3 content ID>"}`. Obtain the ID
  from a reviewed `praxic module run ... --json` result. Both digest types
  use 64 lowercase hexadecimal digits. Even whitespace or floating-point
  formatting changes can alter a file ID.
- Each metric requires a finite numeric `value`. Optional finite, nonnegative
  `atol` and `rtol` default to zero. A measurement $m$ passes for target $v$
  when $|m-v| \leq \max(\mathrm{atol}, \mathrm{rtol}|v|)$. Missing, boolean,
  nonnumeric or nonfinite measurements cannot pass.

## Read the report

Both commands support `--json`. In Python, call `validate_suite(path)` or
`run_suite(path)` from `praxic.conformance` for the same dictionaries.
The report includes the suite SHA-256, module name, version and declared file
digests, resolved settings and input digests. Compare each case's `expected`
and `measured` values and review any `failures` or `error`. Validation alone
produces no measurements. Digests identify the files checked. They do not
authenticate the publisher or capture the full execution environment.

Exit code 0 means `valid` for validation or `passed` for execution. Code 1
means `invalid` or a `failed` comparison. Code 2 means an execution `error`
and takes precedence over mismatches.
