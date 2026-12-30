# What Praxic promises

Why Praxic exists is in [the goal](goal.md).

A researcher here is an agent or a person. Tests and module promises refer to a
project promise by its name.

## Current

**complete-record**: The whole study is one record, from the data and programs
through computations, judgments and proofs to the conclusions. Every step and result
has its place in it, before it ran and after its file is deleted. If I say that
measurements are repeats, they stay separate, even with equal values.

**trace-both-ways**: For any result I see everything it rests on, or the claim that
stands in for it. For anything that changes or turns out to be wrong, I see
everything it affects.

**current-means-current**: If a result is shown as current, running everything
again would give the same result, apart from differences my claims allow. This
holds if all inputs are declared, programs repeat their results and claims are
true.

**open-assumptions**: I can state an assumption, see what relies on it, and
withdraw it later.

**no-repeated-work**: I never wait for a computation that was already done under
the same conditions, and a change only repeats the work it affects.

**run-anywhere**: I describe a step and the resources it needs once. It runs on my
machine or on a Slurm cluster, and its results join the same record.

**supported-environments**: Praxic runs on Linux machines (laptop, workstation,
server or WSL) and Linux clusters with Slurm (one or several nodes), with
Python 3.11 or newer.

**no-silent-failure**: I learn which operations failed or did not run, with the
error and the log of each failure, and those reports are not lost when a batch
ends. One answer tells me whether everything in a pool succeeded, including work
added later.

**doubts-are-shown**: If Praxic knows a reason to doubt an answer it gives me, the
answer says so and names what is affected. This includes a reused GPU result from a
different or unknown partition than the one I asked for, progress that may be out of
date, a job whose end is unknown, and values that a table cannot show. Such doubts
are only raised about what I asked for.

**proofs-show-their-basis**: I can use results in Lean, and see which results,
lemmas and axioms a proof used without listing them.

**another-agent-continues**: An agent that knows only the study can continue the work.
No test can decide this. The [field studies](../examples/field_studies/README.md)
judge it.

## Planned

**results-choose-next-steps**: I can describe how results decide what to compute
next, and the study continues without me. For every step I can see which result and
which rule led to it. If that choice no longer holds, what relied on it is no longer
current.

**build-on-unfinished-work**: I can start work that needs results still being
computed. If such a result fails or changes, I see what did not run or is no
longer current.

**safe-together**: Several agents can work on one study from different machines
without damaging it or losing each other's work. A change that cannot be made
safely now is refused before anything is written, and says why.

**losses-are-shown**: If a change would make existing results lose their names, I
see which ones before it happens.

**independent-review**: I can give a reviewer a small copy of selected results
with the evidence behind them. They can check it without my study, and it says
what is missing.
