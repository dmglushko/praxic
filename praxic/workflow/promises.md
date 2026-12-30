# What the workflow manager promises

Why this module exists is in [its goal](goal.md).

Serves: `current-means-current`, `no-repeated-work`, `run-anywhere`,
`supported-environments`, `no-silent-failure`, `doubts-are-shown`, and the planned
`build-on-unfinished-work`, `safe-together` and `results-choose-next-steps`.

## Current

### Running operations

**dependency-order**: Operations can depend on outputs of earlier operations in
the same batch. Each starts only once its inputs are ready. If one fails, only
what needs its output is blocked, and independent operations still run.

**parallel-work**: Independent operations can run at the same time when resources
allow, whether you requested them together or separately. They never reserve more
cores, memory or GPUs than their worker has, and each is stopped at its time limit.

### Worker pools

A pool is one method of running work. Others can be added beside it.

**worker-pool**: You can keep a local worker or one or more Slurm jobs open and
give them more work while they run, including corrected operations, without
queueing again. One pool can mix workers of different sizes, such as CPU and GPU
jobs. If no worker could run an operation, it is refused before any job is queued,
and you see what is missing. You can close a pool, which lets accepted work finish.

### Seeing what happens

**inspect-runs**: You can see what is queued, running, finished, failed or
blocked, and collect finished results before the rest ends. Every run that
finishes has its logs and execution details, such as exit status, timing, resource
usage and where it ran. Before submitting to Slurm, you can see exactly which jobs
would be requested.

### When things go wrong

**finished-work-survives**: You can cancel an active run or batch. After that, or
after a crash of a worker or launcher, results that already finished can still be
collected. If a worker is lost, remaining workers that fit take over its unfinished
operations.

**queued-once**: The same operation is never submitted twice at the same time,
even across concurrent callers or when a submission reply is lost. This holds
while all changes to a study come from one host at a time. If Praxic cannot tell
whether earlier work ended, it says what is missing, you can confirm the end
yourself, and other work you name can continue meanwhile.

## Planned

**machine-presets**: You can adapt Praxic to a specific machine or cluster, save
that as a preset and use it in any study.

**failure-files**: You can name files to keep when a command fails. They are
returned with the failure and never count as results.

## Left open

- Default resource limits when an operation does not specify them.
- The order in which ready operations run.
- How workers coordinate internally and how batch state is stored on disk.
- How running jobs learn of newly added operations.
