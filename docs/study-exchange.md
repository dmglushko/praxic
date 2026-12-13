# Share a study offline

Start with the [cooling trials notebook](studies.md). Preview the claim and
its sources, then make a metadata-only archive or choose individual files.

```sh
praxic study pack study.json --id c --dry-run
praxic study pack study.json notes.pack --id c
praxic study pack study.json --id c --include a.csv --include b.csv --dry-run
praxic study pack study.json trials.pack --id c --include a.csv --include b.csv
```

Omit `--id` to share all entries. Repeat it to select several. Selection
follows outgoing `depends_on`, `supports` and `contradicts` links transitively.
It keeps the original order and includes each entry once. Selecting a
hypothesis alone does not pull in later notes pointing to it. Select those
observations too, or select a decision that depends on both sides.

For example, in the smoothing study, compare these previews before sharing.

```sh
praxic study inspect study.json --id peak
praxic study pack study.json --id peak --dry-run
praxic study pack study.json --id peak --id median-5 --dry-run
```

The first preview includes the question that `peak` depends on. It leaves out
the observation pointing back to `peak`. The second adds that observation
and its dependencies. Check the original locally for other relevant notes.
Send only what you intend to disclose.

If any entries remain outside the selection after following links, Praxic
marks the notebook as an **excerpt**. The marker gives no omitted IDs,
text, paths, counts or link summaries. It applies to the whole notebook,
even if only unrelated entries were left out. It survives restore, appends,
merges and sharing every entry of an excerpt. Omitting file bytes alone
does not make a notebook an excerpt.

Review the title, notes, links, relative filenames, digests and sizes before
sharing. All appear even with no payload. Preview and packing read the
selected citations to check their current state. Each invocation checks
again, so inspect the final pack before sending. Only exact cited paths
passed to `--include` contribute bytes. A report never pulls in adjacent
outputs. Missing files can be documented but cannot be included. Review
file contents for private information, including machine paths in reports.
Praxic copies included bytes unchanged.

To share a single bundled output, cite its relative path under the saved
run's `objects/` directory and include that exact path. A read-only hard link
to a cache object is accepted only when its BLAKE3 digest matches its
content-addressed name. This source check needs full Praxic or
`praxic-review[verify]`. The recipient can inspect and restore the independent
copy with plain Review. Other hard links are rejected.

## Check the handoff

On the receiving machine, use an existing installation of Praxic or
Praxic Review. No network or scientist environment is needed.

```sh
praxic study inspect-pack trials.pack --json
praxic study restore trials.pack received
praxic study status received/study.json
```

Inspection verifies the inventory checksum, notebook graph, selection,
source status consistency and all included file sizes and SHA-256 digests.
Restore verifies first and writes regular, non-executable files under a new
directory. Neither operation imports or runs attached code. Keep untrusted
files outside application and Python search paths.

Look for `notebook.scope` equal to `excerpt` in inventory JSON and `scope`
in restored study status. Incoming observations, including contradictions,
may be missing even when every entry is `current`. Ask the sender to check
the original or share more context. Older v1 packs could also be subsets.
An absent marker means unrecorded scope. Neither checksums nor checking
every available file establishes coverage.

The inventory reports **source status at packing time**. Each citation keeps
its recorded digest even if the included bytes have changed. In the cooling
example, `b.csv` changed and the claim depending on it remains stale.
Contradictions stay visible even when both observations are current.
After restore, status checks the local tree. Omitted files appear as missing
until supplied separately at their original paths. Archive commands return
0 on success even for stale studies. Invalid input returns 2. A stale
`study status` returns 1. All commands support `--json`.

## Python

```python
from praxic.study_exchange import (
    inspect_study_pack, pack_study, restore_study, study_inventory,
)

options = {"entry_ids": ["c"], "include": ["a.csv"]}
print(study_inventory("study.json", **options))
index = pack_study("study.json", "partial.pack", **options)
assert inspect_study_pack("partial.pack") == index
restore_study("partial.pack", "partial")
```

Each call returns the same inventory for unchanged inputs. `source_sha256`
identifies the exact original notebook bytes, including any unselected
entries. The archive contains only the selected notebook and its linked
entries. A recipient cannot independently verify omitted bytes or the
original notebook from a subset. Checksums detect corruption. Confirm
authorship and the archive digest separately with the sender.

## Format and limits

Version 1 starts with ASCII `praxic-study-v1` and LF, then the 32-byte
SHA-256 of the following inventory line including LF. The line uses Python
JSON with sorted keys, ASCII escaping and compact separators. It contains
`praxic_study` (1), `source_sha256`, sorted `selected` IDs, `notebook`,
`source_status` by ID and `files` sorted by path. Each file records `path`,
`included`, observed `size` and `sha256`, and `valid_run` for saved reports.
Missing observations use null. Included bytes follow in inventory order,
without compression, padding, permissions or timestamps.

Version 2 uses the same layout with `praxic-study-v2`, `praxic_study` 2
and a version 2 [notebook](studies.md) carrying `"scope": "excerpt"`.
All three versions must agree. Older readers need an update to open
excerpts. Exporting all entries of a v1 notebook keeps the v1 format,
including when a single selected ID reaches them all.

Use stable POSIX directories. The notebook and inventory are each limited
to 4 MiB. A selection can cite up to 1,024 files. Included bytes and
saved reports that are inspected as JSON may total 64 MiB. Omitted
datasets and other regular files are hashed in chunks outside that limit. Paths have at most 32 components, 255 UTF-8
bytes per component and 4,096 bytes overall. Hidden and tilde-prefixed
components, trailing spaces or periods, nonprinting characters, case or
Unicode normalization collisions, symbolic links, special files and conflicts with
`study.json` are rejected. Common home-directory paths in titles and notes
are rejected. This check cannot identify every secret. Existing archives
and destination directories are never replaced. A disk error during
restore may leave a partial directory. The notebook is written last.
