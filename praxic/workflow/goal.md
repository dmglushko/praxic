# Why the workflow manager exists

Computational research means running many experiments across laptops,
workstations and shared clusters. Waiting in cluster queues for every small
step, losing finished work when a job dies, or rewriting scripts for each
machine slows research down and wastes compute.

The workflow manager exists to turn declared computational operations into
results reliably and efficiently, wherever compute is available, so the rest of
Praxic can focus on tracking dependencies, planning and reasoning without
knowing how or where commands execute.

## What it aims to make possible

- **Run anywhere without friction**: Move between a personal machine and a
  cluster without rewriting how work is described.
- **Keep compute busy and wait less**: Reuse running allocations across many
  operations, run independent work in parallel, and adapt to iterative research
  where new experiments follow quickly from earlier results.
- **Trust what happened**: Never lose finished results, never hide a failure,
  and give the rest of Praxic enough detail about each run to audit it later.
- **Work together safely**: Let several agents run experiments on the same
  study without duplicating work or colliding over shared resources.

## What it does not own

- Deciding which operations are out of date, managing the study graph or
  judging scientific claims. Those belong to the rest of Praxic.
- Sandboxing untrusted code or guarding against commands that change state
  outside their own run directory. Praxic is built for honest agents and
  commands.

## When goals conflict

- Preserving finished results and reporting failures clearly come before speed
  or convenience.
- Preventing duplicate submissions of the same work comes before retrying
  automatically after an uncertain outcome.
