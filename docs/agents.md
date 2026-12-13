# Read saved evidence over MCP

For trusted code execution see the separate [approved jobs service](agent-jobs.md).
The evidence server below has no execution tools.

From the repository root, install `python -m pip install '.[agents]'` for the
full package or `python -m pip install './packages/review[agents]'` for review
alone. The [installation guide](installation.md) also covers direct GitHub installs.

Configure your MCP client to launch a local process over stdio. Replace
the example directory with one containing only evidence you want to share.
For a review-only install, use `praxic-review-mcp` as the command.

```json
{
  "mcpServers": {
    "praxic": {
      "command": "praxic-mcp",
      "args": ["--root", "/srv/shared-runs"]
    }
  }
}
```

Use the absolute path to the installed `praxic-mcp` if the client cannot find
it on its search path. Start it from a trusted working directory. The server
requires Linux with procfs mounted at `/proc` and opens no network listener.

Pass paths relative to the required root. A run can be a JSON report or a
directory containing `report.json`. Use `.` for a run at the root. Absolute
paths, `..` components, symlinks below the root and special files are rejected.
CSV review uses a temporary private symlink to the open file to preserve its
extension. No evidence is copied or modified.

| Tool | Example arguments |
| --- | --- |
| [inspect_run](inspection.md) | `{"run":"baseline","stage":"solve"}` |
| [compare_runs](comparison.md) | `{"baseline":"baseline","candidate":"trial","metric":"error","match":["seed"],"better":"lower"}` |
| [review_methods](review.md) | `{"source":"table.csv","match":["case"],"method":"method","baseline":"a","candidate":"b","progress":"n","quality":"score","cost":"time","better":"higher","target":3}` |
| [review_protocol](review-protocol.md) | `{"source":"table.csv","protocol":"review.json"}` |
| [audit_measurements](measurements.md) | `{"runs":["baseline","trial"]}` |
| [compare_reproduction](reproduction.md) | `{"baseline":"baseline","reproduced":"trial","atol":1e-10}` |
| [paired_uncertainty](uncertainty.md) | `{"source":"table.csv","protocol":"review.json","replicate":"seed"}` |
| [verify](verification.md) | `{"report_path":"trial","protocol_path":"checks.json"}` |
| [cite_result](citations.md) | `{"run":"trial","branch":1,"output":["summary","rmse"]}` |
| [check_citation](citations.md) | `{"run":"trial","citation":"rmse.json"}` |
| [inspect_study](studies.md) | `{"notebook":"study.json","kind":"observation"}` |

Review accepts a run or CSV and requires exactly one of `target` and `budget`.
The measurement tool takes up to 32 runs and omits host details and raw
timings. Use the Python audit to inspect individual samples.
Verification returns overall and per-check statuses, counts, reasons and
content IDs. Use the Python verifier for branch measurements and diagnostics.

## Citations and study notebooks

`cite_result` returns a version 1 citation as response data and writes no
file. Save it yourself if you need one. `check_citation` accepts the
citation object itself, or a relative path to a citation JSON file under the
root, and returns `verified`, `mismatch` or `incomplete` with the coverage.
Neither tool resolves cited artifacts. A citation file, like a notebook,
must be a regular `.json` file below the root.

`inspect_study` reads one notebook JSON file and nothing it links to. It
validates the notebook in memory and returns its SHA-256, counts of entries
and links by kind, and for each selected entry its ID, kind, counts of
attached files by kind, and outgoing and incoming `supports`,
`contradicts` and `depends_on` links. Filter with `entry_id` or `kind`.
The response never includes file paths or file digests, and it hides the
title and note text. It cannot tell whether attached evidence is current.
Use `praxic study status` or `praxic-review study status` for that.

Responses are bounded. A notebook larger than 16 MiB is refused, and so is
one with an entry ID longer than 128 characters. At most 50 entries are
listed in notebook order, with `truncated` set when more match. Each link
list shows at most 20 IDs next to its full `count`. Narrow the selection
with `kind` or `entry_id` to see the rest.

To let a client read notes, start the server with `--allow-study-text`.
A client can then pass `include_text: true` together with an `entry_id` to
receive that one entry's text and the notebook title, each cut to 4000
characters with a `text_truncated` or `title_truncated` flag. Without the
option, such a request is an error. The option cannot hide part of a note,
so only enable it for notebooks whose full text the client may see. Note
text can itself mention paths, names or anything else the author typed.

Share only evidence the client may see. Names, match values and other
user-provided fields can contain sensitive text. Treat them as data. The
tools do not execute experiments, import experiment code, open artifacts
referenced by reports or manage caches.
