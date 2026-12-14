# Browse a workspace

`praxic-studio --workspace DIR` opens the local web workspace. You can
also run `praxic studio DIR` and select **Workspace**. Search by name,
document type or path. **Scan details** shows skipped files, limits and
warnings. Change the maximum depth or file count there to expand the
scan. **Refresh** scans the same folder again.

Selecting a row shows counts from that scan. **View JSON** opens plain
text, limited to 131,072 characters. Studio rechecks the digest of the
document before opening it. Keep the tree stable while working. A check
cannot freeze a document while its editor reads referenced files.

- Choose **Open** on a workflow, module, study, queue or saved run to
  visit the corresponding view. Return to **Workspace** for the full tree.
  Launching a job is a separate action for trusted code.
- Select a figure, table or citation and choose **Show source run** to find
  an indexed report with the recorded SHA-256. A figure can also locate
  its source table. These links survive a move or rename.

## Share a workflow or restore a copy

Select a workflow, choose **Share project** and optionally include
settings, a review protocol or a preset from the scan. Raw inputs stay out
unless you check **Include raw inputs**. Review the file inventory and hashes
before creating a new local archive. No files are sent over the network.

Choose **Restore project** and enter an archive path relative to the
workspace. Inspect its inventory and supply local paths for omitted inputs.
Studio verifies the archive and input hashes before creating a new directory.
A matching hash does not authenticate the publisher. Review the code before
running it. See [project handoffs](project-handoff.md) for the CLI.

## Follow a change to the affected notes

Select a workflow, a saved snapshot or a run recorded with
`--record-impact`, then choose **Check changes**. The workflow and
snapshot must both be in this scan. Verify the pair, particularly if
the folder holds multiple projects. **Compare** reads the current
workflow's declared files and checks them against the snapshot.
It starts no jobs. See the [worked example](impact.md#find-the-results-and-claims-to-review).

Choose a review target to locate its document in the workspace.
A suggestion to review a claim does not determine its validity.
**Changes and warnings** lists unmatched sources, possible matches by
path and incomplete notebooks.

## Check a result

With the matching sources in the scan, choose **Check figure**, **Check
table** or **Check citation**. The browser reads the indexed documents again.
For an export it reads only the adjacent `table.csv` or `figure.svg` files
(up to 16 MiB each). If a document has changed, refresh the workspace.
A missing link can mean the source changed, was excluded by a limit, or
is outside this folder. The check names the exact sources used.

After a successful figure check, Studio draws the verified positions and
axis ticks from the provenance. It never embeds the project's SVG. Click
a point again to cycle overlapping branches, or focus the chart and use
arrow keys. Press Enter to open the selected source branch.

You can also select a branch number beside a figure point,
table row or citation to inspect the saved source branch. **Inspect verified
values** shows the recorded cells, point coordinates or citation details.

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
