# Export tables with provenance

`export_table` turns the values you name in a saved run into a plain CSV
table and records where every cell came from. `check_table` later rebuilds
the same table from the run and tells you whether the files still agree
with it. Both functions only read `report.json`. They evaluate no
expressions, open no artifact files and never change the saved run.

The [paired example](replications.md) includes a complete CLI workflow.
Use a new destination whose parent directory already exists.

```sh
praxic table export runs/cold runs/observations --columns examples/replications-columns.json
praxic table check runs/cold runs/observations --columns examples/replications-columns.json
```

```python
from pathlib import Path
from praxic import check_table, export_table

Path("tables").mkdir(exist_ok=True)

columns = {
    "case": "case",
    "method": "method",
    "panels": "panels",
    "evaluations": "evaluations",
    "absolute_error": "absolute_error",
}
result = export_table("runs/integrals", "tables/integrals", columns=columns)
print(result["status"], result["table_sha256"])

check = check_table("runs/integrals", "tables/integrals", columns=columns)
print(check["status"])   # verified
```

With the [quadrature example](../examples/quadrature.py), the resulting
`tables/integrals/table.csv` can be reviewed directly:

```python
from praxic import review_protocol

review_protocol("tables/integrals/table.csv", "examples/quadrature-review.json")
```

It gives the same pairs as reviewing the run itself.

## Column declarations

`columns` maps each CSV column name to a source, in column order. It can be
a Python dict or a JSON object read from a file:

```json
{
  "case": "case",
  "error": {"output": ["metrics", "l2"]},
  "mesh": {"artifact": "mesh"},
  "solve_s": {"stage": "solve", "group": null, "metric": "time_s"}
}
```

| Source | Meaning |
| --- | --- |
| `"key"` | Short form of `{"output": ["key"]}`. |
| `{"output": "key"}` or `{"output": ["a", "b"]}` | A named branch output, or a value nested in output mappings. The value must be a string, a boolean, an integer or a finite float. |
| `{"artifact": "key"}` or `{"artifact": ["a", "b"]}` | The content ID of an artifact returned as a branch output. The file itself is not read. |
| `{"stage": "name"}` | A stage timing from the branch's stage calls. Optional `"group"` and `"metric"`, see below. |

Rules:

- Column names are nonempty strings without control characters or a byte
  order mark. JSON object keys must be unique; load a `--columns` file with
  a JSON parser that rejects duplicate keys rather than keeping the last
  one.
- Each declaration object has exactly one of `output`, `artifact` or
  `stage`. `group` and `metric` are only allowed with `stage`. Unknown
  fields are rejected.
- Path elements are nonempty strings. Keys are used exactly as saved,
  including keys starting with `$` inside saved mappings.
- `stage` matches the stage name exactly. Without `group` it considers every
  call of that stage in the branch. `"group": null` selects calls outside any
  `run.stage_group(...)`, and `"group": "name"` selects that group. The
  selection must match exactly one call per branch.
- `metric` is `time_s` (default, the stage's own reported `info["time"]`
  median) or `wall_time_s` (median process wall time).

An invalid declaration raises `ValueError`. The normalized declaration (the
long form of every column) is stored in `provenance.json`, and
`declaration_sha256` is the SHA-256 of its canonical JSON (sorted keys, no
whitespace, UTF-8).

## What is admitted

The report must be a complete, successful saved run of format version 2,
checked with the same validation that `compare_runs` and `review_methods`
use: `saved_run` true, `dry_run` false, no `selection`, `branch_limit` or
`max_branches`, a `branch_count` that matches the branches, unique branch
indices from 0 to `branch_count - 1`, no failed or stopped branch, and no
dry-run stage call. The JSON must be strict: duplicate keys, `NaN`,
`Infinity` and numbers that overflow are rejected.

Every declared cell must exist in every branch. A missing key, `null`, a
non-finite float, a list, a mapping, a tuple, a record or an artifact in an
`output` column, or a non-artifact in an `artifact` column makes the export
incomplete. There are no defaults and no empty cells.

A timing is admitted only when the selected call was demonstrably measured
by this run:

- its status is `MISS` and its `cached`, `reused` and `dry_run` flags are all
  false. `HIT` (served from the cache, so it times earlier work), `REUSED`
  and `WOULD_RUN` are refused;
- it has a recorded repeat policy and a wall time summary, and every recorded
  summary agrees with its own samples;
- the exported value is finite and nonnegative and equals both the execution
  record's headline value and the median of its summary;
- it has a measurement identity: its `measurement_id` or, for older reports
  without one, its request key and recorded samples;
- no other call in the report claims the same measurement, except cache hits
  and reuses of it. A measurement that appears as fresh twice, for example a
  cache hit edited to look like a miss or a copied stage record, is refused
  as duplicate evidence. The same rules as
  [`audit_measurements`](measurements.md) decide what counts as fresh.

## Output

The destination is a new directory with exactly two files.

`table.csv` is UTF-8 without a byte order mark, comma separated, with
`\r\n` line endings and minimal quoting (Python's `csv` defaults). The first
line holds the column names, then one row per branch in branch index order.
Cells are written as:

| Value | Cell |
| --- | --- |
| string | the string itself |
| integer | decimal digits |
| float | Python `repr`, which reads back to the same float |
| boolean | `true` or `false` |
| artifact | its 64-digit content ID |
| timing | the number in seconds, as for integers and floats |

This is the format `review_methods` and `review_protocol` read. As with
any CSV, the cell text loses the JSON type: a string output `"7"` and an
integer output `7` give the same cell. `provenance.json` keeps the type.

`provenance.json`:

```json
{
  "format": "praxic-table-provenance",
  "version": 1,
  "transformation": {
    "name": "praxic.tables.export_table",
    "version": 1,
    "columns": [
      {"name": "case", "source": {"output": ["case"]}},
      {"name": "mesh", "source": {"artifact": ["mesh"]}},
      {"name": "solve_s", "source": {"stage": "solve", "group": null, "metric": "time_s"}}
    ],
    "declaration_sha256": "<64 hex digits>"
  },
  "source": {"file": "report.json", "sha256": "<64 hex digits>", "format_version": 2, "branch_count": 2},
  "table": {
    "file": "table.csv", "sha256": "<64 hex digits>", "encoding": "utf-8",
    "line_terminator": "\r\n", "header_rows": 1, "rows": 2,
    "columns": ["case", "mesh", "solve_s"]
  },
  "rows": [
    {
      "row": 0, "branch": 0, "choices": {"case": "a"},
      "cells": [
        {"column": "case", "kind": "output", "type": "str", "value": "a"},
        {"column": "mesh", "kind": "artifact", "content_id": "<64 hex digits>",
         "stage": "mesh", "name": "out", "request_key": "<64 hex digits>"},
        {"column": "solve_s", "kind": "timing", "step": 1, "stage": "solve", "group": null,
         "metric": "time_s", "value": 0.42, "status": "MISS", "cache_mode": "use",
         "request_key": "<64 hex digits>", "measurement_id": "<32 hex digits>",
         "repeats": 3, "warmup": 1, "samples": 3}
      ]
    }
  ]
}
```

- `transformation` names the exporter and its version. The version changes
  whenever the same report and declaration could produce different bytes.
- `source.sha256` and `table.sha256` are SHA-256 digests of the exact bytes
  read and written. `source.file` is always `report.json`; no path is
  stored, so the table and the run can be moved.
- `rows[i]` describes data row `i` (not counting the header): the branch
  index and choice labels it came from, and one entry per cell, in column
  order.
- `output` cells give the JSON `type` (`str`, `int`, `float`, `bool`) and
  `value`. `artifact` cells give the content ID with the producing stage,
  output name and request key as recorded in the descriptor (`null` when
  absent). `timing` cells give the stage call's position in the branch
  (`step`), its status, cache mode, request key, `measurement_id` (`null`
  in older reports), repeats, warmup and number of samples.

## Results

`export_table(run, destination, *, columns)`:

- `run` is a saved run directory or its `report.json`.
- `destination` must not exist (not even as an empty directory or a dangling
  link), its parent must be an existing directory, and it must lie outside
  the run directory. Parent directories are not created.

It returns:

```json
{"format": "praxic-table-export", "version": 1, "status": "exported",
 "issues": [], "destination": "tables/integrals", "source_sha256": "...",
 "table_sha256": "...", "provenance_sha256": "...", "declaration_sha256": "...",
 "rows": 16, "columns": ["case", "method", "panels", "evaluations", "absolute_error"]}
```

| Status | Suggested CLI exit | Meaning |
| --- | --- | --- |
| `exported` | 0 | Both files were published. |
| `incomplete` | 3 | The report or a declared value was refused. `issues` lists every problem found. Nothing was written and `destination`, `table_sha256`, `provenance_sha256` and `rows` are `null`. |

An invalid declaration or destination raises `ValueError`, an existing
destination `FileExistsError`, an unreadable report `OSError` and a
non-path argument `TypeError`. A CLI should report these as usage errors
(exit 2).

Publishing is all or nothing. The exporter claims the name with an empty
directory, writes and syncs both files in a hidden sibling directory, then
renames it over the empty claim. If anything fails, it removes only the
files and empty directories it created. It never deletes recursively and
never replaces a directory that gained other files in the meantime.

`check_table(run, destination, *, columns=None)` reads the report,
`table.csv` and `provenance.json`, and writes nothing. It takes the
declaration recorded in `provenance.json`, rederives the table and the
provenance from the report bytes, and compares:

- the SHA-256 of `report.json` and `table.csv` with the recorded digests;
- the recorded declaration with its `declaration_sha256`, and with
  `columns` when you pass the declaration you expect;
- the rederived CSV bytes with `table.csv`;
- every field of the rederived provenance with `provenance.json`, including
  each row's branch, choices and cell evidence.

```json
{"format": "praxic-table-check", "version": 1, "status": "mismatch",
 "mismatches": ["table.csv SHA-256 differs from the provenance claim",
                "table.csv differs from the table rederived from the run"],
 "issues": [], "source_sha256": "...", "table_sha256": "...", "provenance_sha256": "...",
 "claimed": {"source_sha256": "...", "table_sha256": "...", "declaration_sha256": "..."},
 "declaration_sha256": "...", "rows": 2}
```

| Status | Suggested CLI exit | Meaning |
| --- | --- | --- |
| `verified` | 0 | Every digest, the table bytes and every provenance field match what the run and the recorded declaration produce. |
| `mismatch` | 1 | At least one comparison could be made and failed. `mismatches` says which. `issues` may also list why parts could not be rederived, for example when the changed report now has a failed branch. |
| `incomplete` | 3 | Nothing contradicts the claims, but something could not be read or rederived: a missing file, a malformed or unsupported `provenance.json` (other format, version, transformation or unknown fields), or a report the exporter would now refuse. |

Only a `columns` argument that is not a valid declaration raises
(`ValueError`); file problems are reported as `incomplete`. Provenance
differences are listed by JSON path, up to 20 of them.

## Identity and its limits

- **Digests are not signatures.** SHA-256 shows that bytes are unchanged
  relative to a digest you trust. `check_table` compares the files against
  the digests recorded next to them, so it detects accidental and partial
  edits. Someone who replaces the report, the table and the provenance
  together, or edits the report and exports again, produces a set that
  verifies. There is no authentication. To rely on a table, record
  `source_sha256`, `table_sha256` or `provenance_sha256` somewhere the
  other party cannot change, such as a signed commit or a published
  release, and compare against that.
- **The report is trusted as written.** Branch outputs, flags, measurement
  IDs and content IDs are taken from `report.json`. A report edited so that
  it stays internally consistent cannot be told apart from a real one.
  Removing the last branch and lowering `branch_count` is one example;
  only the source digest reveals it.
- **Content IDs are recorded, not recomputed.** An artifact column repeats
  the BLAKE3 content ID stored in the report. The artifact file may be
  missing or different; use the cache or bundle tools to check files.
- **Measurement IDs are random labels.** They let a report show that two
  records describe the same execution. They do not prove when, where or
  whether the stage ran. A cache hit from another run edited into a fresh
  miss is only detectable across reports, with
  [`audit_measurements`](measurements.md).
- **Freshness covers the declared call only.** A fresh timing says this run
  launched that stage call. It says nothing about earlier stages that came
  from the cache, host load or other runs.
- **CSV cells are text.** Spreadsheet programs may interpret cells that
  start with `=`, `+`, `-` or `@` as formulas, and may change numbers or
  identifiers such as `01`. Read the table with a CSV parser.
