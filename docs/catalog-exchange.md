# Send a locked catalog as one file

A lab can send one ZIP containing the original [catalog lock](catalog.md)
and exactly the module archives it selects. No module code runs during
packing, inspection or unpacking. These commands work offline and install
no dependencies.

## Sender

From the repository root, create a catalog and choose what to share.

```sh
praxic catalog add lab examples/modules/smooth
praxic catalog add lab examples/modules/score
praxic catalog lock lab smooth@1.0.0 -o study.lock.json
praxic catalog pack lab study.lock.json study.zip
```

Send `study.zip` and communicate the **catalog pack SHA-256** through a
separate trusted channel. The digest next to a module name covers only that
module archive. In this example the recipient gets `smooth` alone. Other
versions, `score` and loose files in the catalog stay behind.

## Recipient

Set `EXPECTED_SHA256` to the 64 lowercase hex digits you received from the
sender. Inspection checks the contents and reports the digest. A digest read
from the received file alone cannot authenticate its origin.

```sh
praxic catalog inspect-pack study.zip
praxic catalog unpack study.zip study --sha256 "$EXPECTED_SHA256"
praxic catalog restore study/catalog study/modules.lock.json modules
praxic catalog verify study/modules.lock.json modules
```

Stop on any error. Review the code and dependencies before running anything.
Run verification again immediately before execution. Hashes establish
integrity, and a malicious sender can still supply harmful code.

## Python and JSON

```python
from praxic.catalog_exchange import pack_catalog, inspect_catalog_pack, unpack_catalog

sent = pack_catalog("lab", "study.lock.json", "study.zip")
report = inspect_catalog_pack("study.zip")
received = unpack_catalog("study.zip", "study", sha256=sent["sha256"])
```

All three functions return a dictionary with `sha256` for the whole ZIP and
`modules` for its verified pins. Each CLI command accepts `--json` and adds
`status` and `trust` on success. Operational failures return exit code 2 with
`status` set to `error` and an `error` message.

## Format and limits

The outer ZIP stores `modules.lock.json` first, followed by
`catalog/NAME@VERSION.praxic.zip` in filename order. Entries have fixed
timestamps and permissions and use no outer compression, encryption,
comments or extra fields. Identical lock and archive bytes produce identical
output. Repacking or reformatting the lock changes the digest.

The lock may use up to 16 MiB. The lock and stored archives together may use
up to 512 MiB. The existing 512 MiB expanded limit also applies to each
inner module pack. Allow temporary space for the staged files and validation
of one expanded module at a time. Inspection publishes no files.

Use stable local directories under your control with existing parent
directories. Paths through symlinks, parent traversal and multiply linked
input files are rejected. Packing requires hard link support. Unpacking uses
the same Linux atomic rename as restore. Existing archives and directories,
including empty directories, are never replaced or merged.
