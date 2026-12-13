# Approved local jobs over MCP

To prepare workflow jobs from a starter or a project, [preview and pin the files](approvals.md)
in Studio or from the terminal.

Keep `praxic-mcp` for read-only evidence review. Enable the separate
`praxic-jobs-mcp` stdio service only for a client allowed to spend the entire
approved budget. **Script planning and all execution run trusted code with
the server account's permissions.** Workflow planning only reads files and
validates declarations. This is not a sandbox. Trusted code can access the
environment, credentials, network and filesystem. Use a dedicated account
and external isolation or resource controls as needed. Keep the project,
manifest, interpreter, dependencies and output root under operator control.
An agent that can edit them or run shell commands can bypass these limits.

## Approve a job

Install `praxic[agents]` on Linux. For a small example, save this as `demo.py`
in a trusted project directory.

```python
from praxic import experiment_main

def experiment(run):
    return {"value": 2}

if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
```

Review the code and run `sha256sum demo.py`. Write `jobs.json` yourself in the
same directory, using the digest of the exact reviewed bytes. This example
assumes LF line endings and a final newline.

```json
{
  "version": 1,
  "jobs": {
    "demo": {
      "script": "demo.py",
      "sha256": "2c67829006a6f43a966dc675fe0e76118a85535a6d073a7d34186103cc1a4dd3",
      "files": {},
      "cores": 1,
      "timeout": 30,
      "max_new_stage_executions": 2,
      "max_runs": 1,
      "max_plans": 3
    }
  }
}
```

Every field is required. Unknown and duplicate keys are rejected. Each job
approves one script or one typed workflow. For scripts, map every additional file in `files`
(such as a local helper or input) to its lowercase SHA256 digest. Use an empty
object only when there are no additional pins. Paths are relative to the real
manifest's parent directory. Use regular files without symlinks or parent
traversal. The server verifies all pins at startup and the selected job's
pins before every new launch. Keep files immutable during service. Checks
cannot prevent changes between hashing and use or discover unlisted imports.
The manifest is loaded at startup. Stop the service to revoke approval.
The child ignores automatic Praxic configuration files, inherited Praxic
profile and core preferences, and the parent's Praxic cache settings. It
runs with a cache under the output root. Dependencies and other environment
variables remain the operator's responsibility.

From the project directory, create an empty private local directory and
configure your MCP client to start the second command with these arguments
and a trusted working directory. Scripts inherit the working directory.

```sh
mkdir -m 700 results
praxic-jobs-mcp --manifest "$PWD/jobs.json" --output-root "$PWD/results"
```

## Approve a typed workflow

Use `workflow` in place of `script`. For example, copy `workflow.json` and
the `smooth`, `score` and `data` directories from [the module example](../examples/modules)
into a clean `graph/` next to `jobs.json`. Review the files and verify their
digests with `sha256sum graph/workflow.json graph/{smooth,score,data}/*`.
This manifest approves those exact bytes.

```json
{
  "version": 1,
  "jobs": {
    "signal": {
      "workflow": "graph/workflow.json",
      "sha256": "978f56ac4c73eb7ec2365c9b1578b56cd74cd1e8ddb4d8e60fcc556ed9241c29",
      "files": {
        "graph/smooth/module.json": "162231f0ea04516fa79d342da37f7cfea9723556c11d2dc379d803a55b7304b8",
        "graph/smooth/smooth.py": "6fff40d17293a1c4e4b6bafbb96768df822e1d582ce0007d1d21731a5dd6486e",
        "graph/smooth/series.py": "a6612206bacdd64da0074f0cfab135df5a2a297ce0ab8b8a70e9f5e60625eb39",
        "graph/score/module.json": "a294c1d52a8c0f6ab3404043682e6826e2d8ca16b5db7a04b9079bd4c0949bf2",
        "graph/score/score.py": "bfadfc85733c157a486b2bd9963fadcd6e61784c3e445515f6333f99eb70a409",
        "graph/data/signal.csv": "2e9fffbab6474b2c8655d7f6eaecbaf8ba66a40062b41fc3fdaaf961d90a4e18",
        "graph/data/clean.csv": "f2c363a8f83f466cb19f06b3bbc394b1eafaf5ece43f93bf045e8d524f773b30"
      },
      "cores": 2,
      "timeout": 60,
      "max_new_stage_executions": 12,
      "max_runs": 2,
      "max_plans": 3
    }
  }
}
```

The top-level job digest covers `workflow.json`. Use paths relative to
`jobs.json` for every pin. Include each referenced `module.json`, entry,
declared `code` file and external input exactly once in `files`. The server
checks the inventory and the typed graph at startup and before charging a
new request. Extra claims, links (including hard links), missing files and
unexpected directory entries such as `__pycache__` invalidate approval.
Keep the directory dedicated to the workflow. When `workflow.json` sits
directly beside `jobs.json`, the policy file and a direct child output
directory are excluded from the inventory. Use separate graph directories
for mixed script and workflow policies.

Approval covers the declared files on disk. It does not freeze them during
execution, inspect arbitrary imports outside the graph, or pin installed
dependencies. Keep code, data and the Python search path under operator
control for the lifetime of the service.

## Tools and limits

- `list_jobs()` shows approved names, job kinds, settings and remaining attempts.
- `plan_job(job="demo", request_id="p1")` spends one plan on a count estimate.
  Script estimates may be partial. A workflow plan returns `nodes` and
  `branches` without importing module code, probing the cache or starting stages.
- `execute_job(job="demo", request_id="r1")` spends one run. A plan is optional.
  Responses include status, available counts and the relative report name
  when available. Workflow runs use the server interpreter and the
  `workflow run --json --summary-only` CLI with the approved core and stage
  limits. `cached` counts cache hits and `executed` counts cache misses.
  Diagnostics, scalar rows, raw outputs and absolute paths stay local.

Names and IDs start with an ASCII letter or digit and permit letters, digits,
underscores and hyphens up to 64 characters. No tool accepts paths, commands,
arguments or limit overrides. Use a fresh ID for each intended action. Retry
with the same ID after a disconnect. Completed attempts replay the saved
summary, even after restart. Reusing an ID for another action or job returns
`request_conflict`. A `busy`, `pin_mismatch` or `limit_reached` refusal spends nothing.

`timeout` is a finite positive number of seconds for each subprocess launch.
Passive workflow validation runs in the server outside this timeout.
`cores` is the positive integer passed to the Praxic execution scheduler.
`max_new_stage_executions` caps new stage requests per run, including failed
starts. Warmups and repeats can start several processes per request. These
settings do not enforce OS CPU, memory, process or disk quotas. Counts are
nonnegative integers. Zero disables the corresponding allowance. All integer
limits except timeout are at most 2147483647.

## State and recovery

One server locks the output directory and admits one launch at a time. Jobs
share a cache under that root. Keep jobs in the same trust domain. The local
SQLite ledger binds the root to the project path and manifest contents.
Reservations commit before launch. Timeouts, failures and cancellations cost
an attempt. Runs use fresh `run-N` directories numbered across all requests,
including plans. Existing directories are never reused.

Cancelling an active MCP request stops a script plan, script run or workflow
run. The server signals the launch process group and stops tracked parallel
stage groups. Other calls return `busy` until cleanup and ledger recording
finish. Retry with the same ID to read the saved `cancelled` status or the
result if the job finished first. Already written files and cache entries
can remain. Code that starts an untracked session can escape cleanup.

Preserve the complete root across restarts. A new empty root grants a fresh
budget. If a reservation has no recorded outcome, `unresolved` blocks new
launches. A child may still be running. Stop the service, check processes
and outputs, and reconcile spent attempts before explicitly approving a new
root with any remaining allowance. Never delete the ledger to retry a job.
