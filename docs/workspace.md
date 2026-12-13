# Browse a workspace

```sh
praxic workspace list examples
praxic workspace list examples --kind workflow --json
```

The Linux/WSL scanner reads local UTF-8 JSON files with a case-insensitive
`.json` suffix, including custom filenames. It never follows document
references, imports project code, probes dependencies, creates caches or
runs jobs. A match is a discovery hint. Use the relevant Praxic command to
validate the document before relying on it.

```python
from praxic.workspace import scan_workspace

index = scan_workspace("examples", max_files=1000, max_depth=8)
for item in index["items"]:
    print(item["path"], item["title"], item["summary"])
for issue in index["diagnostics"]:
    print(issue["path"], issue["message"])
```

## Result

The Python dictionary and CLI JSON have the same fields. The CLI applies
`--kind` only to `items`, so diagnostics and scan totals cover the whole tree.

* `items` is sorted by `path`, a slash-separated relative path to the specific
  JSON file. Each item also has a `kind`, a plain-text `title` of at most 96
  characters, and a `summary` mapping fixed names to integer counts. Titles
  come from selected name or title fields, the file stem or the directory
  containing a conventional filename. Treat all paths and titles as untrusted
  text and escape them when rendering HTML.
* `scanned` counts attempted JSON candidates, including unrelated, malformed
  and oversized files. Valid unrelated JSON is ignored. Machine settings are
  excluded. Studies and queues lack a unique marker, so recognition depends
  on their field structure. An empty study with the same version, title and
  entries fields as another application is indistinguishable.
* `diagnostics` holds up to 256 objects with `path`, `code` and `message`.
  A dot denotes the root. `diagnostics_omitted` counts subsequent warnings.
  Codes include `invalid_json`, `invalid_document`, `unreadable`, `changed`,
  `unsafe_name` and the limit names below. No parser excerpts are returned.
* `truncated` indicates that a resource limit prevented complete scanning
  or warning output. Other file errors also warrant checking diagnostics.
  Invalid limits and unreadable or linked roots raise `ValueError`.
* `limits` records `max_files` (1 to 20,000), `max_depth` (0 to 32, root
  files at zero), `file_bytes` (2 MiB), `total_bytes` (32 MiB),
  `directory_entries` (4,096) and `total_entries` (20,000).

| Kind | Summary keys |
| --- | --- |
| workflow, impact-snapshot | nodes, inputs, sweeps, metrics, artifacts |
| module | inputs, outputs, settings, metrics |
| module-lock | modules |
| config | settings |
| run | branches, errors |
| study | entries |
| citation | choices, output_depth |
| conformance, review-protocol | cases |
| preset | metrics, settings, match |
| verification-protocol, verification-evidence | checks |
| queue-plan | jobs |
| queue-status | jobs, events |
| table-provenance | rows, columns |

## Traversal

The scanner visits names in sorted depth-first order. Directory budgets
count every entry, including skipped names. A directory wider than the
limit is skipped in full so filesystem enumeration order cannot affect the
result. An oversized file or a directory beyond the depth limit is skipped.
Exhausting the total entry, file or byte budget stops traversal. Scan a
smaller subtree to narrow the search.

Hidden entries, links (including multiply linked files), special files,
common repository metadata, virtual environments, dependency and build
trees, caches and artifact directories such as `objects` and `artifacts`
are skipped. Names containing nonprintable characters, angle brackets or
backslashes are omitted with a warning. A scan is a point-in-time aid to
browsing. Files can change before they are opened again.
