# Researcher modules

For existing programs, [link project sources and infer workflow connections](linked-workflows.md).

Use [Studio](module-studio.md) to edit the interface and source, or use the
[manifest editor API](module-authoring.md). Publish [reference checks](conformance.md)
so colleagues can test their installation independently.

A module is a folder holding an ordinary script or program and a `module.json`
manifest that describes it: typed file inputs and outputs, typed settings,
optional metrics, the code files it depends on and the resources it needs.
Praxic runs a module as a normal cached stage, so results are reused until
the code, the version, an input or a setting changes. Modules are trusted
code. Praxic never sandboxes them. Use [port contracts](port-contracts.md)
to declare expected units, data types, shapes and coordinate frames.

## Start a module

```sh
praxic module init my-module
praxic module run my-module --input values=my-module/example.csv --set factor=3
praxic module run my-module --input values=my-module/example.csv --set factor=3   # HIT
```

`init` writes `module.json`, `main.py`, a helper `csvio.py` and an example
input into a new or empty folder. The script has no Praxic imports. Run it by
hand with the same flags while you develop it.

## The manifest

```json
{
  "praxic_module": 1,
  "name": "smooth",
  "version": "1.0.0",
  "category": "filter",
  "description": "Smooth the value column of a t,value CSV series.",
  "runtime": "python",
  "entry": "smooth.py",
  "code": ["series.py"],
  "requires": [],
  "inputs": {
    "signal": {"type": "table/csv/series", "description": "CSV with columns t,value."}
  },
  "outputs": {
    "smoothed": {"type": "table/csv/series", "ext": ".csv"}
  },
  "settings": {
    "window": {"type": "int", "default": 5, "min": 1, "max": 51},
    "method": {"type": "str", "default": "mean", "choices": ["mean", "median"]}
  },
  "metrics": {
    "rmse": {"label": "Root mean square error", "unit": "", "direction": "minimize"}
  },
  "resources": {"cpus": 1, "mem": "512M", "time": "00:05:00"}
}
```

| Key | Meaning |
| --- | --- |
| `praxic_module` | Manifest format, currently `1`. Other values are refused. |
| `name`, `version` | Lowercase name (`a-z`, `0-9`, `.`, `_`, `-`) and a version string. Both are part of the cache key. |
| `category`, `description` | Free text for listings. Changing them never invalidates results. |
| `runtime` | `python` (default) runs `entry` with the interpreter running Praxic. `executable` runs `entry` directly, so it needs the executable bit. |
| `entry`, `code` | Relative paths with `/` separators inside the folder. Their contents are hashed, so editing any of them runs the module again. |
| `requires` | Text only, such as `"numpy>=1.24"`, shown by `inspect`. Praxic never installs anything. |
| `python_lock` | Optional object mapping Python distribution names to exact installed versions. |
| `inputs` | Name to `{"type", "description", "optional", "multiple"}`, or just a type string. |
| `outputs` | Name to `{"type", "ext", "description"}`. At least one output is required. |
| `settings` | Name to `{"type", "default", "choices", "min", "max", "description"}`. `type` is `int`, `float`, `bool` or `str`. A setting without `default` is required. `min` and `max` apply to numbers. |
| `metrics` | Name to `{"label", "unit", "direction", "description"}`. `direction` is `minimize`, `maximize` or omitted. |
| `resources` | Any of `cpus`, `mem`, `mem_per_cpu`, `time`, `gpus`, `isolate`, as for `run_stage(resources=)`. |

By default input, output and setting names share one namespace and use `a-z`, `0-9`
and `_`. The name `info` is reserved. Keys starting with `x-` are ignored,
so tools can keep their own data in the manifest. Unknown keys are errors,
with a suggestion when the name looks like a typo.

## Pin Python dependencies

For a Python module, add a top-level field like this to `module.json`.

```json
{"python_lock": {"numpy": "2.2.3", "scikit-learn": "1.6.1"}}
```

Use distribution names, such as `scikit-learn` for the import `sklearn`.
Names start and end with ASCII letters or digits. Praxic lowercases names
and treats runs of dots, underscores and hyphens as one hyphen. Duplicate
names after normalization are errors. Values are literal version strings
with numeric release parts and optional suffixes in order, for example
`1.0rc1`, `2.0.post1.dev2` or `2.3.0+cpu`. Local labels use lowercase
letters, digits and dots. Include the full local label. `1.0`, `1.0.0` and
`1.0+cpu` are distinct. Operators, ranges, wildcards, URLs, extras and
markers are unsupported.

```sh
praxic module check-env my-module
praxic module check-env my-module.zip --json
```

The check reads installed distribution metadata with the interpreter
running Praxic. It never imports the requested packages or runs the entry.
It accepts a folder, manifest or pack and exits with 0 for a match or no
pins, 1 for missing or different versions, and 2 for errors. JSON includes
`status`, `python`, `python_lock`, `installed` (null for missing versions)
and `problems` on completed checks. Validation, inspection, packing,
installation and static workflow planning work without the packages.

Cache probes and runs check pins before lookup, even for cache-only runs.
Praxic checks again when preparing a command. The stage key includes the
normalized names and exact versions, independent of order and installation
folder. After an upgrade, update the pins to use the new environment and
get a fresh key. Omitting the lock or using `{}` keeps the original key.
All `requires` text remains advisory, even entries containing `==`.

## How the program is called

By default each input, setting and output `x` arrives as `--x VALUE`.
Linked adapters use `qualified_flags: true`, which allows the same local name
in separate groups and passes `--input.x`, `--setting.x` and `--output.x`. An input marked
`multiple` repeats its flag. A setting left at `null` is omitted. Booleans
arrive as `true` or `false`. Outputs are paths the program must write. When
the manifest declares metrics, the program also gets `--info PATH` and
writes a JSON object there, such as `{"rmse": 0.07}`. The working directory
is the caller's, so use the paths you are given.

A Python entry runs as `python -B /path/to/entry.py ...`. Python puts the
entry's folder on `sys.path`, so `import series` finds a helper next to it,
and `-B` keeps `__pycache__` out of the module.

## Types

An output may feed an input when the types are equal, when the input type is
`file`, or when the output type is a subtype of the input type, so
`table/csv/series` feeds `table/csv` but not the other way round. Categories
never affect compatibility.

```python
from praxic.modules import check_connection, compatible

compatible("table/csv/series", "table/csv")        # True
check_connection(smooth, "smoothed", score, "estimate")  # raises ModuleError if not
```

`Module.run` also checks types at run time: passing an output of another
module to an input of the wrong type raises before anything runs.

## Use modules in an experiment

```python
from praxic import compare, run_experiment
from praxic.modules import load_module

smooth = load_module("examples/modules/smooth")
score = load_module("examples/modules/score")

def pipeline(run):
    noisy = run.raw_file("examples/modules/data/signal.csv")
    window = compare("window", [1, 5, 9])
    out = smooth.run(run, inputs={"signal": noisy}, settings={"window": window})
    errors = score.run(run, inputs={"estimate": out["smoothed"],
                                    "reference": "examples/modules/data/clean.csv"})
    return {"rmse": errors["errors"].info["rmse"]}

report = run_experiment(pipeline)
```

`Module.run(run, inputs=, settings=, name=None, **options)` validates the
inputs and settings, fills in defaults, and calls `run.run_stage`. It always
returns `{output name: Artifact}`. Other keyword arguments such as `cache=`,
`repeats=` or `resources=` go to `run_stage`. The manifest's resources are
the weakest layer. The same request without the helper:

```python
stage = smooth.stage()
out = run.run_stage(stage, inputs={"signal": noisy},
                    settings=smooth.resolve_settings({"window": 9}))
```

`stage()` builds a `Stage.from_cli` stage named after the module. Pass
`name=` to use one module as two separately named stages.
`examples/modules/pipeline.py` runs the full example.

## Inspect and validate

```sh
praxic module inspect examples/modules/smooth
praxic module validate examples/modules/smooth --json
```

Both read files only. Python files are parsed for syntax errors but never
imported or executed. `validate` exits 1 and lists every problem when the
module is invalid. Both also accept a pack archive.

## Pack and install

```sh
praxic module pack my-module -o my-module.zip
praxic module install my-module.zip ~/modules/my-module --sha256 <digest printed by pack>
```

A pack is a zip holding `module.json`, the entry, the code files and an
index, `praxic-pack.json`, with the size and SHA-256 of each file. Undeclared
files in the folder, such as example data, are left out. Packing the same
files again gives the same bytes. `pack` never overwrites an archive.

`install` checks the archive's SHA-256 when you give one, then refuses
symbolic links, absolute or `..` paths, duplicate entries (also ones that
differ only by case), entries missing from or not listed in the index, size
or digest mismatches, files the manifest does not declare, and an existing
destination. It unpacks into a staging folder next to the destination and
renames it into place only after the module validates. It never runs a hook
and never installs dependencies.

Cache keys depend on file contents and relative paths, not on the module
folder, so an installed copy reuses the results of the original.

## Python API

All in `praxic.modules`:

- `load_module(path) -> Module` reads and validates a folder or its
  `module.json`. Raises `ModuleError`, whose `problems` lists every issue.
- `validate_module(path) -> list[str]` and `inspect_module(path) -> dict`
  work on folders and pack archives.
- `check_module_env(path) -> dict` returns the environment check report.
- `init_module(directory, name=None) -> Module` writes the starter.
- `run_module(module, inputs, settings=None, cache=None, mode=None,
  require_cached=False) -> dict[str, Artifact]` runs one module outside an
  experiment.
- `pack_module(path, archive=None) -> dict` and
  `install_module(archive, destination, sha256=None, max_bytes=512 MiB) -> Module`.
- `compatible(output_type, input_type)` and
  `check_connection(source, output, target, input)`.
- `Module` has `inputs`, `outputs` (`Port`), `settings` (`Setting`),
  `metrics` (`Metric`), `code`, `requires`, `python_lock`, `resources`, `files`,
  `stage()`, `run()`, `resolve_settings()`, `check_inputs()`,
  `metrics_of(outputs)` and `to_dict()`. `Setting.parse(text)` converts
  command-line text. `to_dict()` is the JSON that `inspect --json` prints.

## Limits

- Only listed distributions are checked. Pin transitive dependencies
  explicitly. Praxic includes Python major and minor versions in the key.
  It does not hash installed package contents or detect same-version
  rebuilds, editable source changes, import shadowing, native libraries,
  drivers or interpreter patch updates. Bump the module version for
  changes outside the lock that affect results.
- Use a stable environment on all workers. The check sees the local
  interpreter's inherited environment. Set Python search paths before
  starting Praxic. `Module.run` rejects per-call overrides of `PYTHONPATH`,
  `PYTHONHOME`, `PYTHONUSERBASE` and `PYTHONNOUSERSITE` with a lock.
  Direct low-level stage calls and remote executors must keep the same
  environment. A lock neither installs packages nor isolates code.
- Files the program reads that are not declared under `entry` or `code` are
  neither hashed nor packed. Pass data as inputs instead.
- An `executable` module runs on systems that can execute its entry. Praxic
  does not check the platform.
- Runtime type checks cover outputs of modules built in the same process.
  Plain paths and other stages' artifacts are accepted as they are.
