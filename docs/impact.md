# Check a workflow before rerunning

Save a baseline while the original workflow and its files are still available.

```sh
praxic impact snapshot examples/modules --out before.json
praxic impact check examples/modules before.json
praxic impact check examples/modules before.json --json
```

Both commands accept a directory containing `workflow.json` or the workflow file itself.
Snapshot creation requires a new file. With `--json` it also prints the snapshot.
A successful check exits 0 even when it finds changes. Errors exit 2.

For example, editing the reference data in `data/clean.csv` can affect `score`,
its `errors` artifact and both selected metrics. The smoothed series is independent
of that input. Editing `smooth/series.py` instead can affect both nodes.

```python
from praxic.impact import compare_workflow, snapshot_workflow

baseline = snapshot_workflow("examples/modules")
# After edits, supply the mapping or a path to its saved JSON.
report = compare_workflow("examples/modules", baseline)
print(report["direct"], report["downstream"], report["affected"])
```

This is potential impact only. The check cannot predict cache hits, misses or
numerical differences. It validates v1 declarations, checks Python syntax and
reads declared files without importing researcher code, opening the cache or
contacting services. Only the optional workspace scan walks directories. Undeclared dependencies, installed
packages and runtime conditions are outside its scope. Keep files stable while
taking a snapshot. Moving the project or copying identical inputs preserves identity.

## Snapshot JSON version 1

The top-level object contains exactly these fields.

| Field | Contents |
| --- | --- |
| `praxic_impact_snapshot` | Integer 1 |
| `id` | SHA-256 of the object without this field |
| `branches` | Product of sweep lengths |
| `inputs` | External name to object with `type` and file `sha256` |
| `sweep_order` | Axis names in declaration order. Reordering can change which branches a capped run visits |
| `sweeps` | Axis name to object with `count` and ordered choice array `sha256` |
| `labels` | Label name to value digest |
| `nodes` | Node name to the record described below |
| `edges` | Array of objects with `from`, `to`, `type` and `accepts`, ordered by destination and then binding order |
| `artifacts`, `metrics` | Selected alias to `node.key` |
| `comparison` | Optional SHA-256 of the paired comparison declaration, present only for paired workflows |

Node records contain the manifest byte digest (`manifest`), calculation declaration
digest (`contract`), entry digest (`entry`) and ordered helper digest list (`code`).
Each code identity hashes the JSON pair of module-relative name and file digest.
The contract covers module name, version, runtime, requirements and explicit Python pins when declared,
port and setting declarations without descriptions, and whether metrics require an
info file. Formatting, prose, metric labels and scheduling edits can change the
manifest without marking calculations.

Each node also has `settings` mapping fixed settings including defaults to digests,
`axes` mapping swept settings to axis names, `inputs` mapping ports to objects with
`type`, `multiple` and `optional`, `outputs` mapping ports to types, a sorted
`metrics` key list and `bindings` mapping input ports to references or ordered
reference arrays. Free-text metric keys outside the workflow identifier grammar
are replaced by `@` followed by their digest.

Digests use lowercase hexadecimal SHA-256. JSON hashing uses Python
`json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)`
encoded as UTF-8. Snapshot loading checks the version, digest, structure,
typed connections, graph and result references. The digest detects accidental
changes and provides no authentication. Identifiers and file types remain visible.
Hashes of small choice sets or settings can be guessed. Treat snapshots accordingly.

## Comparison JSON version 1

`praxic_impact` is integer 1 and `potential_only` is true. `original` and
`current` are complete snapshots. `changed` indicates unequal identities.
`changes` lists changed names under `inputs`, `sweeps`, `labels`, `artifacts`,
`metrics`, `manifests`, `axis_bindings` and `sweep_order`. If either graph
has a paired comparison, `changes.comparison` records whether its rule or
boundary changed. Changing only a threshold leaves stage requests alone.

`direct` maps nodes to causes such as `added`, `removed`, `entry`, `code`,
`contract`, `bindings`, `inputs.signal`, `setting.window` or `sweep.window`.
The last two use setting names. A pure axis rename preserves the calculation
when choices and consumers stay the same. `downstream` lists additional nodes
reachable through either graph. Propagation includes old connections to account
for removals and rewiring.

`affected` and `unaffected` each contain sorted `nodes`, `artifacts` and
`metrics` arrays. A changed selection affects the old and new result aliases
even when every calculation stays the same. Editing only workflow labels leaves
all three affected lists empty.

## Bind an impact check to a run

```sh
praxic workflow run examples/modules --out first --record-impact
praxic impact check examples/modules first/workflow-snapshot.json
```

The Python equivalent is `run_workflow(path, out="first", record_impact=True)`.
The runner hashes the declared files and workflow before execution and
checks again before saving. Equal snapshots produce `workflow-snapshot.json`
and a matching `workflow_evidence.snapshot_id` in the report. When the files
change or disappear, the command returns a nonzero exit code and status
`changed`. All affected evidence in this run is withheld from successful
comparisons. The results remain in the saved report with a branch error.

Checks do not lock the project, authenticate the producer or detect a file
changed and reverted between reads. They do not cover undeclared inputs.
Keep files stable throughout an experiment. A clean check alone cannot
establish reproducibility.

## Find the results and claims to review

Record the snapshot **during** the run with `--record-impact`. A separate
snapshot alone cannot link old reports to the workflow. From a checkout,
try this on a new copy of the public smoothing study.

```sh
python examples/smoothing_study.py lab/signal
cd lab/signal
sed -i 's/^0.1,0.0998/0.1,0.1001/' data/clean.csv
praxic impact check . runs/first/workflow-snapshot.json --workspace ..
praxic-studio --workspace ..
```

The reference value changes the scoring input. The smoothed series
depends only on the noisy signal and the filter settings. The review list
includes two saved runs, a citation, a table, a figure, two observations
and the claim that relies on them. Open the claim and choose **Check
evidence**. The saved plot can still match its original report while a
reference dataset has changed.

In Python, pass `workspace=directory` to `compare_workflow`. With a workspace,
the comparison includes a bounded [document scan](workspace.md). It reads
the selected workflow's declared files and indexed JSON documents. It never
opens a study attachment, a run's objects or an export payload to trace a link.
Keep input files and the workspace stable during comparison.

### How to read the review list

- The first links are saved runs with a stable matching snapshot ID.
  Evaluations follow their recorded source digests. A user evaluator may
  use any value from the source, so its outputs are treated conservatively.
  A partial run stays partial. Inclusion does not establish coverage.
- Citations, verification records, table columns and plotted coordinates
  refer to recorded outputs. Changing an unrelated table column can leave
  a figure off the list. A changed sweep can change row membership or
  order, so all recorded columns may then be affected.
- Notes can match old input bytes, reports, exports and citations by SHA-256.
  Identical bytes can occur in more than one place. A note that names a
  run's own `report.csv`, `report_long.csv` or affected bundled output is
  flagged **path only** when its bytes cannot be matched by digest. Verify
  those files separately. The check never follows the path from the note.
- Dependencies propagate through `depends_on`. Support and contradiction
  links require interpretation by a researcher. An excerpt can omit either.
  A missing report, an old run without a snapshot or a scan limit can
  leave work off the list. Check the warnings before acting on an empty list.

In JSON the additional `workspace.review` array is in dependency order.
Each row has a `kind`, a relative document `path` and `via`, a list of
zero-based indexes of earlier rows. CLI and Studio numbers start at one.
Study rows also identify `entry_id` and any changed `inputs`. Optional
`path_only` indexes are a subset of `via`. The workspace object includes
`scanned`, `skipped_count`, `truncated`, `diagnostics` and
`diagnostics_omitted`. The review list stops at 10,000 rows. Use
`--max-files 5000` or `max_files=5000` to raise the JSON limit from 1,000,
up to 20,000. The other workspace limits still apply.
