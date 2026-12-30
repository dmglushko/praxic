# What Praxic is for

Lean and AI together have done wonders in mathematics. AI can search for
proofs freely, make mistakes and try again, because Lean checks every step.

Praxic aims to bring the same power to computational research.
An AI agent should be able to run experiments, track where every result
comes from, and build arguments on those results that a machine can check.
The focus is to enhance "honest" agents, not to prevent "dishonest"  from cheating

The [promises](promises.md) say what a researcher can rely on. Module goals live
next to their code: [graph](../praxic/graph/goal.md) and
[workflow manager](../praxic/workflow/goal.md).

## One logical graph

What does this conclusion depend on? If we change an input, which results
should we reconsider? An agent should be able to answer both questions
from the same graph.

The graph connects **data** through **operations**. The basic computational
operation is `Execute`. The program itself is data. So are its inputs and
any settings or parts of its environment that can affect the result.

For example, one `Execute` takes a compiler, source and flags and produces a
solver binary. Another takes that binary, a mesh and parameters and produces
a solution. A third runs a proof checker on the same binary, a specification
and a proof. Changing the binary affects both the computation and the check.
Finding a flaw in the proof affects our justification for trusting the
solution without changing its numerical value.

By default, we reconsider every result downstream of a changed input.
An agent might assume that the version of a logging library cannot affect
the numerical solution. The graph records that exception as a claim that
stands in for this input. A check of the log format may still depend on
the exact same version.

Some conclusions cannot be computed. A judgment is an operation too. It takes
the evidence and the written reasoning, and produces a claim. If the evidence
changes, someone has to look again.

Research often decides its next step from a result. That choice belongs in the
graph too: what was chosen, from which evidence and by which rule.

## Execution and storage

The graph describes dependencies even before the first run. A result keeps
its place in the graph when its cached value is gone. Two independent
measurements keep their own identities even if their values are identical.

We start with deterministic computations. When an agent asks for a value,
the workflow manager can reuse a checked copy or obtain the inputs and run
the specified program. It chooses where and when to run it within the
conditions the computation requires. We keep the history of attempts and
machine assignments separately so an agent can inspect what happened.

## What trust means here

A machine can check that a conclusion follows from its premises, and that
the recorded data matches the recorded runs. It cannot check that a model
describes reality or that an experiment was well designed.

Those judgements remain assumptions, and Praxic makes them explicit. A path
through the graph tells us what to check. To rely on a conclusion, we need
to know which checks passed, what they established and what we still have
to take on trust. An agent should be able to hide familiar assumptions
in a view without changing which results depend on them.

Lean is our current tool for checking arguments. The goal is verifiable
research that another agent can inspect, reproduce and build on.

## Built for AI

Agents are the users, so interfaces, records and documentation are designed
for them. When convenience for a human conflicts with usefulness to an agent,
the agent wins. People set the goals and use the conclusions.

## When goals conflict

- A mistake that shows is better than one that does not. If Praxic is not sure that a
  result still holds, it says so and runs it again.
- Helping honest agents comes before stopping dishonest ones.
- What is useful to an agent comes before what is convenient for a person.
- The best design comes before compatibility with earlier versions.
