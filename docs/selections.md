# Select many readings at once

A **selection** reads one or more integers from a single source in one
request. Each reading becomes an ordinary Result with its own immutable ID.
A proof, a Lean export or a reviewer can cite any one reading. The group
record lists the members under display names, in a fixed order, with the
coverage that was checked.

Use the [project client](core.md) or `praxic --root project select ID --spec spec.json`.
The specification holds `fields` and optional `case`, `csv` and `expected_sha256`.
A trusted digest rejects an unexpected version before publishing any readings.

```python
from praxic_evidence import client as px

p = px.open("project")
source = p.capture("metrics.json", scope="batch")
fields = {"t": px.decimal("/time", unit="ms", scale=1000)}
print(p.preview_selection(source, fields=fields).readings)
selected = p.select(source, fields=fields)
print(selected["t"].value, selected["t"].legend())
checked = p.get(selected.id)
```

The same `fields` in a CLI specification can be written as follows.

```json
{"fields":{"t":{"read":"pointer","pointer":"/time","unit":"ms","scale":1000}}}
```

The lower-level functions in `praxic_evidence.selection` take a `Science`
instance or a read view and immutable IDs.

| Function | Effect |
|---|---|
| `select(science, source, *, fields, case=None, csv=None)` | Check every reading and commit all Results with the group |
| `preview(view, source, *, fields, case=None, csv=None)` | Compute the same readings and coverage without writing |
| `load(view, selection)` | Recompute every member from the stored bytes and return the group |
| `legend(view, result)` | Describe one reading from saved records only, without reading a blob |
| `decimal(pointer, *, unit, scale=1, rounding="exact", metric=None, case=None)` | Field reading an exact decimal at a JSON Pointer |
| `column(name, *, unit, scale=1, rounding="exact", metric=None)` | Field reading an exact decimal from one CSV column, once per selected row |
| `metric(name, *, case=None)` | Field reading an integer workflow manifest metric |

`view` can be a `Store` or a `graph.View`. A failure raises `store.Error`.
Selection failures use the subclass `SelectionError`. Its `details` lists
every known cause, capped at 1000 entries per list.

## Sources and readers

| Source | Reader | Each member is identical to |
|---|---|---|
| File Result holding JSON | `decimal()` | `Science.measure(file, ...)` |
| Experiment (workflow manifest) | `metric()` | `Science.result(experiment, case, metric)` |
| File Result holding CSV, with `csv=` | `column()` | A keyed CSV Result, described below |

All fields of one selection use the same reader. `decimal()` takes
`metric` from the pointer when omitted. Its `case` falls back to the
selection's `case` and then to the file Result ID, as `Science.measure`
does. `metric()` requires a case from the field or the selection.

Integer value $v$ comes from the recorded decimal $d$ and the integer scale
$s$ as $v = d \cdot s$. With `rounding="exact"` a nonzero remainder is an
error. `floor` and `ceil` round toward $-\infty$ and $+\infty$ and are
recorded with the reading. Decimal text accepts `-12`, `0.5` and `3.7e-11`,
but not `+1`, `.5`, `1.`, spaces, `NaN` or `Infinity`.

## Display names never change a reading

Field names match `[A-Za-z_][A-Za-z0-9_]*`. They appear only in the group
record. Selecting the same readings under other names, or in another order,
reuses the same Result IDs and publishes a different group. Two names that
would select the same reading are refused.

A CSV member's name is the field name followed by its key, written as a
JSON array in key column order, for example `time["A",0]`.

## Keyed CSV

A CSV selection reads one value per selected row and field. The table
description is a JSON object.

```json
{
  "keys": [{"column": "sample", "type": "string"},
           {"column": "trial", "type": "integer"}],
  "roster": {"file": "<ID of a separate CSV listing sample and trial>"},
  "order": ["sample", "trial"],
  "group": ["sample"]
}
```

See the [certification example](../examples/science/certification.md) for
an ordered product of trial keys and a JSON roster.

Only `keys` is required.

| Entry | Meaning |
|---|---|
| `delimiter` | One of `,` `;` tab or `\|`. Default `,` |
| `keys` | 1 to 16 columns identifying a row. Types are `string` or `integer` |
| `filters` | Keep rows whose key column equals a listed value. Key columns only |
| `require` | Every kept row must have a listed value. Any column |
| `roster` | The expected keys, from a separate file Result in the same scope |
| `order` | Sort keys by listed values or, for a bare column name, ascending |
| `group` | Key columns that collect members into ordered lists |

For example, to keep just trials 2 and 4 for sample A, use this table
description as `csv`. The two filters must both match.

```json
{
  "keys": [{"column": "sample", "type": "string"},
           {"column": "trial", "type": "integer"}],
  "filters": [{"column": "sample", "in": ["A"]},
              {"column": "trial", "in": [2, 4]}]
}
```

See the [runnable CSV example](bindings.md#run-two-stages-and-check-a-reading-offline)
for the corresponding field and member lookup.

### Parsing

The file must be strict UTF-8. A leading byte order mark is ignored. The
first row is the header. Column names must be nonempty and distinct. Every
row must have as many cells as the header. Cells may be quoted with `"`,
with `""` inside a quoted cell. A malformed quote is an error. Nothing is
trimmed. Parsing is independent of Python's process-wide CSV field limit.
Praxic verifies the digest while copying each CSV into a private temporary
file. Allow scratch space for the larger of the table and CSV roster.
Parsing skips unrelated field contents while checking syntax and row
width. It retains the keys and requested cells of selected rows. Individual
keys and requested cells can still be large.

The old one-million-row input ceiling is gone. A selection
can produce at most 10,000 readings across all fields. A filter or product
list can contain up to 4,096 values. Praxic checks the number of readings
while scanning and refuses rosters that would expand past 10,000 keys
before generating any combinations. A complete roster needs at least one
reading per key.

An `integer` key is `0` or an optional `-` followed by digits without a
leading zero, up to 4,300 digits as in a record. A `string` key is nonempty text without surrounding spaces.
Filter values are typed the same way, so `16` and `"16"` differ. Filter
columns are typed on every row, so a malformed key cannot hide a row. The
remaining key columns are typed on kept rows only.

A selection is refused, before anything is written, when

- a key is invalid (`invalid_key`, with row, column and text),
- two kept rows share a key (`duplicate_key`, with the key and both rows),
- a kept row breaks a requirement (`requirement_failed`),
- a filter value matches no row (`unmatched_filter`, which catches a typo),
- a cell to read is empty (`missing_value`) or not an exact decimal,
- a named column is absent (`missing_column`),
- no row is kept (`empty_selection`).

Rows removed by a filter cannot collide with kept rows.

### Coverage

Without a roster the selection says `"status": "unknown"`. The CSV only
shows which rows exist. It cannot show which rows should exist.

A roster declares the expected keys. Store it as its own file Result, for
example a case inventory written before the measurements. It must differ
from the table and share its scope. The selection is refused unless the kept
keys equal the roster keys exactly. `incomplete_coverage` reports the
counts and samples up to 1,000 missing keys and 1,000 extra keys with
their rows. A repeated roster key is `duplicate_roster_key`.

A roster cannot be the table itself. `roster_not_independent` refuses a
roster that is the same file Result, interprets the same occurrence (a
relabel, a reinterpretation or a cache hit of the same output), or has the
same bytes (for example the table captured a second time). `details.shared`
lists which of `file`, `occurrence` and `bytes` matched. Review applies the
same check when it rechecks each reading, so a group recorded without it is
unusable and fails `load`, while `legend` still describes it. The check
cannot show that a differently encoded inventory was prepared independently.

Every CSV Result cites the roster file as a parent. When the roster is
withdrawn, review treats each reading that depends on its coverage as
unavailable, and `impact(roster)` lists them. Any argument using such a
reading therefore depends on the coverage claim explicitly.

A roster is either CSV or JSON.

- A **CSV roster** without a `pointer` names columns in its header. Key columns are
  typed as in the table. Other columns may be used in roster filters as text.
  `delimiter` defaults to `,`.
- A **JSON roster** uses a `pointer` to select a list. Each item is
  an object, or an array whose positions are named by `columns` (`null`
  skips a position). Key values must already have the declared JSON type.
  The document may not contain duplicate keys or non-standard constants.

`product` adds key columns the roster rows do not list. Each entry gives
literal `values` or, for a JSON roster, a `pointer` to a list. Every row
kept by the roster filters is expanded with all combinations, the first
product entry outermost. Together the roster columns and products must
supply each key column exactly once.

### Order and groups

Members follow the roster order, or the file order without a roster. Each
`order` entry then sorts stably by its listed values, or ascending for a
bare column name. Within each key the fields keep the order given.

A `group` collects the members that share the listed key columns. Groups
appear in member order. Each group maps every field name to its member
names in order, so `[t0, t1, t2]` is a triple of trials. Groups are
descriptive. They do not establish coverage.

## Only current sources yield new readings

`select` and `preview` review the source and, when declared, the roster
before computing readings. Both must be usable in a review of the current
inventory. Otherwise both refuse with the same cause and `select` writes
nothing.

| Code | Cause |
|---|---|
| `occurrence_discredited` | The occurrence behind the file, or one it was computed from, is discredited |
| `interpretation_withdrawn` | Another interpretation of the occurrence in the same scope was withdrawn |
| `source_withdrawn` | The file Result or experiment itself was retracted or superseded |
| `source_unavailable` | It is disputed, blocked by external evidence or depends on an unavailable record |

A gap in publication order or an unreadable record encountered while
checking the source causes `corrupt` (exit 5). Unrelated records are
checked during full verification. Comparison tables
check the inputs of the actual producer and the selected node’s outputs,
including cache hits. Poisson tables check each metrics file and solver
metadata file. Discrediting any of these acquisitions blocks new readings.

For a source or roster refusal, the code identifies the review issue.
`details` holds `role` (`source` or `roster`), `id`, `status`, `code` and,
where they apply, the withdrawing `changes` or the `unavailable` and
`external` dependencies.

A later decision never hides history. `load` and `legend` work on groups
selected before the decision, and review reports their readings as
unavailable. When `preview` receives a plain `graph.View`, it refuses with
`snapshot_mismatch` if the store has changed since that view was opened.
The project client passes its pinned evidence view directly.

## Records

### Group

The group has kind `science_selection`.

It retains the original `source`, `scope`, `spec`, `members`, `order` and
`coverage`. Iterate `order` to look up IDs by alias in `members`.
`p.lean.aliases(selected)` translates keyed members to Lean identifiers and
preserves the ordered group keys.

`spec` is stored in normalized form, with every optional entry filled in.
`slots` and `groups` appear only for CSV selections. Coverage is one of

- `{"basis": "fields", "status": "complete", "expected": n}` for named fields,
- `{"basis": "none", "status": "unknown", "slots": n}` for CSV without a roster,
- `{"basis": "roster", "status": "complete", ...}` for CSV with a roster.

The parents are the source, every member and the roster, if any.

### Keyed CSV Result

Each member records the file ID, digest, scope, case, metric, integer value,
unit, scale, rounding, extractor `keyed-csv/v1`, column, typed key, row,
table selection and coverage status.

`row` counts data rows from 1, after the header. `table` holds the parts
of the description that decide which row is read and whether coverage holds.
Order and grouping are left out, so they cannot change a reading's
identity. The parents are the file and, when declared, the roster file.

`metric` defaults to the column name. Like a unit, it is part of the
reading, unlike the field name.

For a received project, use [pinned verification](core.md#verify-empirical-evidence-offline)
to check the inventory, archived evidence and decisions for the entire group.

## What is checked on every read

`select` and `preview` parse each source once and refuse the whole request
if any reading fails. If another writer commits during preparation,
`select` rechecks the source and roster in the write transaction. The new
members and group become visible together. An interruption before commit
leaves all previously published readings intact.

`load` normalizes the stored specification again, recomputes every member
from the source bytes, and requires each member record, the order, the
slots, the groups, the coverage and the parents to match. A group that
omits or exchanges a member is refused with `selection_mismatch` or
`result_mismatch`.

Review (`Science.status`, `trace`, `catalog` and proof checks) rechecks a
keyed CSV Result on its own. It reparses the table, including the roster
comparison, and compares the complete record. One review view caches up
to four table and column combinations. Rechecking many readings from one
column can use a single scan. A different column can require a new scan.
Pointer and manifest members are rechecked by the existing Result checks.

`legend` reads only records. It returns the ID, value, scope, case, metric,
unit, scale, rounding and extractor, and the source file or experiment,
its occurrence, its digest, any run, node and output, and the locator. That
is the pointer, the CSV column, key and row, or the manifest index. Missing
fields are listed under `unrecorded`. Use `load` or `status` for a fresh check.

The occurrence is the acquisition that `provenance` names. For a cache hit it
is the original captured or imported artifact, with its `origin`, `blob`,
`execution`, `path` and `stream`. The artifact the cache hit republished is
listed under `reused` with its artifact ID, the original producer’s execution
ID and the cache hit ID. A cache hit has no execution of its own. An experiment built from a
measurement table has `occurrence: null`, `derivation: "measurement_table"`,
the `table` ID and its `runs`. The table is derived from those runs and is
not itself an acquisition, so `occurrence` is not listed as unrecorded.
