# Browse a workspace

`praxic-studio --workspace DIR` opens a folder of projects, queues, notebooks
and saved results in the dark desktop browser. In Settings, choose
**Workflows → Browse workspace** or press Ctrl+Shift+O. Use Ctrl+F to search
names, document types and paths, Ctrl+O to change folders and F5 to rescan.
**Scan details** shows limits, skipped files and warnings.

Selecting a row only shows counts from that scan. **View JSON** opens the
selected file as plain text, limited to 131,072 characters. The browser
refuses changed or linked files when reopening them. The live queue monitor
can open the latest status if the queue fingerprint still matches. Refresh
to see a new revision of any other document. Keep the tree stable while working. The check cannot freeze files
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
  locate its source table. These links survive a move or rename.

## Follow a change to the affected notes

Select a workflow, a saved snapshot or a run recorded with
`--record-impact`, then choose **Check changes**. The workflow and
snapshot must both be in this scan. Verify the pair, particularly if
the folder holds multiple projects. **Compare** reads the current
workflow's declared files and checks them against the snapshot.
It starts no jobs. See the [worked example](impact.md#find-the-results-and-claims-to-review).

Select a review row and choose **Open selected** to check an export,
inspect a run or jump to the exact note. A suggestion to review a claim
does not determine its validity. Read **View warnings** for unmatched
sources, possible matches by path and incomplete notebooks. After hitting
the JSON file limit, use **Scan details** to expand the scan for this
folder. Refresh keeps the larger limit until you change folders.

## Check a result

With the matching sources in the scan, choose **Check figure**, **Check
table** or **Check citation**. The browser reads the indexed documents again.
For an export it reads only the adjacent `table.csv` or `figure.svg` files
(up to 16 MiB each). If a document has changed, refresh the workspace.
A missing link can mean the source changed, was excluded by a limit, or
is outside this folder. The check names the exact sources used.

A figure appears only if it matches the output rederived from the report
and table. Use the arrow keys to select a point, or click repeatedly to
cycle overlapping points. In a table, select a cell to see the recorded
value. **Open branch** shows the original row in the saved `report.json`.
A renamed column still leads to the corresponding output. Citations show
the source coverage, including selections and limits.

These checks verify the recorded transformation or citation. They do not
read referenced artifacts, execute modules or assess scientific validity.
See [figure checks](figures.md), [table checks](tables.md) and
[citation checks](citations.md) for the corresponding CLI operations.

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
  Stable runs and workflow snapshots can include `snapshot_id`.
  A partial study has `scope` set to `excerpt`. Older studies may have no
  scope information. These claims come from the document and are unchecked. Titles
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
* `skipped_count` counts excluded folders, links and special JSON files.
  `skipped` lists the first 64 paths and reasons. Hidden entries are ignored.
* `truncated` indicates that a resource limit prevented complete scanning
  or warning output. Other file errors also warrant checking diagnostics.
  Invalid limits and unreadable roots raise `ValueError`.
* `limits` records `max_files` (1 to 20,000), `max_depth` (0 to 32, root
  files at zero), `file_bytes` (2 MiB), `total_bytes` (32 MiB),
  `directory_entries` (4,096), `total_entries` (20,000),
  `directory_names` (65,536) and `total_names` (250,000).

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

The selected root can be a symbolic link. Studio resolves it once and keeps
that physical path until you choose another folder. A scan never descends
through links within the workspace. Multiply linked JSON files and special
files are also skipped.

The scanner visits candidates in sorted depth-first order. The entry
budgets cover directories, links and JSON candidates. The separate name
budgets bound enumeration of every name, including unrelated data files.
If a directory exceeds a local budget the scanner skips that directory
and continues with its siblings. Reaching a total budget stops traversal.
Use **Scan details** to check omissions or open a smaller subtree.

The scanner ignores hidden entries, virtual environments, caches, dependency
trees, build directories and object stores. An `env` folder with no
`pyvenv.cfg` and ordinary `artifacts` and `target` folders are searchable.
Names containing nonprintable characters, angle brackets or backslashes are
omitted with a warning. A scan describes what the scanner read at the time.
Files can change before they are opened again.
