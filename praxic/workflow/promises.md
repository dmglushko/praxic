# What the workflow manager promises

Why this module exists is in [its goal](goal.md).

Serves: `current-means-current`, `no-repeated-work`, `run-anywhere`,
`supported-environments`, `no-silent-failure`, and the planned
`build-on-unfinished-work`, `safe-together` and `results-choose-next-steps`.

## Current

### Operations

**dependency-order**: Operations in a batch can depend on outputs of earlier
operations in the same batch. An operation starts only after all of its
upstream inputs are ready.

### Execution and resources

**worker-pool**: You can start a local worker or one or more Slurm jobs. Each
worker keeps taking ready operations that fit its free resources, so work does
not wait in the queue one operation at a time. When all accepted work is
finished, the pool stays open for the idle time you chose, zero by default, and
then closes for all workers. You can also close it yourself, which stops
additions and lets accepted work finish.

**add-while-running**: While a worker pool is open, you can add operations that
fit its workers, and the same workers run them without another job submission.
You can correct and rerun a collected operation while others continue.

**mixed-worker-sizes**: One Slurm submission can combine workers of different
sizes, such as CPU and GPU jobs, so different kinds of operations share one
workflow. If no single worker could run an operation, the request is refused
before any job is queued and says what is missing.

**parallel-within-resources**: Independent operations run in parallel when
resources allow. Operations running together never reserve more cores, memory
or GPUs than their worker has; each worker assigns its cores and GPUs
exclusively, so its operations do not collide on them, and an operation is
stopped at its time limit.

### Results, status and control

**run-logs**: Every run that finishes returns its logs and execution details
(such as exit status, timing, resource usage and where it ran) so the rest of
Praxic can record and audit what happened.

**results-and-status**: While a batch is running, you can inspect what is
queued, running, finished, failed or blocked, and collect finished results
without waiting for the rest of the batch to end. Before submitting to Slurm,
you can see exactly which jobs would be requested.

**cancel-and-preserve**: You can cancel an active run or batch to stop its
jobs. After a cancellation or a crash of a worker or launcher, results that
already finished stay intact so they can still be collected.

### Safety and failure handling

**worker-failover**: If a worker dies or is preempted while other workers are
still running, another worker that fits takes over its unfinished operations
without restarting the whole batch. If a silent worker was still alive, the
operation may run twice, but only one result counts. An operation whose workers
keep vanishing is reported as failed after a bounded number of attempts.

**queued-once**: The same operation is never submitted twice at the same time,
even across concurrent callers or when a submission reply is lost. This holds
while all changes to a study come from one host at a time.

**proven-end**: A worker pool counts as ended only with evidence that its workers
stopped. If Praxic cannot tell, it says what is missing and how to resolve it,
and other work you name can continue meanwhile. You can release the pool by
confirming that its workers stopped, even if Slurm cannot be reached, unless
Praxic sees one still running.

**concurrent-batches**: Multiple independent batches for different operations
can be submitted, run and collected at the same time on the same study without
interfering with each other.

**contained-failure**: A failed operation blocks only what needs its output;
independent operations still run.

## Planned

**failure-files**: You can name files to keep when a command fails. They are
returned with the failure and never count as results.

## Left open

- Default resource limits when an operation does not specify them.
- The order in which ready operations run.
- How workers coordinate internally and how batch state is stored on disk.
- How running jobs learn of newly added operations.
