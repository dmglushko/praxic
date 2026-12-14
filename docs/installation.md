# Install only what you use

Choose one distribution or install several together. All four require Python
3.11 or newer. Use Linux or WSL for execution and for the optional MCP server.
A basic review uses only the Python standard library. The standalone
Review package can also analyze files on Windows and macOS. Isolated
[replay](replay.md) requires Bubblewrap and Linux user namespaces.

| Task | Install from a checkout | Python import | Command |
| --- | --- | --- | --- |
| Review CSV files and saved experiments | `python -m pip install ./packages/review` | `praxic_review` | `praxic-review` |
| [Keep CPU and GPU objects in memory](resident-graph.md) | `python -m pip install ./packages/resident` | `praxic_resident` | Python only |
| Cache a command-line program | `python -m pip install ./packages/cache` | `praxic_cache` | `praxic-cache` |
| Run experiments and use all the above APIs | `python -m pip install .` | `praxic` | `praxic` |
| [Edit and run projects on a desktop](workflow-studio.md) | `python -m pip install '.[studio]'` | `praxic` | `praxic configure` |

The runner and cache depend on `blake3`. The full package includes the same
source modules as the smaller distributions under its own name. You can
uninstall any one of them independently.

For the [graphical component chooser](offline-install.md), run
`python tools/install.py gui` from a checkout. For a terminal installation, try
`python tools/install.py install --venv .venv --studio`. The
[installer guide](offline-install.md) covers offline kits and verification.
Run `praxic doctor` to check the installation and available hardware.

## Install once per user

For the CLI and [web Studio](web-studio.md) on Linux or WSL, run
`python3 tools/install.py user` from the checkout. Use `praxic init`
in a new project or bind an existing runtime with `praxic init --python PATH`.
The web UI needs no extras. The `studio` extra installs the separate Qt UI.

## Install in another project or update

If you already have the full Praxic CLI on Linux or WSL, run these commands
from the new project directory. Git and internet access are required.

```sh
praxic install --studio
source .venv/bin/activate
praxic doctor
```

This creates a new `.venv`. Use `--venv PATH` for another location.
Omit `--studio` for the basic runner. Both commands accept `--studio`,
`--agents`, `--dataframe` and `--all`.

To update, activate the project's environment and run

```sh
praxic update
```

This follows GitHub `main`, even if the current install was pinned to an
older commit. It prints the installed commit and leaves project files and
lockfiles alone. Installed extras stay in place. Pass their flags again
to resolve any new optional requirements. For an editable installation,
update the source checkout with Git.

If this is your first install or your CLI predates these commands, activate
a virtual environment and run `python -m pip install --upgrade '.[studio]'`
from a current Praxic checkout, or use the GitHub instructions below.

## Install from GitHub

Create an environment with `python3 -m venv .venv` and activate it with
`. .venv/bin/activate`. Pick the command for your task. These commands use
Git and follow the default branch.

```sh
python -m pip install 'git+https://github.com/dmglushko/praxic.git#subdirectory=packages/review'
python -m pip install 'git+https://github.com/dmglushko/praxic.git#subdirectory=packages/resident'
python -m pip install 'git+https://github.com/dmglushko/praxic.git#subdirectory=packages/cache'
python -m pip install 'git+https://github.com/dmglushko/praxic.git'
```

For reproducible installs, insert `@<full-commit-sha>` immediately after
`.git` and before any `#subdirectory` fragment. To add an extra, use a named
requirement. For example, to review reports and run the read-only MCP tools
without installing the experiment runner, use

```sh
python -m pip install 'praxic-review[agents] @ git+https://github.com/dmglushko/praxic.git#subdirectory=packages/review'
```

## Review existing data

Run `praxic-review review` on an ordinary CSV file with the column names and
target you choose. The [worked example](review.md) includes the data and
options. Replace `praxic` with `praxic-review` in the review, compare,
inspect, measurements, table, figure, cite, uncertainty and verify commands. In Python, import those functions
from `praxic_review`.

- Install `'./packages/review[verify]'` for BLAKE3 content IDs in verification.
- Install `'./packages/review[agents]'` for verification and the
  [read-only MCP tools](agents.md). The command is `praxic-review-mcp`.
- With the full package, verification is included. Use `'.[agents]'` for
  `praxic-mcp` and the separate [approved jobs service](agent-jobs.md).
  Use `'.[dataframe]'` for pandas exports, `'.[studio]'` for the
  [desktop editor](settings.md) or `'.[all]'` for all three extras.
  PySide6 needs a working desktop display and system libraries for the Qt
  platform plugin. On a minimal Ubuntu installation that reports a missing
  `libEGL.so.1`, install the system package `libegl1`. On a headless node
  use `praxic config` instead.

## Cache one command

Try this in an empty working directory. GNU sort accepts a positional input
and writes to the path after `--output`.

```sh
printf 'pear\napple\n' > fruit.txt
praxic-cache exec sort --positional fruit.txt --output output=.txt --env LC_ALL=C --json
praxic-cache exec sort --positional fruit.txt --output output=.txt --env LC_ALL=C --require-cached
```

The first invocation prints a request key and the paths and content IDs of the
outputs. The second requires a cache hit. Use `--refresh` to rerun the program.
Copy any output you need to keep out of the cache before cleanup.

For programs that accept named options, each name maps to a long flag.
For example, `--input source=fruit.txt --setting order=asc --output out=.txt`
passes `--source PATH --order asc --out TEMPORARY_PATH` to the program. CLI
settings are strings. Declare any environment values that affect the result
using `--env NAME=VALUE`. Only run programs you trust.

In Python, provide a program directly for long flags or use a stage to
describe a custom interface.

```python
from praxic_cache import Cache, Stage

sort = Stage.from_cli(
    "sort", binary="sort", input_flags={"source": ""},
    output_flags={"out": "--output"}, output_specs={"out": ".txt"},
)
result = Cache().run(sort, inputs={"source": "fruit.txt"}, env={"LC_ALL": "C"})
print(result.path.read_text(), result.cached)
```

`Cache.run("./transform", inputs={"source": "fruit.txt"}, settings={"order": "asc"},
outputs={"out": ".txt"})` uses the named flags above. A single output named
`out` returns an artifact. Other declarations return a dictionary of artifacts
keyed by output name. The default output is `out` with extension `.bin`.

## Grow into an experiment

Switch the import to `from praxic import Cache, Stage` and use the same stage
with `run.run_stage` in an experiment. Keep the same cache directory (set
`PRAXIC_CACHE_DIR` when switching working directories). Identical stage
declarations, inputs, settings and environment share cached results. Changing
slot names or parameter types can change a request even when two commands
look alike. Use a single package's classes within a Python program.
If you have an `Artifact` from the other package, pass `artifact.path` as
the input. The receiving package hashes the current file at that path.

The review tools take a saved report or CSV from disk. You can transfer it
to a separate environment without transferring your executable or cache.
Check reports for sensitive metadata before sharing.
