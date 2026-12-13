# Browse a workspace

`praxic-studio --workspace DIR` opens a folder of projects, queues, notebooks
and saved results in the dark desktop browser. In Settings, choose
**Workflows → Browse workspace** or press Ctrl+Shift+O. Use Ctrl+F to search
names, document types and paths, Ctrl+O to change folders and F5 to rescan.
**Scan details** shows limits, skipped files and warnings.

Selecting a row only shows counts from that scan. **View JSON** opens the
selected file as plain text, limited to 131,072 characters. The browser
refuses changed or linked files when reopening them. Refresh to see a new
revision. Keep the tree stable while working. The check cannot freeze files
while an editor loads them or follows references.

- Open workflows, modules, project settings, studies and queue plans in their
  usual editors. A queue's `status.json` opens its monitor. A saved run's
  `report.json` opens its result table. Editing a workflow can read its
  referenced files. Launching a job is a separate action for trusted code.
- Select a workflow and choose **New queue from workflow**. Pick a new plan
  filename, usually next to the workflow. Review each job and its resources
  in the [queue editor](queue-studio.md), then save. Creating the draft
  writes no plan and starts no work.
- Select a figure, table or citation and choose **Show source run** to find
  the first indexed report with the recorded SHA-256. A figure can also
  locate its source table. These links survive a move or rename. Use
  [figure checks](figures.md), [table checks](tables.md) or
  [citation checks](citations.md) to verify the evidence itself.

## Headless listing

```sh
praxic workspace list examples
praxic workspace list examples --kind workflow --json
praxic workspace list examples --max-depth 3 --max-files 100
```

The Linux/WSL scanner reads local UTF-8 JSON files with a case-insensitive
`.json` suffix, including custom filenames. It never follows document
references, imports project code, probes dependencies, creates caches or
runs jobs. A match is a discovery hint. Use the relevant Praxic command to
validate the document before relying on it.

```python
from praxic import scan_workspace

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
  characters, a `sha256` digest of the bytes read and a `summary` mapping
  fixed names to integer counts. Citations, figure and table manifests can
  include `report_sha256`. Figures can also include `table_provenance_sha256`.
  These claims come from the document and are unchecked. Titles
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
| figure-provenance | points, series |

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
