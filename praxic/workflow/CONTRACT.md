# Workflow manager

Runs operations and returns their results. The rest of Praxic decides which
operations need to run.

Serves: current-means-current, no-repeated-work, run-anywhere.

## Where it runs

- Linux computers with Python 3.11 or newer, such as a laptop, workstation,
  server or WSL.
- Linux clusters with Slurm and Python 3.11 or newer, on one or several nodes.

## What you give it

- **Operations**: a command, its inputs and its outputs.
- **Resources**, all optional: cores, memory, GPUs, nodes, MPI ranks and a time limit.
  By default an operation gets one core for one hour.

## What it allows

**same-operations-everywhere**: The same operation runs on a computer or on Slurm
without describing it again, if the computer is large enough.

**pull-execution**: You start one or more Slurm jobs, and each takes the next
operation that is ready and fits, until none are left.

**add-while-running**: You can add operations at any time, and running jobs pick
them up.

**parallel-when-possible**: Independent operations run at the same time if there
is room.

**results-as-they-finish**: You can collect finished results while the rest runs.

**stop-and-continue**: After you cancel or something crashes, finished results
stay, and the next start runs only what is missing.

**reuse**: If an operation already ran with the same inputs, you get that result and
it does not run again, unless you ask for a fresh run.

## What you can count on

**only-declared-inputs**: An operation starts in its own directory with only the
files and settings declared for it.

**resources-respected**: Operations that run together never reserve more than their
job has, and an operation is stopped at its time limit.

**queued-once**: The same operation is never queued twice at the same time.

**contained-failure**: A failed operation stops only what needs its output.

**no-silent-failure**: You learn which operations failed or did not run, with the
error and the log of each failure.

An operation can start again if its job disappears, so it must not change anything
outside its directory.

## Left open

- The order of operations that are ready.
