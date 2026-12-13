# Contribute a research workflow

A single reusable module or field preset is welcome. Start with a question
a colleague can check on a laptop. The [decay example](examples/contributions/decay/)
shows how to publish both without changing Praxic.

## Try a contribution offline

From the repository root in Bash, use Python 3.11+ with Praxic's test
dependencies installed (`python -m pip install -e '.[test]'` for initial setup).
Read the solver and protocol script before running them. This walkthrough
runs the restored copy in a new temporary directory.

```bash
export PYTHONPATH="$PWD/src"
set -e
example=examples/contributions/decay
work=$(mktemp -d)
python -m praxic module validate "$example/modules/decay"
python -m praxic preset validate "$example/preset.json"
python -m praxic module pack "$example/modules/decay" -o "$work/decay.zip"
python -m praxic catalog add "$work/catalog" "$work/decay.zip"
python -m praxic catalog lock "$work/catalog" decay@1.0.0 -o "$work/lock.json"
cp "$example"/{workflow.json,rates.json,preset.json,protocol.py} "$work/"
python -m praxic catalog restore "$work/catalog" "$work/lock.json" "$work/modules"
python -m praxic workflow validate "$work"
python "$work/protocol.py" > "$work/review.json"
python -m praxic catalog verify "$work/lock.json" "$work/modules"
python -m praxic workflow run "$work" --cache-dir "$work/cache" --out "$work/run"
python -m praxic review "$work/run" --protocol "$work/review.json" --json
python -m pytest -q tests/test_contributions.py
```

Expect 12 runs and two comparable pairs. The eight-call budget selects
eight Euler steps and four Heun steps in each pair. The catalog pins only
the module. Share the workflow, data, preset, protocol script and license
alongside the original archive and lock. Check a received lock against a
trusted copy. Verification detects changed bytes, and cannot establish
authorship or code safety.

Run the reference checks separately from the workflow. The
[module editor](docs/module-studio.md) offers the same checks from **Test suite**.

```sh
praxic conformance validate examples/contributions/decay/checks/suite.json
praxic conformance run examples/contributions/decay/checks/suite.json --json
```

## Author your own

Create a directory under `examples/contributions/` with a short README.
Include the question, public inputs or generator, exact commands, expected
result, assumptions and a case where the comparison would be misleading.

- **Module.** Run `python -m praxic module init my-module` in a scratch
  directory or adapt the [solver](examples/contributions/decay/modules/decay/).
  Declare file types, required columns, settings, dependencies, helper code
  and metric units in [the manifest](docs/modules.md). Connect the ports in
  a [workflow](docs/workflows.md). Validate, pack and run the restored copy
  as above. Bump the version whenever published pack bytes change.
- **Field preset.** Copy [preset.json](examples/contributions/decay/preset.json)
  or run `python -m praxic preset show generic > preset.json`. Define match
  keys, controlled settings, metric direction, units and validity checks.
  Run `python -m praxic preset validate ./preset.json` and
  `python -m praxic preset init ./preset.json demo` in a fresh directory.
  Try `python -m praxic review demo/observations.csv --protocol demo/review.json`.
  These rows only test the format. Bind the [preset](docs/presets.md) to
  your own case list, methods and budget or target before collecting data.
  Submit the JSON directly. The [catalog](docs/catalog.md) stores modules.

## Before opening a pull request

- Credit authors by their chosen public names. Identify original work and
  adaptations. Give source, version, license and redistribution terms for
  code and data separately. Include required notices and confirm permission
  to contribute under the repository's [Apache-2.0 license](LICENSE).
- Inspect the staged diff and pack contents for credentials, personal data,
  local paths and hidden metadata. Prefer synthetic inputs. Leave out caches,
  archives, generated reports and private or restricted datasets.
- Add a small test under `tests/` that checks an independent reference and
  rejects a broken comparison. In the PR, give the commands you ran, expected
  units and tolerances, observed result and limits of the claim.

## Maintainer checks

1. Trace attribution, permissions and notices back to the sources. Inspect
   all submitted files for private data. Read executable code and dependencies
   before running anything, including tests.
2. Reproduce in a clean directory. For modules, check the declared files,
   restore the exact version and verify immediately before use. For presets,
   validate and review both a complete fixture and one with a missing case.
3. Recalculate one case independently. Check that methods share inputs and
   endpoints, that the cost includes all relevant work, and that units,
   constraints and exclusions match the stated question. Run the focused
   tests and check the claim against the full declared case list.
