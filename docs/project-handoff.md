# Hand off a workflow

Run these commands from the repository root with Praxic installed. Packing,
inspection and restoration are offline. They validate declarations and Python
syntax without importing or running project code.

```sh
praxic project pack examples/modules/workflow.json -o smoothing.praxic \
  --protocol examples/modules/workflow-review.json --preset signal-processing
praxic project inspect smoothing.praxic --json
praxic project restore smoothing.praxic restored \
  --input signal=examples/modules/data/signal.csv \
  --input clean=examples/modules/data/clean.csv
```

By default only each input's name, relative path, byte count and SHA-256
travel with the workflow. Even a digest can identify known data. Inspection
checks the included bytes and uses temporary empty files for omitted inputs
during static graph validation. Restore requires exactly one local file per
omitted name. It copies and verifies each file before publishing the new
directory. To share the data too, pack with `--include-inputs` and leave off
the restore mappings. Use an existing parent and a fresh name for each
archive and restore directory.

**Integrity checks cannot authenticate the publisher.** Anyone can change
files and recompute the inventory. Verify the archive through a trusted
channel and review the code before running it. Install runtime dependencies
separately. Workflow execution runs the supplied programs with your privileges.

```sh
praxic workflow run restored -o smoothing-run
praxic review smoothing-run --protocol restored/review.json --json
```

The example compares mean and median smoothing under the declared peak error
budget. The optional protocol is saved as `review.json`. A preset name or
local JSON definition becomes `preset.json`, an independent template. Each
document is validated separately. Review checks the protocol against actual
results after execution.

## What travels

Only `workflow.json`, referenced module manifests, their entry and declared
code files, requested review documents and explicitly included inputs are
copied. No directory scan, environment, cache, settings file or credential
store is needed. Source and mapping locations are never added to the index.
Review declared content for embedded secrets and machine dependencies before
sharing. Praxic rejects common sensitive filenames and absolute paths in JSON
metadata but cannot detect secrets in arbitrary code or data.

Use portable relative names following the module filename rules. Hidden
paths, links, special files and conflicting names are rejected. Keep the
local files and parent directories stable during the operation. Allow enough
temporary disk space for the included files during inspection and the full
project during restore.

## Format and Python API

Version 1 starts with ASCII `praxic-project-v1` and LF, then a 32-byte binary
SHA-256 of the following inventory line including its LF. The line is compact
sorted-key JSON (ASCII escapes, at most 4 MiB). Its `files` array is sorted
by relative path. Included files follow in order as uncompressed bytes of
the recorded sizes. There are no timestamps, link records or host permissions.
Only executable runtime entry points receive execute permission.

`praxic.project` exposes `pack_project(workflow, archive, *, include_inputs=False,
protocol=None, preset=None)`, `inspect_project(archive)` and
`restore_project(archive, directory, *, inputs=None)`. Each returns the archive
inventory. Pass a dictionary of workflow input names to local paths as
`inputs`. The inventory's `included` flags always describe the archive.
