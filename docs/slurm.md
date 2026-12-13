# Running a Praxic pool on Slurm

For a typed `workflow.json` sweep, see [workflow arrays](slurm-workflow.md).
The pool commands below distribute stage requests from a Python experiment.

Render from the working directory where you normally run the experiment.
The command writes three Bash scripts to a new directory. It does not import
the experiment, create a pool or contact Slurm.

```sh
praxic slurm render examples/simulate.py --out jobs/trial \
  --run-id trial --cache-dir "$PWD/.praxic_cache" \
  --workers 4 --cpus 2 --mem 8G --time 02:00:00
```

[Machine settings](settings.md) can supply the shared cache path,
partition and account. The HPC profile supplies sample worker defaults.
Options on the command line take priority. Workers respect
`SLURM_CPUS_PER_TASK` even when the visible affinity mask is larger.

Use a fresh run ID in the cache. Supply `--partition NAME` and
`--account NAME` if required by your site. Add `--gpus 1` for one GPU per
worker. Names and run IDs accept ASCII letters, digits, underscores, dots
and hyphens, starting with a letter, digit or underscore. Memory accepts
positive integer MiB or a positive integer with a K, M, G or T suffix.
Use a positive Slurm time limit such as `02:00:00` or `1-00:00:00`.
Allow time for stages to finish. Workers start draining ten minutes before
the limit by default, so very short allocations may do no work.

## Review before submitting

* Check that the submission host and compute nodes see the same working
  directory, scripts, inputs, executables, Python environment and cache at
  the same paths. The CLI records the current interpreter unless you supply
  `--python PATH`. Use a trusted experiment with `experiment_main`.
* The [pool](execution.md) requires atomic hard links on shared storage.
  If advisory locks are unsuitable, set `PRAXIC_CACHE_LOCK_MODE=lockfile`
  before creating the cache and keep it consistent across jobs.
* Read `launch.sh` for the allocation options. It plans locally on the
  submission host, then uses the worker count printed by the planner,
  which can be smaller than `--workers`. Each array task runs one
  `worker.sh` with `srun`. Check CPU binding, GPU syntax and site limits.
  Keep plan resources and Slurm requests consistent when editing.
* `collect.sh` runs on one CPU with the same memory, time, account and
  partition, without a GPU request. Adjust the collection submission if
  the worker partition requires GPUs. The launcher uses `afterok` for
  the whole array and requests cancellation of invalid dependencies.

Once reviewed, launch and inspect the pool from the same environment.

```sh
jobs/trial/launch.sh submit
jobs/trial/launch.sh status
```

Record the printed array and collection IDs for queue checks. The scripts
submit from the generated directory, where Slurm normally writes its logs.
The collector saves the experiment under `jobs/trial/results/`. Successful
array exits can still leave an incomplete pool if workers drained. The
collector checks completeness before saving.

## Recovery

Check the queue and logs before retrying. An unexpected `sbatch --parsable`
reply can mean a job was accepted but its ID was unreadable. A failed
collection submission leaves the array running. The launcher never cancels
running jobs.

* If planning failed, correct the error and check whether the run ID was
  created. Use a fresh ID and output directory for a new plan.
* For an unfinished plan, first wait for or cancel **all** old jobs,
  including pending array tasks and collection. Run
  `jobs/trial/launch.sh resume` to prepare the existing pool and submit
  another array and collector. Praxic refuses to resume with live workers.
* For a complete pool with no pending collector, check any existing
  results and run `jobs/trial/launch.sh collect` to submit collection alone.
  Preserve existing results elsewhere before retrying. The scripts never
  request an overwrite.

## Python API

```python
from praxic.slurm import render_slurm

scripts = render_slurm(
    "examples/simulate.py", work_dir="/shared/project", cache_dir=".praxic_cache",
    run_id="trial", workers=4, cpus=2, mem="8G", time="02:00:00",
    gpus=0, account=None, partition=None, python="python3",
)
```

The result maps `launch.sh`, `worker.sh` and `collect.sh` to source strings.
The last four arguments shown are optional with the defaults above.
Resolve any machine-specific defaults in the caller. The renderer uses
the supplied absolute working directory for relative script and cache
paths and performs no filesystem or scheduler operations.
