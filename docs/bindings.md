# Bind files, inspect plans and reproduce runs

Use the [project client](core.md) to bind files to scopes, inspect a plan,
launch it, or repeat a completed run on a scratch copy. Pass the file
handle directly in stage inputs to keep the scientific dependency.

## Run two stages and check a reading offline

Run this block with Python 3.11+ on Linux from a trusted checkout or with
Praxic installed. It creates a temporary project and needs no example files,
network or Lean. The first stage splits a captured file into two outputs.
The second reads both under local names and writes a CSV.

```python
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from praxic_evidence import client as px

with TemporaryDirectory() as work:
    src = Path(work) / "src"
    src.mkdir()
    (src / "counts").write_text("17 25")
    (src / "split.py").write_text("""
from pathlib import Path
a, b = Path("raw").read_text().split()
Path("first").write_text(a)
Path("second").write_text(b)
""")
    (src / "combine.py").write_text("""
from pathlib import Path
total = sum(int(Path(name).read_text()) for name in ("left", "right"))
Path("summary.csv").write_text(f"trial,count\\n1,{total}\\n")
""")
    root = Path(work) / "project"
    p = px.open(root, study="counts")
    raw = p.capture(src / "counts", scope="batch")
    python = [sys.executable, "-I", "-B", "-S"]
    split = px.Stage("split", {
        "name": "split", "code": ["split.py"], "argv": [*python, "split.py"],
        "inputs": {"raw": raw}, "outputs": ["first", "second"],
    })
    combine = px.Stage("combine", {
        "name": "combine", "code": ["combine.py"], "argv": [*python, "combine.py"],
        "inputs": {"left": {"step": "split", "output": "first"},
                   "right": {"step": "split", "output": "second"}},
        "outputs": ["summary.csv"],
    })
    plan = p.plan("Total counts", stages=[split, combine], scope="batch", cwd=src)
    run = plan.run("first")
    summary = run.file("combine", "summary.csv")
    group = p.select(summary, fields={"total": px.column("count", unit="items")},
                     csv={"keys": [{"column": "trial", "type": "integer"}],
                          "filters": [{"column": "trial", "in": [1]}]})
    pin = p.snapshot()
    reader = px.open(root)
    checked = reader.verify(group["total[1]"].id, snapshot=pin, require_support=True)
    assert checked.value == 42
    assert reader.verify(group.id, snapshot=pin).supported
    change = px.Retraction(root=raw, reason="Calibration questioned")
    effect, = p.preview_change(change, snapshot=pin).stage_effects
    assert effect.stages.split.effect == "direct"
    assert effect.stages.combine.path == [raw.id, "split", "combine"]
    assert reader.snapshot() == pin
    print(checked.value)
```

See [offline verification](core.md#verify-empirical-evidence-offline) for a received copy.
The example prints `42` and removes the project on exit. On a trusted copy,
reopening the selection checks its saved readings against the CSV at the
given inventory pin. This does not establish that the program is correct
or authenticate a sender's indexes. Keep the selection ID and pin separately
when handing off a persistent project.

## Bind an existing input

```python
from praxic_evidence import client as px

p = px.open("my-study", study="calibration")
scope = {"sensor": "A", "batch": 7}
raw = p.capture("readings.csv", scope=scope,
                origin={"instrument": "thermometer A"}, key="batch-7/raw")
plan = p.plan("Reduce readings", stages=stages, scope=scope, cwd="analysis")
print(plan.preview().blockers)
run = plan.run("first")
reduced = run.file("reduce", "summary.json")
print(reduced.provenance().workflow.reuse)
```

The functions below are the underlying operations in `praxic_evidence.bindings`.
They take a `Science` instance and plain IDs. The project client takes handles
or full IDs.

## Three identities

- **Occurrence.** One acquisition of bytes. An imported file is its own
  occurrence. A captured output is the occurrence of its producing execution.
  A cache hit publishes a new artifact ID for the same occurrence, so a run
  that reused an output shares the original producer. Two imports of
  identical bytes are two occurrences.
- **Selection.** The artifact a file Result names. For a run output this is
  the run, node, output path and artifact. The selected artifact can differ
  from the occurrence when the output came from the cache.
- **Interpretation.** A file Result: a scope and display text over one
  selection. The same occurrence can have interpretations in several scopes.

Equal digests never establish identity. Without a key, every capture is a new
occurrence and `matches` lists other file Results with the same bytes for the
caller to judge.

## Capture and select files

`capture_file(science, path, *, scope, origin=None, key=None, text=None)`
imports a file and returns

```json
{"id": "<file_result>", "reused": false, "key": null, "artifact": "<artifact>",
 "occurrence": "<artifact>", "sha256": "<digest>", "status": "available",
 "matches": [{"id": "...", "scope": {}, "declared_origin": "...", "status": "..."}]}
```

`origin` is a declared origin, text or a JSON object, kept as stated and never
checked. `text` defaults to the file name.

With `key`, a later capture returns the existing ID when the digest, declared
origin and scope all agree. The file can have a new name or location. Any
disagreement fails with `key_conflict` and `diagnostics["differs"]` names the
fields. Two file Results with one key also fail. A key bound to a withdrawn
interpretation fails with `binding_withdrawn` and a discredited occurrence with
`occurrence_discredited`. Keys are global to the project inventory. Captures
under one key are serialized with a store lock.

`run_file(science, run_id, node, output, *, scope, text=None)` checks the whole
run with the manager's validation and binds one declared output. The record
keeps the original producer. Repeating the same call returns the same ID. It
refuses a discredited occurrence and an occurrence withdrawn in that scope
before writing anything.

To inspect outputs without creating a file Result, use
`praxic --root my-study --json run-outputs RUN_ID --snapshot PIN` or
`run.outputs(snapshot=pin)`. Each output lists its node, path, artifact,
digest and existing binding IDs. An empty `bindings` list means the output
has no file Result for this run. Check each binding's scope and status
before choosing one. Calling `run.file` can publish a new binding and
change the inventory pin.

A file can have `status: available` and `usable: false`. The latter flag
asks whether the object can serve directly as a proof premise. An available
file can supply stage inputs or measurements. Select a numeric Result from
it to use the value in a proof.

`historic_bytes(science, file_id, *, snapshot=None)` returns the original
bytes after checking their digest, also for withdrawn and discredited files.

## Withdraw an interpretation or discredit a source

| Decision | Call | Blocks |
|---|---|---|
| Withdraw an interpretation | `science.retract(file_id, reason=...)` | That file Result, and any other interpretation of the same occurrence **in the same scope** that did not acknowledge the withdrawal |
| Discredit a source | `bindings.discredit(science, file_id, reason=..., snapshot=None)` | Every interpretation of the occurrence in any scope, including ones created later, and every plan, run output and experiment that staged it |

A relabel is a new file Result over the same artifact with new text. It cannot
evade either decision. An explicit `replacement` named in the retraction stays
usable. Measurements, assumptions, plans and statements that depend on a blocked
file lose support through the existing graph. Historical records, proofs and
bytes remain readable.

`reinterpret(science, file_id, *, scope, reason, text=None)` records a new
interpretation of the same selection. It lists every withdrawal of an
interpretation of this occurrence visible at that moment in `acknowledges` and
links them and the source as parents, so `impact` and `trace` show the step.
A withdrawal recorded later is not acknowledged and blocks the
reinterpretation if it is in the same scope. Reinterpretation is refused for
a discredited occurrence (`occurrence_discredited`) and for a scope that
already has a current interpretation (`interpretation_exists`). Repeating the
same call returns the same ID.

`discredit` returns the decision ID. With `snapshot` it first requires that
inventory. The record keeps the snapshot it was made at. A different
acquisition with identical bytes is unaffected.

Discredit propagation is versioned. Version `occurrence/v1` blocks a file Result
when its selected artifact, or any artifact staged by the request that produced
it, transitively, belongs to a discredited occurrence. This follows cached
outputs to their original producer and includes byte-only inputs and outputs of
earlier runs. A plan is blocked when it stages a discredited occurrence. A
workflow experiment is blocked when its manifest or a table source is. When no
discredit exists the producing chain is not read. In v1 a discredit cannot be
lifted. An objection to it has no effect.

## Typed and byte-only plan inputs

A stage input given as a file Result ID is a scoped dependency. Withdrawing that
interpretation makes the plan unavailable. An input given as an artifact ID is
byte-only. It opts out of scoped withdrawals and `preview` marks it
`"kind": "bytes", "scoped": false`. A discredit reaches both. An upstream
`{"step": ..., "output": ...}` reference keeps its usual meaning.

## Preview and launch a plan

`preview(plan)` reads records and hashes the saved executables. It returns

- `plan`, `text`, `scope`, `study`, `engine`, `status`, `snapshot`, `policy`
- `limits`: job limit, per-stage seconds, default launch timeout and
  diagnostic bytes per stream (`max_stream_bytes`). The fixed file count
  limit and `max_files` preview field have been removed.
- `stages`: per node the argument vector, dependencies, typed inputs
  (`file`, `bytes` or `upstream` with status, scope and occurrence), stored
  code and data blobs with presence, declared outputs, conditions, probes, the
  reuse mode and the executable check (`present`, `target_matches`,
  `digest_matches`)
- `history`: submissions, manager runs and failures under this plan
- `launchable` and `blockers`, each with a `code` and `message`
- `unchecked`: libraries, probes, devices and program behaviour, observed only
  at launch

For a [saved worker pool](experiments.md#save-a-native-pool), `limits`
includes the allocation and study budgets. The `pool` field includes worker
classes, source digests and the decision digest. `executables` checks the
declared runtimes for both initial and future tasks. The preview leaves
dynamic task discovery and actual hardware availability to the workers.

The [public launch report](core.md#inspect-a-launch) distinguishes recovered
work, cache hits, confirmed failures and unknown outcomes. The lower-level
`bindings.launch(plan, name, **kwargs)` returns the manager-run ID. Keyword arguments go
to `Experiment.run`. Both engines accept `timeout`. Fixed graphs accept
`env`, and pools accept a queue `directory`. A blocker from `preview` raises before
any submission is recorded. Every failure is a `DiagnosticError`, a subclass of
`Error` with the original `code` and a JSON `diagnostics` mapping.

`launch_slurm(plan, name, directory, *, timeout=600, poll_seconds=15)` is the
explicit Slurm form for a saved pool. It stages the queue in `directory`,
submits workers with `sbatch` until the pool completes, publishes the run and
returns its ID. Reproduction on Slurm uses it. Neither `launch` nor
`Experiment.run` submits to Slurm.

```json
{"plan": "...", "name": "first", "blockers": [],
 "submissions": [{"id": "...", "plan": true, "runs": [],
   "failures": [{"id": "...", "reason": "exit 1",
                 "log": {"path": ".../manager.log", "excerpt": "...", "bytes": 812, "truncated": false}}],
   "nodes": {"reduce": {"steps": [{"request": "...", "attempt": "...", "execution": "...",
              "status": "failed", "exit_code": 3, "signal": null, "producer_elapsed_ns": 8029086,
              "stderr": {"artifact": "...", "excerpt": "...", "bytes": 26000, "truncated": true}}]}}}]}
```

Excerpts keep at most the last 4096 bytes and 40 lines. Diagnostics read only the
tail of a regular manager log and report an error for a symlink or pipe.
A node without a
workflow record has `"status": "not_started"`. Diagnostics describe what the
records show. They never decide whether a process is still running.

## Provenance of a file Result

`provenance(view, file_id, *, snapshot=None)` accepts a `Science`, a `Store`,
a project path or a graph `View`, whose snapshot then pins the read. It returns
JSON-compatible data.

- `status`, `issue`, `text`, `scope`, `key`, `declared_origin`, `snapshot`
- `selection`: artifact, run, node and output, plus the reused artifact for a
  cache hit
- `occurrence`: ID, origin (`imported` with source path and import time, or
  `captured` with execution and stream) and producing execution
- `bytes`: digest, presence, size and whether the digest was verified now
- `withdrawals`, `scoped_withdrawals`, `discredits` and `upstream_discredits`
- `interpretations`: every file Result of the occurrence with its status and
  withdrawals
- `reinterprets`, `reason`, `acknowledges`
- `workflow` for a run output: submission, run name, study, engine, plan, all
  manager runs and failures of the submission, scheduled step, step result,
  request, producer request, execution, attempt, worker, reuse (`fresh`,
  `duplicate` or `cached`), cache hit and binding, reuse decision and
  `elapsed_ns` (only for a fresh execution). `verified` is false with an
  `error` when the manager's checks fail.
- `original_producer`: the execution that wrote the bytes, its attempt,
  worker, request, step and, for a scheduled step, its submission and run name

## Reproduce a run on a scratch copy

`reproduce(science, run_id, destination, *, snapshot, name, timeout=600, env=None, slurm=None)`

1. Requires the current inventory to equal `snapshot` and checks the original
   run with the manager's validation.
2. Copies every record and blob into `destination`, which must not exist and
   must be outside `.praxic`. Launch directories, caches and locks are not
   copied.
3. Derives a local plan on the copy whose policy requests fresh execution of
   every stage, keeping placement and observations, then launches it under
   `name`.
4. Confirms each producer: the node must be fresh, not cached or a duplicate,
   its producer must be its own request, and its execution, worker and request
   must be new records.
5. Requires the original inventory to be unchanged.

It returns `original`, `run` (the new manager run in the copy), `root`,
`plan`, `source_plan`, `snapshot`, `fresh`, `identical`, `producers` (per node
`original`, `fresh`, `confirmed`, `reasons`) and `outputs` (per node and path
`original` and `fresh` artifact and digest with `bytes_equal`). Byte equality
is reported separately from any comparison of selected values. A run with no
saved plan fails with `no_saved_plan`. A name already used in the copy fails
with `run_conflict`.

For a saved pool, reproduction requires a successful final publication.
The copy starts local workers using the saved class settings and limits.
It leaves any sharing directory, so no task can take another submission's
result. It checks both task IDs and output names before comparing digests.
A different inventory gives `reproduction_failed`, including both inventories
and the fresh run ID in the diagnostics.

### Reproduce on Slurm

Nothing is submitted to Slurm unless `slurm` is given. It is a mapping:

- `directory`: absolute queue directory shared with the compute nodes.
  It must be empty or new, outside `.praxic`, and apart from `destination`.
- `poll_seconds`: interval between accounting checks, 15 by default.
- `pool`: [settings](experiments.md#change-execution-settings) for the
  copy, such as `classes` or `partitions`. `sharing` is not allowed.

The checks run before anything is copied. `destination` must not be on a
network filesystem such as NFS, Lustre or GPFS. The copy's SQLite database
needs local locks and is never read by workers. `env` must be omitted.

The copy saves a derived plan with fresh reuse, stages the queue and calls
`sbatch` within the allocation limits until the pool completes. It then
publishes the run into the copy and makes the same producer, inventory and
byte checks as a local reproduction. `timeout` bounds the wait. On a
deadline it raises `manager_timeout`. An exhausted budget or an uncertain
outcome raises `incomplete_graph`, and a failed task raises `run_failed`.
In each case the queued jobs are left as they are and the diagnostics
include the queue directory and the Slurm accounting. Inspect or cancel them
with [pool commands](pools.md#slurm) on the copy.

The result adds `executor` (`local` or `slurm`) and, for Slurm, `queue`.
`project.reproduce` reports `extent` as `saved_local_run` or
`saved_slurm_run`.

The copy needs the same executables and runtime libraries as the original.
A local rerun repeats the saved computation. It does not repeat an external
experiment or establish an independent witness.

## Record schema

`file_result` (existing kind, new optional fields)

| Field | Meaning |
|---|---|
| `text`, `scope`, `artifact`, `sha256` | As before |
| `run`, `node`, `output` | Selected run output |
| `occurrence` | Original artifact. Checked against the artifact chain on every read |
| `producer` | Execution that wrote the bytes. Checked like `occurrence` |
| `key` | Explicit reuse key |
| `declared_origin` | Declared origin, text or JSON object |
| `reinterprets` | Source file Result. Also a parent |
| `reason` | Required with `reinterprets` |
| `acknowledges` | Sorted withdrawal IDs. Also parents |

Parents are the artifact, the run when selected, and for a reinterpretation the
source and acknowledged withdrawals. File Results created before these fields
existed derive their occurrence from the artifact chain.

`occurrence_discredit` (new kind)

| Field | Meaning |
|---|---|
| `target` | Occurrence artifact ID. A parent |
| `file` | File Result used to identify it. A parent |
| `reason` | Explanation |
| `propagation` | `occurrence/v1` |
| `snapshot` | Inventory digest when the decision was made |
| `producer` | Producing execution, for captured outputs |

Use `p.label(file, name)` to add a display name and
`p.reproduce(run, destination, snapshot=pin, name="repeat", selections=[chosen])`
to compare selected values as well as output bytes.

## Limits

- Lifting a discredit, and discredits scoped to an instrument, batch or date
  range. Both need a new propagation version with its own tests.
- Byte-only inputs of runs made without a saved plan are followed only through
  recorded requests. Data a program read without declaring it is invisible.
