# Study notebooks

Keep a question, the observations on both sides, and the files behind them
in a project directory. Anyone with a copy can check which notes rely on
changed files. Praxic records the text you give it. It makes no judgement
about whether a claim is true.

[Open the notebook in Studio](study-studio.md) to follow links visually,
append observations from a run and check which claims need attention.
To combine changes from two researchers, [preview a merge](study-merge.md).

## Try it

In an empty directory on Linux, record two observations and a qualified claim.

```sh
printf 'batch,seconds\nA,7\n' > a.csv
printf 'batch,seconds\nB,12\n' > b.csv
praxic study create study.json --title 'Cooling trials'
praxic study add study.json q question 'How long does cooling take?'
praxic study add study.json h hypothesis 'All batches cool within ten seconds.' --depends-on q
praxic study add study.json a observation 'A took seven seconds.' --supports h --file dataset a.csv
praxic study add study.json b observation 'B took twelve seconds.' --contradicts h --file dataset b.csv
praxic study add study.json c claim 'Only A met the target in this trial.' --depends-on a --depends-on b
praxic study inspect study.json --id h
praxic study status study.json --kind observation --json
printf 'batch,seconds\nB,9\n' > b.csv
praxic study status study.json --id c
```

The last command exits with 1. It identifies observation `b`, the changed
file and its old and new SHA-256 digests. Entry `c` is stale because it
depends on `b`. Inspecting `h` still shows both observations. The arrows
`supports <- a` and `contradicts <- b` point from the source to the target.
Only `--depends-on` propagates staleness. Repeat any link or file option
to add multiple references. Targets must already exist when adding a note.

Every command accepts `--json`. Both read commands take optional `--id`
and `--kind` filters. Inspection reads the notebook alone. Status checks
the selection and its transitive dependencies. Exit 0 means success,
1 means stale evidence and 2 means invalid input or a command error.

## Python

Start in a fresh project containing the two CSV files.

```python
from praxic.study import add_study_entry, create_study, inspect_study, study_status

book = "study.json"
create_study(book, "Cooling trials")
add_study_entry(book, "h", "hypothesis", "All batches cool within ten seconds.")
add_study_entry(book, "a", "observation", "A met the target.",
                supports=["h"], files=[("dataset", "a.csv")])
add_study_entry(book, "b", "observation", "B missed the target.",
                contradicts=["h"], files=[("dataset", "b.csv")])
add_study_entry(book, "c", "claim", "Only A met the target.",
                depends_on=["a", "b"])

print(inspect_study(book, entry_id="h")["entries"][0]["incoming"])
report = study_status(book, kind="claim")
for note in report["entries"]:
    for index in note["changes"]:
        change = report["changes"][index]
        print(note["id"], change["entry_id"], change["path"], change["reason"])
```

Creation returns the notebook and addition returns the new entry. Both
queries return dictionaries with the selected entries and incoming links.
Status adds `current` or `stale`, the immediately stale dependencies, and
zero-based indices into a shared list of changes. Each change includes
the original snapshot and `actual_sha256` (null if unavailable). A moved
file appears as missing at its recorded path. Praxic never searches for
replacements. Restoring the original bytes clears that change. To document
a correction, append a new observation with a new ID and a new snapshot.

## Sharing and notebook versions

Copy the notebook **and** its evidence tree together, preserving exact
bytes and relative names. The directory containing the JSON is the project
root, regardless of the working directory. Paths use forward slashes.
Absolute paths, empty components, dot components, backslashes, colons,
symlinks and special files are rejected. Use regular files in a stable
directory. Reads and writes use POSIX directory descriptors. Writers
coordinate with a directory lock and publish each update atomically.
Creation refuses an existing path unless you explicitly pass
`--overwrite` or `overwrite=True`, which replaces the entire notebook.

New notebooks use version 1. The UTF-8 JSON object has exactly
`format_version` (integer 1), `title`
and `entries` (an array). Each entry has a unique `id`, a `kind`
(question, hypothesis, claim or observation), nonempty `text`, three
arrays of target IDs (`supports`, `contradicts`, `depends_on`) and a
`files` array. IDs start with an ASCII letter or digit and may also
contain periods, underscores and hyphens. Duplicate JSON keys, dangling
links, self-links and dependency cycles are errors.

Version 2 uses integer `format_version` 2 and adds exactly one required
field, `"scope": "excerpt"`. A [partial export](study-exchange.md)
sets this marker. Appending entries keeps it. Inspect and status return it
even when filtering by ID or kind. A query filter alone never changes
notebook scope. Version 1 has no scope field and can include older excerpts.

Each file stores `kind`, `path` and `sha256` (64 lowercase hexadecimal
digits). Use `run` for a saved Praxic report.json file. Praxic checks the
report marker, format version, branch count and indices. Partial or failed
runs can still serve as evidence. Attach any output files separately.
The other kinds (`code`, `dataset`, `protocol`, `figure` and `other`)
record opaque bytes. No linked code runs and no dataset or protocol
semantics are checked.

A current entry means its recorded files and prerequisites match their
snapshots. An entry with no such files has nothing to check. Hashes cannot
authenticate a notebook that someone has also edited. Preserve a trusted
copy or use version control to review changes to the notes and hashes.

## Send a subset to a colleague

Use [study archives](study-exchange.md) to preview and share linked entries
together with specific evidence files. Selected runs with original branch
indices are valid notebook citations. They remain partial for comparison
and verification.
