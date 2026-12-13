# Verifying saved runs

`praxic.verification.verify` checks a saved run (`report.json`) against a protocol: a
separate, versioned JSON file of named numeric thresholds. It returns JSON evidence with an
overall status of `pass`, `fail` or `incomplete`.

```python
from praxic.verification import verify

evidence = verify("results/sweep", "checks.json")   # report.json, or the directory holding it
print(evidence["status"])                           # "pass", "fail" or "incomplete"
```

The protocol lives apart from the experiment, so the same checks can be applied to any
later run of it, and the evidence names exactly which report and which protocol were used.

## What it does and does not do

- Both files are parsed as JSON and nothing else. No expression in either file is
  evaluated, and no code, stage or binary is run.
- The verifier trusts the report as written. It checks the numbers recorded there; it does
  not re-run the computation, run anything in isolation, or attest how the numbers were
  produced. Use the content IDs to tie the evidence to the exact files it was computed from.
- Only one measurement per check per branch is compared against one threshold. Anything
  that needs computing (an error norm, a comparison against a reference branch) belongs in
  the experiment or a post-hoc evaluation, saved as an output, and is then checked here.

## Protocol format (version 1)

```json
{
  "format": "praxic-verification-protocol",
  "version": 1,
  "name": "example-accuracy",
  "description": "Accuracy and iteration bounds for a parameter sweep, plus one timing claim.",
  "checks": [
    {"name": "l2_error_at_most_1e-6", "output": "l2_error", "op": "<=", "value": 1e-6},
    {"name": "cg_iterations_at_most_500", "output": "iterations",
     "where": {"solver": "cg"}, "op": "<=", "value": 500},
    {"name": "mass_conserved", "output": ["diagnostics", "total_mass"],
     "op": "within", "value": 1.0, "tolerance": 1e-9},
    {"name": "solve_under_2s", "stage": "solve", "metric": "time_s", "op": "<=", "value": 2.0}
  ]
}
```

A full copy is in [`examples/checks.json`](../examples/checks.json).

Top level:

| key           | required | meaning                                          |
|---------------|----------|--------------------------------------------------|
| `format`      | yes      | always `"praxic-verification-protocol"`          |
| `version`     | yes      | always `1`                                       |
| `checks`      | yes      | non-empty list of checks                         |
| `name`        | no       | label copied into the evidence                   |
| `description` | no       | free text                                        |

Each check:

| key           | meaning                                                                                  |
|---------------|------------------------------------------------------------------------------------------|
| `name`        | unique, non-empty                                                                        |
| `output`      | **result check**: a branch output key, or a list of keys into nested outputs             |
| `stage`       | **timing check**: a stage name in the branch's trace (give exactly one of `output`/`stage`) |
| `metric`      | timing only: `"time_s"` (default, the stage's own reported time) or `"wall_time_s"`      |
| `group`       | timing only: pick the stage call with this group label (`null` for no group)              |
| `where`       | optional: `{choice: label or [labels]}`; only matching branches are checked              |
| `op`          | `"<"`, `"<="`, `">"`, `">="` or `"within"`                                               |
| `value`       | finite number: the threshold (for `within`, the target)                                  |
| `tolerance`   | `within` only: finite number >= 0; passes when `abs(measured - value) <= tolerance`      |
| `description` | optional free text                                                                       |

Unknown keys are rejected, so a typo cannot silently turn a check off. `where` values are
compared with the report's choice labels, which are strings; numbers in `where` are
converted with Python's `str()` (`16` matches the label `"16"`).

A malformed protocol, a file that is not JSON, or a report that is not a saved run raises
`ValueError`. A missing file raises `FileNotFoundError`.

## Results and timing are kept apart

A **result check** reads a saved output of the run: a number the computation produced, which
does not depend on the machine it ran on. A **timing check** reads a stage's recorded time,
which is a claim about one execution on one machine.

The evidence gives each check a `kind` (`"result"` or `"timing"`) and reports a status per
kind under `by_kind`, so "the results are correct" can be read without "and it was fast
enough". A timing check only accepts a stage that actually executed in the saved run: a stage
served from the cache or reused within the run was not timed by that run, so it is
`incomplete`. A stage called more than once in a branch is also `incomplete` unless `group`
picks one call.

## Status rules

Per branch, a check is:

- `pass`: the measurement is a finite number and satisfies the threshold;
- `fail`: the measurement is a finite number and violates the threshold;
- `incomplete`: there is no valid measurement. That covers a missing output or stage, a
  `null`, string, boolean, list, artifact or other non-number, NaN or infinity (including the
  report's `{"$float": "nan"}` tag), a branch that failed (`error` set), a branch stopped in
  a dry run, and every branch of a dry-run report.

A check is `fail` if any of its branches fails, else `incomplete` if any branch is incomplete
or no branch matched, else `pass`.

The overall status is `fail` if any check fails, else `incomplete` if any check is incomplete
or the report itself cannot support a pass, else `pass`. The report cannot support a pass when
it is a dry run, has no branches, contains failed branches, uses `select=` or
`max_branches=`, or comes from an incomplete evaluation source. These report-level
reasons are listed under `reasons`. They apply even to rows outside a check's `where`.

So nothing passes by default: an empty report, a dry run, a failed branch or a missing number
never produces `pass`.

## Checking an evaluation

`evaluate` runs on successful saved branches. For example, if a sweep produced
values 1 and 2, selecting only 1 and copying it into an evaluation can satisfy
an individual check for values below 2. The overall verdict stays `incomplete`.
To check a specific subset of a complete run, use `where` in the protocol.

Each evaluation adds an entry to `evaluation_sources` in the saved report,
oldest source first. Each entry records the SHA-256 of the source report bytes,
its branch count, selection and limit, and three lists of source branch indices.
`included` identifies branches represented in the evaluation, `failed` lists
failed source branches and `omitted` lists successful ones left out. A selection
or limit can also exclude work before the source was saved. Those missing
indices cannot be inferred. The evaluation's own selection and limit remain
separate because one source branch can produce many evaluation branches.

Treat a loaded run as read-only during evaluation. To evaluate only specific
branches, pass `select={"source_branch": ["0", "2"]}` to `evaluate`. Editing
the loaded rows or their outputs invalidates the association with the source
digest, so evaluation rejects changes before and during the callback.
A manually assembled `SavedRun` has unknown source coverage. These checks do
not reread files referenced by the report.

Saving, reloading and evaluating again preserve this history. A citation keeps
the selection and limit labels through evaluation. Failed sources cannot be
cited. Dry-run placeholders and changed workflow inputs prevent evaluation.
Keep the original reports to check the recorded digests. Verification reads
only the supplied report and protocol.

Older evaluations without source metadata cannot establish their original
coverage. A numeric `source_branch` label without a recorded value digest or
`evaluation_sources` is ambiguous. Praxic treats it as a legacy evaluation,
even if the original run was complete. You can still load and inspect these
rows. Verification cannot pass and old citations are incomplete. Regenerate
the evaluation and citations from the original run. Use a different choice
name in new experiments to avoid ambiguity.

## Evidence format (version 1)

`verify` returns a dict that `json.dumps(..., allow_nan=False)` accepts:

```json
{
  "format": "praxic-verification-evidence",
  "version": 1,
  "status": "incomplete",
  "by_kind": {"result": "pass", "timing": "incomplete"},
  "report": {
    "path": "results/sweep/report.json",
    "content_id": "<64 hex chars>",
    "format_version": 2,
    "branch_count": 2,
    "dry_run": false
  },
  "protocol": {
    "path": "checks.json",
    "content_id": "<64 hex chars>",
    "version": 1,
    "name": "example-accuracy"
  },
  "reasons": [],
  "summary": {"pass": 1, "fail": 0, "incomplete": 1},
  "checks": [
    {
      "name": "l2_error_at_most_1e-6",
      "kind": "result",
      "status": "pass",
      "measure": {"output": "l2_error"},
      "op": "<=",
      "value": 1e-06,
      "reasons": [],
      "branches": [
        {"index": 0, "choices": {"solver": "cg"}, "status": "pass", "measured": 3.1e-07, "reason": null},
        {"index": 1, "choices": {"solver": "direct"}, "status": "pass", "measured": 2e-08, "reason": null}
      ]
    },
    {
      "name": "solve_under_2s",
      "kind": "timing",
      "status": "incomplete",
      "measure": {"stage": "solve", "metric": "time_s"},
      "op": "<=",
      "value": 2.0,
      "reasons": [],
      "branches": [
        {"index": 0, "choices": {"solver": "cg"}, "status": "pass", "measured": 0.84, "reason": null},
        {"index": 1, "choices": {"solver": "direct"}, "status": "incomplete", "measured": null,
         "reason": "stage was served from cache or reused, so this run did not time it"}
      ]
    }
  ]
}
```

- `content_id` is the BLAKE3 hex digest of the file's exact bytes. Reformatting a protocol
  changes its ID even when its meaning is unchanged; that is intended, since the ID names the
  file that was applied.
- `measured` is the number that was compared, or `null` when there was none; `reason` says why.
- `where` (as lists of labels) and `tolerance` appear on a check only when the protocol set them.
- `path` values are the paths as given to `verify`.

## Reading reports

`verify` reads saved runs with `"saved_run": true` and `format_version` up to 2, the format
written by `ExperimentReport.save(...)`. It uses each branch's `index`, `choices` (labels),
`outputs`, `error` and `dry_run_stopped`, and for timing checks the branch's `stages`
(`stage`, `group`, `cached`, `reused`, `dry_run`, `time_s`, `wall_time_s`). Outputs saved
under the report's `{"$map": {...}}` wrapper are unwrapped; every other tagged value
(`$artifact`, `$path`, `$tuple`, `$record`, ...) is not a number and makes the check
incomplete.

Reports without the optional `decisions` list remain readable. Recorded
decisions must agree with the choice labels. Selected reports may retain gaps
in the original branch indices. A complete run needs every index from zero
through `branch_count - 1` exactly once. Invalid branch or stage execution
flags prevent a pass even for checks that read only outputs.

## Command line

Run a complete example from a checkout with Praxic installed.

```bash
python examples/optimize.py --out runs/tours
praxic verify runs/tours examples/tour-checks.json --json
```

Omit `--json` for a short per-check summary. Exit code 0 means pass, 1 means
a threshold failed, 2 means invalid input and 3 means incomplete evidence.
In particular, Praxic marks runs made with `max_branches` as limited even if
the limit happened to exceed the number of branches. Reports from older
writers can omit that information. The protocol is a file supplied by the
caller. Keep a trusted copy outside the experiment's writable directory when
independent verification matters.
