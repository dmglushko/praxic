# Configure Praxic

Open the **Settings** tab in [web Studio](web-studio.md), or run
`praxic configure` in your project to open Studio on that tab. Add
`--scope machine` to start with machine settings. Studio and the CLI edit
the same versioned JSON files. You can also use Praxic without creating
any settings files.

![Studio project and machine settings](images/studio.png)

## Edit settings in Studio

Studio serves the opened directory on 127.0.0.1 and needs no Qt. Settings
reads both files each time the tab opens and checks this machine with the
project's own Python, as `praxic doctor --json` does. If that runtime
cannot run Praxic, the diagnostics show Studio's runtime and say so.
Nothing is written until you save.

1. Choose **Project** for settings to share. Select a profile and a
   scientific preset. **Overview** shows the preset's starting metrics.
2. Under **Start from this preset**, name a new folder inside the project.
   **New project** writes a [runnable starter](workflow-studio.md) with
   the selected preset and profile. Select **Open workflow** or run `praxic studio FOLDER`.
   **Sample CSV** writes synthetic observations and a protocol, then opens
   **Review** with their paths filled in. Review writes a new
   [offline page](visual-review.md). The preset supplies an example. It
   does not choose thresholds or change a protocol for existing results.
3. Choose **Machine** for local limits, cache paths, GPU IDs and Slurm
   account information. This scope also sets defaults for new projects,
   so its pages preview what a project without its own file would get.
4. Each field shows the value it would inherit. Its note says when a
   machine ceiling or an environment variable changes the result.
   Invalid text is marked on the field and blocks saving.
5. Open **Effective settings** to filter all resolved values and their
   sources. To clear a single override, use the reset arrow on its row.
6. Save with **Ctrl+S** or **Save changes**. **Revert** discards edits in
   this scope. **Reload** reads both files again. If a file changed on
   disk since Studio read it, saving is refused until you reload.

**Export** writes a new portable file inside the project from the current
draft. **Import** takes a file inside the project and shows
[the changes](config-compare.md) before loading it. The preview resolves
both sets of values on the same machine. Select a row to see a requested
value that exceeds local limits. **Use as draft** leaves the project file
untouched until you save. Saving an imported draft is refused if either
settings file changed after the preview. A machine file cannot be
imported as a project.

Paths you type in Settings must stay inside the opened directory. Studio
refuses symbolic links, existing destinations and a `PRAXIC_CONFIG` that
points outside the project. The machine file in your configuration
directory is the only file written elsewhere.

## Set up the same study from a terminal

In a fresh project directory, try the following commands. `config init`
requires a new file. `set` can create it when absent.

```sh
praxic doctor
praxic config profiles
praxic config init --profile research
praxic config set preset signal-processing
praxic config set execution.cores 8
praxic config set execution.repeats 3
praxic config set machine.max_cores 4 --scope machine
praxic config show --json
praxic config export shared.json
praxic config validate shared.json
praxic preset init sample
praxic review sample/observations.csv --protocol sample/review.json --html sample/review.html
```

Here eight cores are requested and four are available to this project.
An explicit `--cores 8` exceeds the local ceiling and is refused. The
portable file still requests eight. To remove the local override, use
`praxic config unset machine.max_cores --scope machine`.

On a second computer, use `praxic config import shared.json` in a fresh
project. Add `--replace` only when replacing an existing valid project
configuration. You can also put the exported file under version control
as `praxic.json`. Share [workflow code](project-handoff.md),
[modules](catalog.md) and [cache entries](cache-exchange.md) separately.

## Resolution rules

Praxic reads `praxic.json` in the working directory. It does not search
ancestor directories. The local file is `$XDG_CONFIG_HOME/praxic/config.json`
or `~/.config/praxic/config.json` when XDG is unset. Set `PRAXIC_CONFIG` or
`PRAXIC_MACHINE_CONFIG` to select explicit files. An experiment script's
`--config FILE` selects its project file. `PRAXIC_NO_CONFIG=1` skips automatic
file loading. Explicitly selected files must exist.

The selected profile comes from `PRAXIC_PROFILE`, project, machine or
`quick`, in that order. Resolution then applies the following layers from
lowest to highest priority.

1. The script's defaults and the selected profile.
2. Portable defaults in the machine file.
3. Explicit project fields.
4. Environment variables `PRAXIC_CORES`, `PRAXIC_CACHE_DIR`,
   `PRAXIC_CACHE_MAX_GB` and `PRAXIC_CACHE_LOCK_MODE`.
5. Command arguments, within the machine and scheduler limits.

Stage-specific arguments and per-stage policies can override experiment
defaults. An explicit cache object keeps its own location and verification
policy. Clients using a custom cache class keep their own configuration
unless they explicitly select a project file. Low-level `Cache()` and
`run_experiment()` calls remain under the caller's control.

`config show --scope project` or `--scope machine` reads one file.
`config show` includes the resolved values and sources, which can include
local details. Use `config export` for sharing. It combines portable settings
from both files and omits the entire machine section, environment variables,
command overrides and applied ceilings.

## Profiles

| Name | Defaults |
| --- | --- |
| `quick` | Keep script defaults |
| `development` | Run independent calls lazily and link final outputs |
| `research` | Verify cached bytes and link or copy final outputs |
| `hpc` | Verify bytes and prepare four Slurm workers with two CPUs, 8G and two hours each |
| `publication` | Bypass persistent stage reuse by default, warm up once, measure three times and keep all stage outputs |

The publication profile can significantly increase compute and storage.
The runner can share a request between branches. Check
[measurement evidence](measurements.md) before treating two observations
as independent.

## Version 1 fields

The format, version and scope are required. Omit a setting to inherit it.
Unknown fields, duplicate JSON keys, non-finite numbers and invalid values
are rejected. An example project file follows.

```json
{
  "format": "praxic-config",
  "version": 1,
  "scope": "project",
  "profile": "research",
  "preset": "signal-processing",
  "execution": {"cores": 8, "repeats": 3},
  "resident": {"cpu_mb": 2048, "gpu_mb": 1024, "max_cached": 4}
}
```

| Group | Fields and meaning |
| --- | --- |
| `profile`, `preset` | A profile above and one of the six [built-in preset names](presets.md) |
| `execution` | `cores`, `lazy`, `repeats`, `warmup`, `continue_on_error`, `max_branches` for local scripts and workflows. A branch limit marks results partial. |
| `launch` | `timeout_s` for `praxic plan`, `praxic run` and Studio runs, plus `max_new_stage_executions` for script and workflow commands and Studio. A stage request can include several measured processes. See [launcher limits](launch.md). |
| `cache` | `mode` is `use`, `refresh`, `read_only` or `off`. `verify_hashes` checks cached bytes. `bundle` is `link` for final outputs on the same filesystem, `outputs` to allow a copy or `stages` to include intermediates. |
| `resident` | `cpu_mb` and `gpu_mb` cap tracked live values per device. `max_cached` limits released, unpinned results kept for reuse. |
| `replay` | `cores`, `timeout_s`, `memory_mb` per-process address space and `scratch_mb` for the [isolated replay](replay.md). |
| `slurm` | `workers`, `cpus`, `gpus`, `mem` such as `8G`, and `time` such as `02:00:00` for [rendering scripts](slurm.md). |

Only the machine file can include a `machine` section.

| Fields | Meaning |
| --- | --- |
| `max_cores` | CPU ceiling for local stages, queues and replay. Child affinity applies to tracked launches where available. |
| `memory_mb`, `gpu_memory_mb` | The first limits queue reservations and resident host memory. The second limits resident memory per GPU. These do not enforce an operating system memory quota. |
| `gpu_ids` | JSON array of allowed queue IDs within the current allocation, for example `[0,1]`. Use `[]` to disable. |
| `resource_pool` | Optional [local queue pool](queue-resources.md) for shared CPU, GPU and memory reservations. Omit for independent queues. |
| `cache_dir`, `cache_max_gb`, `lock_mode` | Local cache path, quota in GiB and `flock`, `lockfile` or `none`. Use `none` only with exclusive access. An inherited workstation lock preference gives way to `lockfile` in Slurm jobs. |
| `slurm_cache_dir`, `account`, `partition` | Shared cluster cache path and site-specific submission details. Rendering never submits work. |

File paths in the machine document must be absolute or start with `~/`.
Memory settings ending in `_mb` use MiB. `cache.mode=off` can still create
temporary files. For data that must remain in memory, use a
[resident session](resident.md). Each device is budgeted separately.

```python
from praxic import load_config

settings = load_config()
with settings.resident_session(devices=("cpu", "cuda:0")) as session:
    print(session.summary())
```

The example declares logical device labels and does not allocate GPU memory.
Your program provides the arrays and can pass a `device_of` callback to
check their placement. See the [CuPy example](resident-gpu.md).

Local reports record a `configuration` section with effective execution
defaults and cache policy. The report as a whole can still contain paths,
commands and host metadata. Review it before sharing.
