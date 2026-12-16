# Link existing programs into a workflow

Use full Praxic in a trusted project. The split importer reads example commands
without running them. Each line becomes a separate cached step. Existing
[compound imports](import-methods.md) still run their lines as a single stage.

## Try a baseline and two refinements

In a fresh directory, create three small programs and an example command file.
These programs use integers as stand-ins for mesh revisions.

```sh
cat > generate.py <<'PY'
import sys
from pathlib import Path
Path(sys.argv[2]).write_text("1")
PY
cat > refine.py <<'PY'
import sys
from pathlib import Path
mesh = Path(sys.argv[2])
mesh.write_text(str(int(mesh.read_text()) + 1))
PY
cat > solve.py <<'PY'
import shutil
import sys
shutil.copyfile(sys.argv[2], sys.argv[4])
PY
cat > commands.txt <<'END'
python generate.py --output mesh.msh
python solve.py --input mesh.msh --output baseline.txt
python refine.py --mesh mesh.msh
python refine.py --mesh mesh.msh
python solve.py --input mesh.msh --output refined.txt
END
praxic workflow split commands.txt --ordered \
  --in-place refine.mesh --in-place refine_2.mesh > recipe.json
```

Use `--ordered` only when these commands represent one sequence in the same
project directory. Omit it for independent examples. Use `--in-place STEP.PORT`
for one argument that reads and rewrites a file. Praxic gives this argument a
private copy and collects the modified file as a new output with the same key.
For an unfamiliar program run `split` without this option first to see the
suggested names. The file is parsed one command per line with shell quoting.
Pipes, redirection and shell evaluation are unsupported.

Inspect `recipe.json`. Check the executable, every argument's role and value,
and the output types. The suggestions are guesses. Change the recipe before
confirming. To keep both results, add this top-level field (with the appropriate
comma) to the recipe. By default the last step supplies the reported artifacts.

```json
"artifacts": {"baseline": "solve.output", "refined": "solve_2.output"}
```

Run `praxic workflow suggest recipe.json`. Read the proposed workflow, source
candidates, reasons and unresolved ports. With this sequence the first solve
and first refinement both read `generate.output`. The second refinement reads
`refine.mesh`. The final solver reads `refine_2.mesh`.

For Python steps, review any `suggested_code` entries. These are possible local
imports found by reading the declared Python files. For example, if `generate`
uses `helper.py`, append `"helper.py"` to `steps.generate.definition.binding.code`
and run `suggest` again. The next review checks the helper's imports too.
Candidates can include optional imports. Praxic never adds them automatically.
Dynamic imports, arbitrary file reads and compiled dependencies can be missed.

Copy the returned digest into the command below after checking the review.

```sh
praxic workflow suggest recipe.json --accept DIGEST
praxic workflow plan .
praxic workflow run . --out first-run
```

Both import commands accept `--root DIR` (default current directory). Confirmation
rechecks the recipe, compiled files and graph. It creates
`modules/<step>.module.json` for new definitions, then writes `workflow.json`
without overwriting an existing workflow. A failed publication rolls back the
new definitions. Changing the recipe after publication has no effect on a run.
Commit the linked definitions, workflow and the original source files.

## Review and repair links

- A step contains either a new `definition` or a `module` path. To reuse the
  same definition twice, replace the entire second refinement step with
  `{"module":"modules/refine.module.json"}`. Step names remain distinct.
- In `definition.binding.rows`, `name` is a local key, `role` describes its use
  and `format` is the file type. Keep corresponding keys under
  `definition.examples.inputs` and `definition.examples.outputs` in sync when
  renaming them. Output row values are scratch paths. The original command
  supplies argument positions. Reviewed rows supply the runtime values.
- To use an external file, declare e.g.
  `"inputs":{"raw":{"path":"data/start.msh","type":"file"}}` at the recipe
  root and set `"inputs":{"mesh":"inputs.raw"}` on the consuming step.
  To select a producer explicitly use `"inputs":{"mesh":"generate.output"}`.
  The step's `settings` object overrides module defaults.
- Candidate sources must satisfy types, contracts and cycle checks. Ordered
  examples use the latest preceding writer of each declared path. The pass
  resolves reads before registering writes. An incompatible latest writer
  blocks preselection even if an older writer matches. For unordered examples,
  path, extension and name matches only help rank candidates. A sole compatible
  source can be proposed for a required, specific type without a path hint.
  Generic `file` and `json` need an ordered handoff or an explicit selection.
- An unresolved required input blocks publication. If steps communicate through
  undeclared side effects, declare the missing ports or keep them together as a
  compound stage. No tracing or automatic discovery of hidden dependencies occurs.
- For a scientific constraint, add e.g.
  `"contracts":{"inputs":{"mesh":{"properties":{"mesh.dimension":3}}}}`
  to the linked definition. See [matching rules](port-contracts.md).

## Change a single connection

Preview the addition of another refinement on just the final solver's input.

```sh
praxic workflow splice . solve_2.input extra modules/refine.module.json mesh mesh
```

Repeat with `--save` to persist the edit. For a list use `--index 0` for the
first element. The operation checks both connections and the whole graph before
changing the draft. The other solver continues to use the original mesh.

## Python API and execution

```python
from pathlib import Path
from praxic.linking import split_commands, review_import, apply_links

recipe = split_commands(".", Path("commands.txt").read_text(), ordered=True,
                        in_place=["refine.mesh", "refine_2.mesh"])
review = review_import(".", recipe)
print(review["suggestions"], review["unresolved"], review["digest"])
# After reviewing, call apply_links(".", recipe, reviewed_digest).
```

Use `praxic.linked.linked_definition(".", kind="python", source="solver.py",
function="solve", example="solve(3)")` for a Python function. Put the result in
a step's `definition`. For an open `WorkflowDraft`, `suggest_links(draft)`
ranks candidates for unbound inputs. Use `draft.bind` to choose a source or
`draft.splice(consumer, port, via, inlet, outlet, index=...)` after adding the
new node. Call `draft.save()` to publish a checked graph.

Loading a link captures the current declared code, template and adapter in a
temporary directory. The cache hashes the files that execute. Add helper paths
to `binding.code`. Rebuild external binaries yourself. Reload the workflow or
module to pick up edits. A retained Python object continues using its original
snapshot. Changing an example path alone cannot redirect a saved connection.

## Keep module code with a run

By default the temporary snapshots are released with their owners. To keep them,
use `praxic workflow run . --out saved --keep-modules` or
`run_workflow(".", out="saved", keep_modules=True)`. This can include private
source files and large binaries. Check the contents before sharing.

Praxic verifies and packs the loaded files before execution. After saving the
report, it publishes `saved/linked-modules/index.json`. Its `nodes` map gives
the SHA-256 digest for every planned linked node, including cache hits. Each
distinct pack is stored once per run as `<digest>.zip` in the same directory.
If publication fails, the command reports the error and the saved report
remains available. Native module folders are excluded.

For one standalone copy use
`praxic module pack modules/refine.module.json -o refine.zip`. Packs omit
example hints. External packages, inherited environment changes and undeclared
files are outside this capture. Runs execute trusted code without a sandbox.
