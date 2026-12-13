# Launch a trusted experiment

Both commands run Python with your account's permissions, including during planning.
Use only trusted scripts. There is no sandbox. The launcher uses the current Python
interpreter and working directory, passes arguments directly without a shell, and
does not retry a failed run.

From the repository root, try the quadrature example with a new output directory.

```console
praxic plan examples/quadrature.py --select case=x4 --json
praxic run examples/quadrature.py --select case=x4 --out runs/x4 --cores 2 --max-new-stage-executions 8 --timeout 120 --json
```

The script must accept the usual `experiment_main` arguments. For example, end it with

```python
if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
```

## Read a plan

`plan` calls the script with `--count --json`. It reports the branches reached,
stage requests, shared requests, cache hits, estimated new requests and warnings.
A dry run may stop at a read of an unavailable stage output. Later comparisons
can add branches and stages. A provisional request can also turn out to be cached
or shared. **The plan is an estimate, even when it reports zero new requests.**
Check `partial` and `warnings` before using it. Planning does not reserve a budget.

Both commands support the following options.

- Repeat `--select NAME=LABEL` to accept several labels for one choice. Different
  names must all match.
- `--max-branches N` limits the number of branches reported or run. Selection and
  branch limits mark the evidence partial. Discovery can inspect more paths.
- `--cache DIR` sets the default cache directory for this invocation. A conflicting
  explicit script cache raises an error. Omitting it preserves the script's defaults.
- `--timeout SECONDS` sets a positive wall-clock limit for the script. On timeout
  Praxic terminates its process group and stops tracked parallel stage groups.
  Code that detaches into separate sessions can escape this cleanup.
- `--json` prints one result object. Check `ok` and `status`. A script error,
  timeout or exhausted budget gives a nonzero exit code.

## Bound a run

`run` requires `--out NEW_DIR` and refuses existing paths, including empty
directories and dangling symlinks. `--cores N` overrides the script's local
core count. Omit it to use the normal script and Slurm defaults.

`--max-new-stage-executions N` caps new local stage requests across all branches.
Zero allows cache hits only. The standard local executor reserves a slot just
before the first process start, including for adaptive stages. Failed starts
consume a slot. Cache hits and requests served by another branch are free.
Each charged request can start several processes for warmups and repeats.
The cap does not cover arbitrary Python work, subprocesses launched by the script
itself, or nested experiments inside a stage. Custom executors are refused with
this option.

A refusal stops the run and reports `budget_exceeded`. Other work in flight can
be cancelled. Completed cache entries and files already written can remain after
an error or timeout. Use a fresh output directory for another attempt.

## Python API

```python
from praxic.launch import plan_script, run_script

options = dict(select={"case": "x4"}, cache=".cache/praxic", timeout=120)
plan = plan_script("examples/quadrature.py", **options)
if plan["ok"]:
    result = run_script("examples/quadrature.py", out="runs/x4-python",
                        cores=2, max_new_stage_executions=8, **options)
    print(result["report"] if result["ok"] else result["error"])
```

Both functions return the same dictionaries as the JSON commands. Invalid options
raise `ValueError`. Filesystem and process startup errors can raise `OSError`.
A successful run includes the saved report path, branch count and executed,
cached and reused request counts. With a budget, `new_stage_executions` reports
reservations when the script returned control to the launcher.

Both functions accept a `threading.Event` as the optional `cancelled` argument.
Set the event to prevent a pending launch or stop a running script with the
same process group cleanup used for timeouts. A cancelled call returns
`ok=False` and `status="cancelled"`.
