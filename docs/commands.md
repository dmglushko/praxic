# Praxic commands

Use `praxic --help` to find a command by task and `praxic COMMAND --help`
to see its arguments. You can also use `python -m praxic`.
`praxic --version` reports the installed Praxic distribution version, or
`unknown` when no distribution metadata is available.

## Find a command

| Task | Commands |
| --- | --- |
| [Launch a Python experiment](launch.md) or [cache an executable](execution.md) | `plan`, `run`, `exec` |
| [Schedule local jobs](queue.md) and [share resources](queue-resources.md) | `queue` |
| Distribute [Python stages](slurm.md) or [workflow sweep points](slurm-workflow.md) on Slurm | `slurm`, `cluster` |
| [Create a starter](starters.md) or [share it offline](starter-library.md) | `new`, `starter` |
| [Build modules](modules.md) and [test reference cases](conformance.md) | `module`, `conformance` |
| [Run workflows](workflows.md), [assess changes](impact.md) or [approve agent jobs](approvals.md) | `workflow`, `impact`, `approval` |
| Share a [module catalog](catalog.md) or [project](project-handoff.md) | `catalog`, `project` |
| [Trace results](inspection.md) and [audit measurements](measurements.md) | `inspect`, `explain`, `measurements` |
| [Check a protocol](verification.md) or [reproduce an experiment](replay.md) | `verify`, `replay` |
| [Compare branches](comparison.md), [review tradeoffs](review.md) and [estimate uncertainty](uncertainty.md) | `compare`, `review`, `uncertainty` |
| Export or check [tables](tables.md), [figures](figures.md) and [citations](citations.md) | `table`, `figure`, `cite` |
| [Keep research notes](studies.md) or [copy review templates](presets.md) | `study`, `preset` |
| [Find local documents](workspace.md), manage the cache, [transfer entries](cache-exchange.md) or hash files | `workspace`, `cache`, `exchange`, `hash` |
| [Bind a project runtime and open web Studio](web-studio.md) | `init`, `studio` |
| [Install in a new environment or update the current one](installation.md#install-in-another-project-or-update) | `install`, `update` |
| [Check the installation](doctor.md) or [edit settings](settings.md) in the terminal or Studio | `doctor`, `config`, `configure` |

## Try a workflow

From a directory without a `demand` subdirectory, create the
[forecasting starter](time-series.md), inspect its sweep and review the results.

```sh
praxic new demand --preset time-series
praxic workspace list demand --kind workflow --json
praxic workflow plan demand --config demand/praxic.json
praxic workflow run demand --config demand/praxic.json --out demand/run --record-impact
praxic impact check demand demand/run/workflow-snapshot.json --workspace demand
praxic review demand/run --protocol demand/review.json
```

Project settings default to the current directory. Here `--config` explicitly
selects the starter's file. Inspect `--json` on plan and run for the profile,
preset, hash checking and settings digest. After edits, repeat the
[impact check](impact.md) to trace potential effects to saved evidence.

Workspace discovery reads a bounded set of JSON files. Check `truncated`
and `diagnostics` if a file you expect is missing. Use
`workflow validate` to check a graph and its files. Only run trusted modules.

## Plan and run a Python experiment

`plan` and `run` execute Python code without sandboxing. Use trusted scripts
that call `experiment_main`. From the repository root, try the
quadrature example.

```sh
praxic plan examples/quadrature.py
praxic run examples/quadrature.py --out first-run
praxic inspect first-run
```

Planning estimates new work. Adaptive choices can leave the estimate
incomplete. Choose a fresh output directory for each run. Repeat
`--select NAME=LABEL` to select choices. To limit new stage requests, use
`run --max-new-stage-executions N`. Each request can include warmups and
repeats.

## Check and preserve a run

```sh
praxic run status first-run --stages
praxic run bundle first-run --stages
praxic run status first-run --stages --verify
```

By default, these commands check or bundle final outputs. Add `--stages`
to include intermediate artifacts. Both commands look in the run and the
local cache selected for this invocation. Pass `--cache-dir DIR` to choose
a different source. Paths to the original lab's cache in a report are
historical only. Bundle checks the size and BLAKE3 digest of each object
before publishing a hard link or copy. Status checks types and sizes.
Add `--verify` to read and hash the contents as well.

For a scripted handoff, use `praxic run status DIR --verify --json`.
Both status and bundle accept `--json`. Their `status` describes managed
objects in the requested `scope` (`outputs` or `stages`). Check the counts
as well as the exit code.

| Status | Meaning | Exit |
| --- | --- | --- |
| `bundled` | All requested objects are in the run, including the case of zero managed outputs | 0 |
| `cache_only` | At least one object still needs the local cache | 0 |
| `missing` | At least one required object is unavailable | 1 |
| `corrupted` | Status found invalid bytes, size or file type | 1 |
| `error` | The report could not be read or an operation failed, including refusal to bundle a corrupt object | 2 |

Status reports `missing_objects`, `corrupted` and `external_missing` separately.
A missing external input can prevent a rerun even when every managed output
is bundled. The path list can contain private machine information.

In Python, `load_run(path, cache=Cache(directory))` selects the fallback
for unbundled outputs. `saved_run_status` and `bundle_saved_run` accept
`cache_dir=directory`. The Python default is `PRAXIC_CACHE_DIR` or
`.praxic_cache`. External input paths remain references and are never
bundled by these commands.
For scripts literally named `status` or `bundle`, use a path such as
`./status` to distinguish the script from a saved-run command.

## Use commands in scripts

Check command help for JSON support. Place `--json` on the command that
accepts it, as in `praxic plan examples/quadrature.py --json`.
A usage error exits with code 2. With `--json`, it writes one object to
stdout with `"status": "error"` and a human-readable `error` string.
Without it, usage errors go to stderr. Check the exit code and fields
instead of matching the wording of the message.
