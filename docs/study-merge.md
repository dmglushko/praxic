# Merge two study notebooks

Use a merge when two people have independently added entries to the same
[study](studies.md). Give new entries distinct IDs, for example `lab-a.1`
and `lab-b.1`. If a colleague sent a [study pack](study-exchange.md),
inspect and restore it into a separate directory first. Use the restored
notebook as the second input.

## Preview and publish

Run this from the receiving project, with the restored project beside it.
Choose a new filename in an existing directory.

```sh
praxic study merge study.json ../received/study.json --dry-run
praxic study merge study.json ../received/study.json --out merged.json --expect-preview TOKEN
```

Replace `TOKEN` with the preview token. Both commands accept `--json`.
A conflict at preview exits 1. A bad argument or refused write exits 2.
Exit 3 means the merged notebook **was created** but local evidence is
stale or unavailable. Inspect `evidence_status` and `changes` before using it.
A clean preview or a merge with current local evidence exits 0.
The same commands are available under `praxic-review`.

```python
from praxic import merge_studies, preview_study_merge

left = "study.json"
right = "../received/study.json"
preview = preview_study_merge(left, right)
print(preview)
```

Preview reads only the two notebooks. Review `left_only`, `right_only` and
`identical` for the sorted entry IDs in each group. `entry_count` counts
distinct IDs across the inputs. A `conflict` blocks publication. Resolve the
diagnostics in `conflicts` with the authors and preview again. Malformed or
unsafe inputs raise `ValueError` or `OSError`.

```python
if preview["status"] == "ready":
    result = merge_studies(left, right, "merged.json", expected=preview["token"])
    print(result["evidence_status"], result["changes"])
```

The optional token binds the ordered pair of notebook byte hashes. Even
whitespace changes invalidate it. It covers neither evidence nor the output
location. Keep the summary with `left_sha256` and `right_sha256` for provenance.
For a restored notebook these identify the actual input bytes, which may
differ from the original full notebook identified by the pack inventory.

Publication creates a regular study file with entries sorted by ID. It
leaves both inputs untouched and refuses existing destinations, including
symlinks. A stale token or unresolved conflict raises `ValueError`.
A successful write returns `status` equal to `merged`.

Preview and merge report `scope` as `excerpt` if either input is an excerpt,
otherwise `unrecorded`. The merged notebook keeps the version 2 excerpt
marker even when merged with the original. Matching IDs cannot establish
that all context was recovered. Two version 1 inputs still produce version 1.
Scope does not affect evidence status or exit codes.

## What can be combined

Both titles must match exactly. Each notebook must pass study validation
independently, including all link targets and dependency cycle checks.
The file path and size checks for exchange apply. A local merge preserves
private notes. Archive sharing separately screens for common home paths in
titles and text. Ordinary web addresses with a `/users/` route are allowed. The merged
notebook must also fit the notebook size limit. Large inventories can
still exceed the separate [pack limits](study-exchange.md).

An ID shared by both notebooks contributes one entry when every field
matches. JSON object key order is immaterial. File and link list order
matters. A changed note, link, file kind or snapshot under the same ID
causes a conflict. The authors can record a new observation under a fresh
ID and link it to the original. Different observations can support and
contradict the same hypothesis. One entry cannot do both to the same target.

## Relocate evidence

Every citation keeps its original relative path and SHA-256. For example,
`../received/data/trial.csv` cited as `data/trial.csv` will be checked at
`data/trial.csv` beside the receiving notebook, under its `data` directory.
The merge never copies evidence. Supply reviewed files separately under
the same relative paths. Avoid overwriting existing evidence. If two
entries recorded different bytes at the same path, one local file cannot
satisfy both snapshots. Keep the separate projects for checking each version.

After writing, Praxic checks the receiving inventory. `current` means the
citations match. `stale` includes direct changes by entry ID, path and reason.
`unavailable` means the inventory could not be checked, for example because
a citation is a symlink. An empty change list in that case gives no assurance.
Run `praxic study status merged.json` after relocating files to see the local
checks and which dependent entries are stale. Checking never updates a
recorded hash.
