# Share a pinned set of modules offline

To send selected versions together with their lock, [pack the catalog](catalog-exchange.md).

A lab can keep a directory of [module packs](modules.md) on local storage and
copy selected versions to another machine. Catalog commands only inspect, hash,
pack and unpack files. They never run a module, install dependencies, resolve
versions or contact a service.

## From the repository root

```sh
praxic catalog add lab examples/modules/smooth
praxic catalog add lab examples/modules/score
praxic catalog list lab
praxic catalog list lab --name smooth --category filter --version 1.0.0
praxic catalog list lab --input-type table/csv/series --output-type report
praxic catalog lock lab smooth@1.0.0 score@1.0.0 -o study.lock.json
```

The last search finds `score`. It accepts a series and produces `report/json`,
which can feed an input of type `report`. Filters combine with AND. Name,
version and category match exactly. For `--input-type`, supply the upstream
output type. For `--output-type`, supply the downstream input type. At least
one port must match in each requested direction. As in `modules.compatible`,
an input accepts its own type and subtypes, and a `file` input accepts anything.
Check the actual column meanings, units and required ports separately.

Copy the lock and the two original archives in `lab/` to the other machine.
The catalog can have a different path. Check the lock against a trusted copy
or an independently authenticated digest before restoring.

```sh
praxic catalog restore lab study.lock.json modules
praxic catalog verify study.lock.json modules
```

This creates `modules/smooth/` and `modules/score/`. **Review the code and
verify immediately before execution.** Stop on a nonzero exit. Verification
is an explicit step and does not gate later module commands automatically.
It works without the catalog. It compares all files, their sizes, SHA-256
digests and owner execute bits, checks the manifests, and rejects unexpected
files and directories, including generated caches. Restore into another new
directory to recover from drift. Keep outputs outside the modules directory.

Append `--json` to any subcommand for a success object with `status`, `modules`
and a `trust` reminder. Operational errors return status 2 with `status` set
to `error` and an `error` message. Argument parsing errors use argparse.

## Python API and storage

```python
from praxic.catalog import add_module, list_modules, lock_modules, restore_modules, verify_modules

add_module("library", "examples/modules/smooth")
add_module("library", "examples/modules/score")
matches = list_modules("library", input_type="table/csv/series", output_type="report")
lock = lock_modules("library", ["smooth@1.0.0", "score@1.0.0"], "lab.lock")
restore_modules("library", "lab.lock", "installed")
verify_modules("lab.lock", "installed")
```

- `add_module(catalog, source)` creates the catalog if needed and returns one
  entry. Pass a module directory or a pack from `praxic module pack`. Only
  declared files go into a new pack. Identical archive bytes are accepted
  again. Changed bytes require a new version, even if only ZIP metadata
  changed. Preserve original archives instead of repacking on another host.
- `list_modules(catalog, *, name=None, category=None, version=None, input_type=None, output_type=None)`
  returns entries in filename order. Each entry contains the pin plus
  `category`, `description`, `requires`, and `inputs` and `outputs` mapping
  port names to types. There is no separate index to synchronize. Listing
  validates every top-level `NAME@VERSION.praxic.zip` and fails on a malformed
  or misnamed pack with this suffix. Other filenames are ignored.
- `lock_modules(catalog, selections, output)`, `restore_modules(catalog, lockfile, destination)`
  and `verify_modules(lockfile, directory)` return the lock on success.
  Invalid data raises `ModuleError` (a `ValueError`) and filesystem failures
  can raise `OSError`. Lock and restore inspect only selected archives.

The UTF-8 JSON lock has exactly two fields. `praxic_module_lock` is integer 1
and `modules` is a nonempty array sorted by name when written. Each pin has
`name`, `version`, `manifest_sha256` (raw module.json bytes), `archive_sha256`
(entire ZIP) and `files`. Each file record contains a module-relative POSIX
`path`, integer byte `size`, `sha256` and boolean `executable`. Digests are 64
lowercase hex digits. One exact version per name is allowed. Duplicate keys,
unknown lock fields and nonfinite numbers are rejected. No host paths,
timestamps or download addresses are needed.

## Trust and limits

Hashes establish agreement with a lock. Anyone who can replace both the
lock and the packs can publish different code with valid hashes. The catalog
does not authenticate authors or certify safety. A contributor controls the
manifest, including its description and dependency hints. Review the source,
runtime and dependencies independently. The lock covers neither the runtime
environment nor datasets, libraries, permissions beyond the owner execute bit,
or scientific reproducibility. Only restore checks archive bytes.

Use stable local directories under your control. Paths through symbolic links,
`..` components and multiply linked input files are rejected. Existing locks
and destination directories, even empty ones, are never replaced. Parent
directories must exist. Publication requires hard link support for packs and
locks and Linux `renameat2` with `RENAME_NOREPLACE` for the staged restore.
Allow space for temporary extraction and the full installation. The existing
512 MiB expanded limit applies per pack. There is no aggregate quota, sandbox
or protection against concurrent hostile filesystem changes, including changes
between verification and execution.
