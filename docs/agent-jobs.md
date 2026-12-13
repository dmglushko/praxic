# Approved local jobs over MCP

Keep `praxic-mcp` for read-only evidence review. Enable the separate
`praxic-jobs-mcp` stdio service only for a client allowed to spend the entire
approved budget. **Both planning and execution run trusted Python with the
server account's permissions.** This is not a sandbox. Scripts can access the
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
approves one Python script. In `files`, map every additional required file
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

## Tools and limits

- `list_jobs()` shows approved names, execution settings and remaining attempts.
- `plan_job(job="demo", request_id="p1")` spends one plan on a count estimate.
  Praxic prevents managed stage starts during planning. Estimates may be partial.
- `execute_job(job="demo", request_id="r1")` spends one run. A plan is optional.
  Responses include status, available counts and the relative report name
  when available. Diagnostics, raw outputs and absolute paths stay local.

Names and IDs start with an ASCII letter or digit and permit letters, digits,
underscores and hyphens up to 64 characters. No tool accepts paths, commands,
arguments or limit overrides. Use a fresh ID for each intended action. Retry
with the same ID after a disconnect. Completed attempts replay the saved
summary, even after restart. Reusing an ID for another action or job returns
`request_conflict`. A `busy`, `pin_mismatch` or `limit_reached` refusal spends nothing.

`timeout` is a finite positive number of seconds passed to both launch calls.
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
Reservations commit before launch. Timeouts, failures and interruptions cost
an attempt. Runs use fresh `run-N` directories numbered across all requests,
including plans. Existing directories are never reused.

Preserve the complete root across restarts. A new empty root grants a fresh
budget. If a reservation has no recorded outcome, `unresolved` blocks new
launches. A child may still be running. Stop the service, check processes
and outputs, and reconcile spent attempts before explicitly approving a new
root with any remaining allowance. Never delete the ledger to retry a job.
