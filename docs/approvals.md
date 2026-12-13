# Prepare an approved workflow

Use these local operator commands on Linux with a regular Praxic install.
Neither command requires MCP or Studio. They read and validate declarations
without importing module code, running jobs, consuming allowances or creating
server state.

## From the workflow window

Save the workflow. Choose **Workflow** and **Prepare agent job**.
Check the files to be copied and select **Include declared raw data**
only when you are permitted to do so. The initial limits allow one plan
and zero executions. To permit runs, explicitly enable execution and
choose run and stage allowances. **Create private copy** checks the
reviewed inventory again and creates the folder. It starts no jobs or
servers. Review the files on disk before enabling an agent.

## Create and review a plan-only copy

From a trusted working directory, create a starter and inspect its
`workflow.json`, data and module files before copying them.

```sh
praxic new demo
praxic approval preview demo --json
praxic approval prepare demo/workflow.json --name demo --out approved --include-inputs
praxic approval check approved/jobs.json --json
```

To require the exact previewed files, pass the `inventory_sha256` value
from the preview as `--expect-inventory HASH` to `prepare`. The digest
covers the inventory and file contents. Review the job allowances separately.

**The copy includes raw data.** Every declared input must be available locally
and requires explicit consent with `--include-inputs`. A declaration can name
sensitive files even when their names look harmless. Check every declaration,
including unused inputs and module code. Keep the copy private.

The output directory must be new and its parent must exist. Praxic creates
`jobs.json` and a `graph/` directory containing only `workflow.json`, the
declared inputs, module manifests, entry points and declared code. The
starter's README, review protocol, project settings and unlisted helpers stay
behind. Project handoff rules reject links, traversal, reserved paths and
conflicting declarations. Preparation accepts a workflow file or its directory.
There is no script discovery or option to add arbitrary files.

## Set a budget

| Option | Default | Scope |
| --- | ---: | --- |
| `--cores` | 1 | CPU allocation per run |
| `--timeout` | 60 | Wall time in seconds per run |
| `--max-new-stage-executions` | 0 | New stage executions per run |
| `--max-plans` | 1 | Total plans in the server ledger |
| `--max-runs` | 0 | Total runs in the server ledger |

For one execution of reviewed code, prepare a separate copy with explicit
limits. A zero stage budget alone does not disable execution. Keep
`--max-runs 0` for plan-only workflows.

```sh
praxic approval prepare demo/workflow.json --name demo --out runnable \
  --include-inputs --cores 1 --timeout 60 --max-new-stage-executions 8 \
  --max-plans 1 --max-runs 1
praxic approval check runnable/jobs.json
```

Review the copied bytes, SHA-256 pins and limits before serving.
`check` validates the manifest and files on disk, including existing script
jobs. It reports configured limits, without inspecting remaining allowances
or checking an output root. Missing, changed or unexpected workflow files
fail validation. Changes in the original project leave the copy unchanged.
Prepare a fresh directory to review a revision.

**SHA-256 checks integrity only.** Execution and script planning run trusted
code with the server account's permissions. The limits provide no sandbox.
Keep the manifest, files, dependencies and state under operator control and
immutable to the client. Only the operator chooses which manifest to serve.
The [jobs service](agent-jobs.md) exposes no approval tool. Follow its setup
instructions with the reviewed manifest and a separate private state directory.
A fresh ledger grants the full allowances again.

## Python

```python
from praxic.approvals import check_approval, prepare_approval

result = prepare_approval("demo/workflow.json", out="another-copy", name="demo",
                          include_inputs=True, cores=1, timeout=60,
                          max_new_stage_executions=0, max_plans=1, max_runs=0)
print(result["inputs"])
print(check_approval(result["manifest"])["jobs"])
```

Both commands accept `--json`. Successful results include `status`, the absolute
`manifest` path, a `jobs` list with file counts and limits, and a `trust`
warning. Preparation also lists copied `inputs` relative to the workflow.
