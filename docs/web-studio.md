# Local web Studio

On Linux or WSL with Python 3.11 or later, install from a checkout once.

```sh
python3 tools/install.py user
```

This puts the application in `~/.local/share/praxic/cli` and links
`~/.local/bin/praxic`. Put `~/.local/bin` on PATH. The application includes
its web assets and uses the Python standard library to serve them. No Qt,
Node.js, browser extension or external web service is needed. Installing
dependencies requires network access. The [offline kit](offline-install.md)
is another option for a disconnected machine.

## Try a project

```sh
praxic new decay --preset numerical-simulation
cd decay
praxic init
praxic studio
```

Run `init` once in a trusted project. It installs the runtime in a fresh
`.venv` and creates `praxic.json` only if missing. A Git installation
uses its installed commit. A checkout installation builds from that
checkout's current contents. Preserve the checkout for future projects.
To reuse an existing installation, run `praxic init --python /path/to/venv/bin/python`
instead. The interpreter must already have Praxic installed. Add
`--replace` to change the binding. Keep scientific dependencies and
runtime pins in the project's own installation instructions.

Bindings are private to the user under the XDG configuration directory.
The installed `praxic` launcher looks up the nearest bound directory for
`plan`, `run`, `workflow`, `exec`, `cluster`, `slurm`, `queue` and `doctor`.
Web Studio uses the binding for the directory it opens. An explicit
`--python` overrides it for one session. Unbound projects use the
launcher's Python. No automatic activation is needed. An activated
environment can supply a different `praxic` earlier on PATH.

`praxic update` follows GitHub main for the CLI installation you invoked.
It does not upgrade other bound environments. For an unpublished checkout
build, wait until main includes those changes before using the updater.
All Studio entry points open the browser application.

## Work in the browser

Open `praxic studio DIR` on a trusted local directory. On WSLg Studio
tries the Windows default browser. If needed, copy the private URL from
the terminal. Keep the terminal open and press Ctrl+C to stop serving.
The URL grants access to the project and the ability to execute its code.
The server binds to 127.0.0.1 and requires a session token and same-origin
requests. Do not publish it through a public proxy.

- **Experiment** imports [existing methods](import-methods.md) and
  displays the connections in `workflow.json`. Select a stage to edit
  connections and vary settings, or [compare paths](workflow-studio.md#compare-or-replace-a-path)
  against an independent check. A shared sweep affects all consumers.
  Edit JSON gives access to the full file. Saving validates the workflow and rejects
  stale revisions. Plan inspects the applied draft or saved workflow. Run locally executes
  trusted modules after confirmation and saves a new run directory.
  The request waits for completion. Closing the page does not stop work.
- **Review** reads saved runs one directory below the project, `runs` or
  `results`. It also reads folders with `branches.csv` and optional
  `cycles.csv` and `checks.json` in the project or `results`. Limit
  each file to 16 MB. Choose a metric, filter rows and click a bar or
  table row to inspect raw values. Checks link to a branch only when
  their space-separated `key=value` scope identifies exactly one row.
  For a [paired workflow](workflows.md#paired-comparison), the selected
  branch shows both decisions, stage settings, costs and cache use.
- **Slurm** writes a job array with the project interpreter and absolute
  paths. Render on the shared filesystem where it will run. Review the
  manifest, budget and script before submission. No scheduler is contacted.
  For a terminal-only cluster, use [cluster render](slurm-workflow.md)
  or [slurm render](slurm.md) directly. Compute nodes need no browser.

To keep the browser on a workstation, use `praxic studio --no-browser --port 8765`
on a host where local servers are allowed. Forward that port with
`ssh -L 8765:127.0.0.1:8765 HOST` and open the printed URL locally.

## Views and shortcuts

Use `praxic configure` for [Settings](settings.md), including diagnostics,
machine defaults, profiles and project overrides. `praxic-studio` opens
the same application. Existing shortcuts such as `--module DIR`,
`--study FILE`, `--queue FILE`, `--monitor DIR`, `--workspace DIR`,
`--workflow PATH` and `--blank DIR` select the corresponding view.

The navigation bar also opens the [workspace browser](workspace.md),
[module editor](module-studio.md), [queue monitor](queue-studio.md) and
[research notebook](study-studio.md). Use `praxic studio DIR --view settings`
to choose a starting view without changing directory. The [migration
checklist](studio-migration.md) tracks capabilities specific to the
separate Poisson application.

## Exercise the interface

Install Playwright and its Chromium browser in a development environment.
Run the optional browser test against a disposable copy of the signal
example. It checks wiring, editing, planning, execution, filtering and
array rendering. Set `PLAYWRIGHT_CHROMIUM_EXECUTABLE` to an existing Chromium executable
if needed.

```sh
PRAXIC_TEST_BROWSER=1 python -m pytest -q tests/test_web_studio.py
```

The [solver walkthrough](../examples/imports/) includes prerequisites
and commands for the import, composition and comparison tests.
