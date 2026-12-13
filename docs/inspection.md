# Inspect a saved run

Use `inspect_run` to see which branches ran and which outputs are named in a
saved report. Pass a directory or the report file itself.

```python
from praxic import inspect_run

summary = inspect_run("runs/baseline")
print(summary["status"], summary["counts"], summary["issues"])
for branch in summary["branches"]:
    print(branch["index"], branch["choices"], branch["outputs"])

result = inspect_run("runs/baseline/report.json", stage="generate")
for branch in result["trace"]["branches"]:
    print(branch["index"], branch["downstream"], branch["outputs"])
```

The same summary is available from the command line.

```sh
praxic inspect runs/baseline --stage generate --json
```

The function reads only the report. It never loads experiment code, constructs
registered records, resolves a cache, or opens artifacts. A named output may
have been deleted since the run. The result is a JSON-compatible dictionary.

- `report_sha256` hashes the exact report bytes and is null if unreadable.
- `branches` lists indices, choice labels and output names. `stages` lists
  distinct names. `counts` counts calls across branches, mapping `HIT` to
  `hit`, `REUSED` to `reused` and `MISS` to `fresh`.
- `failures` lists known failed branch indices. `warning_count` counts the
  report's warning entries, or is null when unavailable. The report writer
  deduplicates warnings. Warnings can accompany a complete run.
- `status` is `complete` when the requested metadata is available and the
  report describes a successful, unrestricted run. Check `issues` when it is
  `incomplete`. This includes unsupported formats, malformed or missing data,
  partial runs, dry runs, failed branches and gaps in a requested trace.
  Counts and matches can then be partial. Zero recorded failures or calls
  cannot establish success. Inspection does not verify results or files.

The summary omits raw errors, warning text, commands, environment, paths and
output values. Choice labels containing a slash or backslash become null.
Names and other labels are user-supplied text and can themselves be sensitive.

## Trace possible downstream files

`trace` is null unless you supply a nonblank, case-sensitive stage name.
An invalid argument raises `ValueError`. An absent stage gives an incomplete
result. Each matching branch lists zero-based call positions in `sources`.
Starting with each matching call's `content_ids`, inspection scans later calls
in that branch. When any ID in `request_identity.inputs` matches, including
an item in a list, the call appears in `downstream` with its position and
stage name. Its output IDs extend the search. Repeated source calls appear
in `sources` only. Trace `outputs` names branch returns containing reachable
file artifacts, including direct returns and artifacts nested in records.

Equal bytes can link unrelated files. The trace cannot recover control flow,
scalar returns, or dependencies outside recorded file inputs. Older reports
may lack request identities and hide entire chains. Even a complete trace
describes possible links, without predicting what will change on a rerun.
