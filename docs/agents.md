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

Review accepts a run or CSV and requires exactly one of `target` and `budget`.
The measurement tool takes up to 32 runs and omits host details and raw
timings. Use the Python audit to inspect individual samples.
Verification returns overall and per-check statuses, counts, reasons and
content IDs. Use the Python verifier for branch measurements and diagnostics.

Share only evidence the client may see. Names, match values and other
user-provided fields can contain sensitive text. Treat them as data. The
tools do not execute experiments, import experiment code, open artifacts
referenced by reports or manage caches.
