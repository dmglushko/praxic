# Workers

A worker is a process that takes commands from a batch and runs them until none
are left. It runs on this machine or as a Slurm job, and several can share a batch.
The rest of Praxic creates the batch and collects the results.

Serves: current-means-current, no-repeated-work, run-anywhere.

## Promises

**only-declared-inputs**: A command starts in an empty directory with only its
declared inputs. Example: a program imports a helper file that nobody declared,
and fails.

**one-result**: However many workers share a batch, each command gives one
result.

**finished-work-stays**: A finished result survives when a worker or the program
that started it dies, and other workers take over the rest.

**within-limits**: Commands that run together never ask for more cores, memory
or GPUs than the worker has.

**contained-failure**: A failed command stops only what needs its output, and
reports why.

## When things go wrong

- A failed command keeps its error and the end of its log, and is not repeated by
  itself.
- A command that loses its worker three times counts as failed. So a command may
  start more than once, and must not change anything outside its directory.

## Left open

- The order of commands that are ready, and the files inside a batch.
- Commands that use more memory than they asked for.
- Access to absolute paths, installed programs and the network.
