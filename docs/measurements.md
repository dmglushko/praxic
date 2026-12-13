# Audit recorded measurements

A saved run can mix stage calls that actually ran with calls served from the
cache or reused from an earlier branch. All of them carry timing fields, but
only the first kind measured anything during that run. `audit_measurements`
reads one or more saved runs and says which timings are fresh, how they were
repeated, what statistics were recorded and where each one came from. It
reruns nothing and never opens the cache.

```sh
praxic measurements runs/first runs/second --json
```

```python
from praxic import audit_measurements

audit = audit_measurements("runs/first", "runs/second/report.json")
print(audit["status"], audit["counts"])
for request in audit["requests"]:
    print(request["stage"], request["independent_observations"])
```

Each argument is a run directory or its `report.json`. Calling it with no
arguments raises `ValueError`, and an argument that is not a path raises
`TypeError`.
Every other problem is reported in the result.

## Result

The result is a dictionary that `json.dumps(..., allow_nan=False)` accepts.
Report files must be strict JSON: duplicate keys, `NaN`, `Infinity` and
numbers that overflow to infinity are rejected.

- `status` is `complete` or `incomplete`. It is `incomplete` when anything in
  `issues` applies.
- `issues` lists unreadable or unsupported reports, malformed branch and stage
  records, summaries that contradict their own samples, fresh calls without a
  recorded repeat policy or statistics, and calls with an unknown status.
- `flags` lists findings about the evidence itself (see below). Flags do not
  make the audit incomplete.
- `counts` tallies stage calls by kind: `fresh`, `cached`, `reused`,
  `duplicate`, `not_run`, `unknown`, and `stage_calls` in total.
- `reports` has one entry per argument, in order: `report` (its position),
  `sha256` of the bytes read (`None` if unreadable), `valid`, `duplicate_of`,
  `branches`, `partial` (the run was saved with a branch selection or limit)
  and `failed_branches` (branch indices with an error).
- `requests` groups stage calls by request key, in the order first seen.
  Calls saved under `cache="off"` have no request key. They are grouped by
  `identity_sha256`, a SHA-256 of the stage name and the recorded request
  identity. Each entry gives `stage`, the stage `groups` seen, the shared
  `content_ids` (`None` if they disagree), `independent_observations` (the
  number of fresh calls) and `observations`.

### Observations

Every observation names its source: `report`, `sha256`, `branch` (the branch
index), `step` (position in that branch's stage list), `stage`, `group`,
`status` as saved, and `cache_mode`. Elsewhere, an observation is referred to
by the list `[report, branch, step]`.

`kind` decides whether it counts:

| kind | saved status | counted |
| --- | --- | --- |
| `fresh` | `MISS` | yes |
| `cached` | `HIT` | no |
| `reused` | `REUSED` | no |
| `duplicate` | `MISS`, but the same execution already appeared | no |
| `not_run` | `WOULD_RUN` | no |
| `unknown` | anything else, or flags that contradict the status | no |

A cache hit carries the execution record of the run that stored it, so its
timings describe earlier work. The audit never reports timings for calls
that are not fresh. Their `repeats`, `warmup`, `determinism`, `timing` and
`host` are `None`. When the original execution is among the audited
reports, `same_execution_as` points at it.

For fresh calls:

- `repeats` and `warmup` come from the recorded repeat policy, or are `None`
  if the report has none.
- `determinism` is `same_bytes` (all runs, warmup included, wrote identical
  outputs), `differed` (with `differing_outputs`), `single_run` (one run, so
  nothing was compared) or `unknown`.
- `varying_info_fields` lists top-level fields that changed across **measured**
  repeats, excluding the timing field `time`. A missing field differs from a
  field set to null. The check compares JSON types and nested values, including
  changes in metadata. An empty list means no differences were observed.
  A null value means no comparison is available, as with one measured run,
  a cache hit or an older report. Results retain the last measured values.
- `timing` holds the saved headline values `time_s` (the stage's own
  reported time), `wall_time_s` and `max_rss_kb`, and `statistics`. Each
  recorded summary (`wall_time_s`, `info_time_s`, `cpu_user_s`, `cpu_sys_s`,
  `cpu_efficiency`, `max_rss_kb`) appears as written: `count`, `min`,
  `median`, `mean`, `max`, `std` and the raw `samples`. A summary that
  contradicts its own samples or the repeat count becomes `None` with an
  issue. Metrics that were never recorded are absent.
- `host` holds the recorded hostname, CPU model and count, runner Python
  version, kernel, architecture and, when set, the thread
  variables (`OMP_NUM_THREADS` and similar) and SLURM allocation fields. It is
  `None` if none were recorded. Command lines, paths, settings and the rest of
  the environment are never copied.

### Flags

- `duplicate_report`: the same bytes were given twice. The later copy is
  skipped, so nothing in it is counted twice.
- `duplicate_execution` marks another copy of a measured execution, for
  example when a report is saved again. Only the first counts. Each fresh
  stage call gets a `measurement_id` shared by all of its repeats and any
  later cache hits. A new measurement gets a new ID even if the timings
  match exactly. Conflicting requests or outputs for one ID make the audit
  incomplete.
- `contradictory_outputs`: one request produced different output content IDs.
  Each variant lists its observations.
- `nondeterministic_repeats`: repeated runs of one fresh call wrote different
  bytes.
- `varying_info` gives the number of fields that changed in a fresh call.
  Check these fields before reporting a score, even when output files were
  byte-identical. The read-only agent receives the count without the names
  or values.
- `inconsistent_stage`: one request key was saved under different stage names.

## Limitations

- The audit trusts the saved fields. It does not verify artifact bytes,
  request keys or the cache, and it cannot detect edits that leave a report
  internally consistent.
- For older reports without measurement IDs, the audit uses a matching
  request and recorded benchmark samples as a heuristic. Equal samples
  can hide independent calls. Missing samples can lead to double counting.
- A cache hit whose original execution is not among the audited reports has
  no link. Its timings are still excluded.
- Determinism is what the repeat runner recorded. One run, or a cache hit,
  says nothing about whether the stage is deterministic. Agreement across
  reports is checked only through output content IDs.
- `std` is the sample standard deviation over repeats of one call. With one
  sample it is recorded as 0 and says nothing about spread. Repeats run
  back to back in one process environment, so they are not independent of
  host load, caches or frequency scaling. The audit computes no confidence
  intervals and does not pool calls across reports.
- Page faults and context switches are saved for the last repeat only and
  are left out. Host fields describe the machine as recorded, not the
  resources the scheduler granted.
- Dry runs are rejected. Partial runs and failed branches are audited for
  the calls they hold and make the result incomplete.
