# What Praxic promises

Why Praxic exists is in [the goal](goal.md).

A researcher here is an agent or a person. Tests and module promises refer to a
project promise by its name.

## Current

**complete-record**: The whole study is one record, from the data and programs
through computations, judgments and proofs to the conclusions. Every step and result
has its place in it, before it ran and after its file is deleted. Independent
measurements stay separate, even with equal values.

**trace-both-ways**: For any result I see everything it rests on, and for
anything that changes or turns out to be wrong, everything it affects.

**current-means-current**: If a result is shown as current, running everything
again would give the same result. This holds if all inputs are declared,
programs repeat their results and claims are true.

**open-assumptions**: I can state an assumption, see what relies on it, and
withdraw it at any time.

**no-repeated-work**: I never wait for a computation that was already done under
the same conditions, and a change only repeats the work it affects.

**run-anywhere**: The same step runs on my machine or on a Slurm cluster without
describing it again, and its results join the same record.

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

**independent-review**: I can give a reviewer a small copy of selected results
with the evidence behind them. They can check it without my study, and it says
what is missing.
