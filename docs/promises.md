# What Praxic promises

Why Praxic exists is in [the goal](goal.md). Module promises live next to their
code:
- [graph](../praxic/graph/promises.md): provenance, freshness, bounded claims,
  and atomic updates
- [workflow manager](../praxic/workflow/promises.md): running work, worker
  pools, failover, logs, previews, and failure files

A researcher here is an agent or a person. Tests and module promises refer to a
project promise by its name.

## Current

### Record, tracing, and proofs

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
withdraw it later. An assumption excuses an input only for the outputs, program
and command it was made for, and never for its own evidence.

**proofs-show-their-basis**: I can use results in Lean, and see which results,
lemmas and axioms a proof used without listing them.

### Running and reusing work

**no-repeated-work**: I never wait for a computation that was already done under
the same conditions, and a change only repeats the work it affects.

**run-anywhere**: I describe a step and the resources it needs once. It runs on my
machine or on a Slurm cluster, and its results join the same record.

**build-on-unfinished-work**: I can start work that needs results still being
computed. If such a result fails or changes, I see what did not run or is no
longer current.

**results-choose-next-steps**: I can describe how results decide what to compute
next, and the study continues without me. For every step I can see which result and
which rule led to it. If that choice no longer holds, what relied on it is no longer
current.

**supported-environments**: Praxic runs on Linux machines (laptop, workstation,
server or WSL) and Linux clusters with Slurm (one or several nodes), with
Python 3.11 or newer.

### Honesty and handoff

**no-silent-failure**: I learn which operations failed or did not run, with the
error and the log of each failure, and those reports are not lost when a batch
ends. One answer tells me whether all work in a submission succeeded, including
work added later.

**doubts-are-shown**: If Praxic knows a reason to doubt an answer it gives me, the
answer says so and names what is affected. This includes a reused GPU result from a
different or unknown partition than the one I asked for, progress that may be out of
date, and a job whose end is unknown. Such doubts are only raised about what I asked
for.

**tagged-data**: I can tag data in my own terms without affecting results or
reuse. Queries, views, and actions can select or filter data by combining my
tags and Praxic's own states with logical operations. I can mark tags as hidden
by default in views and override that in any query, and any answer with hidden
items says so.

**another-agent-continues**: An agent that knows only the study can continue the work.
No test can decide this. The [field studies](../examples/field_studies/README.md)
judge it.

**parts-stand-alone**: I can take any results out of a study, with everything they
rest on, as a study of their own. Someone can check it, continue it or bring it into
another study, and it says what is missing.

**safe-together**: Several agents can work on one study from different machines
without damaging it or losing each other's work. A change that cannot be made
safely now is refused before anything is written, and says why.

**import-again**: I can copy another study into mine and work on the copy. When I
import it again, its changes arrive and mine stay. I am told if both changed the same
thing, and what is gone there but still here. I can also discard my changes and get
exactly what the other study has now. Neither changes my work outside the copy.

**nothing-disappears**: Every run stays findable with its record and logs until I
remove it, including failed runs and results that were replaced. The files they left
stay too, up to a size limit I can set, and I see which ones were dropped. None of
them ever count as current results.

## Planned

### Adapting and checking runs

**machine-adapters**: If Praxic does not support my machine or cluster, I can write
an adapter for it without changing Praxic, and use it in any study.

**discover-outputs**: I can run an operation without naming every output file up
front, and Praxic discovers and records the files it creates or changes.

**verify-declared-inputs**: I can opt into running or checking operations under
strict isolation so that relying on undeclared files or environment settings
fails instead of silently succeeding. This is not the default.
