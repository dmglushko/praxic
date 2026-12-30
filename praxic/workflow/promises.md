# What the workflow manager promises

Why this module exists is in [its goal](goal.md).

Serves: `current-means-current`, `no-repeated-work`, `run-anywhere`.

## Current

### Environments and operations

**supported-environments**: Runs on Linux machines (laptop, workstation, server
or WSL) and Linux clusters with Slurm (single or multi-node), with Python 3.11
or newer.

**portable-operations**: You describe an operation once by its command,
declared inputs, declared outputs and optional resource needs (cores, memory,
GPUs, nodes, MPI ranks and a time limit), and the same description runs locally
or on Slurm without rewriting it, as long as the target has enough resources.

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
If an added operation needs a result from an earlier batch, collect that result
first. You can correct and rerun a collected operation while others continue.
If the workers stop early, collection tells you which accepted operations did
not finish.

**mixed-worker-sizes**: One Slurm submission can combine workers of different
sizes, such as CPU and GPU jobs, so different kinds of operations share one
workflow. An operation runs only on a worker with enough cores, memory, GPUs and
nodes. If no single worker could run it, the request is refused before any job
is queued and says what is missing. If all suitable workers are lost, collecting
shows which operations did not run and why. Once the pool has ended, you can
submit them again without repeating finished work.

**parallel-within-resources**: Independent operations run in parallel when
resources allow. Operations running together never reserve more cores, memory
or GPUs than their worker has; each worker assigns its cores and GPUs
exclusively, so its operations do not collide on them, and an operation is
stopped at its time limit.

**mid-batch-reuse**: The caller can attach known input-to-result matches to an
operation. Once upstream outputs are ready, if the actual runtime inputs match
one of them, the worker reuses that result instead of running the command,
unless a fresh run was requested.

### Results, status and control

**run-logs**: Every run returns its logs and execution details (such as exit
status, timing, resource usage and where it ran) so the rest of Praxic can
record and audit what happened.

**results-and-status**: While a batch is running, you can inspect what is
queued, running, finished, failed or blocked, and collect finished results
without waiting for the rest of the batch to end. Before submitting to Slurm,
you can see exactly which jobs would be requested.

**cancel-and-preserve**: You can cancel an active run or batch to stop its
jobs. After a cancellation or a crash of a worker or launcher, results that
already finished stay intact so they can still be collected.

### Safety and failure handling

**worker-failover**: If a worker dies or is preempted while other workers are
still running, another worker takes over its unfinished operations without
restarting the whole batch. An operation whose workers keep vanishing is
reported as failed after a bounded number of attempts.

**queued-once**: The same operation is never queued or started twice at the same
time, even across concurrent callers or when a submission reply is lost. This
holds while all changes to a study come from one host at a time.

**proven-end**: A worker pool counts as ended only when there is evidence that
all its workers have stopped. No single missing message can block this. If
Praxic cannot tell, it says what is missing and how to resolve it, and other
work you name can continue, unless Praxic cannot read which work the pool holds
or another host is running local work in the study. You can always release the
pool by confirming that everything has stopped, even if Slurm cannot be
reached. Only a worker that Praxic can see is still running prevents this.

**concurrent-batches**: Multiple independent batches for different operations
can be submitted, run and collected at the same time on the same study without
interfering with each other.

**contained-failure**: A failed operation blocks only what needs its output;
independent operations still run.

**no-silent-failure**: You learn which operations failed or did not run, with
the error and the log of each failure, and those reports are not lost when a
batch ends. One answer tells you whether everything in a pool succeeded,
including work added later.

## Planned

**dynamic-expansion**: Running workflows can introduce follow-up operations
based on intermediate results, enabling adaptive loops (such as mesh
refinement) without a separate local driver waiting on each round.

**add-dependent-work**: You can add an operation that needs the result of work
still queued or running in the same pool. It uses the result of exactly that
attempt, and is reported as blocked if the attempt fails.

**one-writer**: If a second host tries to change a study while another is
changing it, it is refused before anything is written and told which host is in
charge.

**failure-files**: You can name files to keep when a command fails. They are
returned with the failure and never count as results.

**optional-run-logs**: Callers can disable collecting extra logs or execution
details when they are not needed (for example, to reduce overhead).

## Left open

- Default resource limits when an operation does not specify them.
- The order in which ready operations run.
- How workers coordinate internally and how batch state is stored on disk.
- How running jobs learn of newly added operations.
