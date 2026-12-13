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
reads declared files without importing researcher code, opening the cache,
walking directories or contacting services. Undeclared dependencies, installed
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
`metrics`, `manifests`, `axis_bindings` and `sweep_order`.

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
