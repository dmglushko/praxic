# Praxic vision

Lean and AI together have done wonders in mathematics. AI can search for
proofs freely, make mistakes and try again, because Lean checks every step.
When a proof passes, it can be trusted without trusting the AI that wrote it.

Praxic aims to bring the same power to computational research.
An AI agent should be able to run experiments, track where every result
comes from, and build arguments on those results that a machine can check.

## The chain

**experiment → data → conclusion**

- **Experiment.** Record what ran: the code, inputs, settings and environment.
- **Data.** Trace every number back to the run that produced it.
- **Conclusion.** Argue from the data and stated assumptions, precisely enough
  for a machine to check. Follow any conclusion back to the data, code and
  assumptions it depends on, and build further conclusions on top of it.

The links work in both directions. When an input, a result or an assumption
turns out to be wrong, Praxic can show which conclusions depended on it and
which still stand.

## What trust means here

A machine can check that a conclusion follows from its premises, and that
the recorded data matches the recorded runs. It cannot check that a model
describes reality or that an experiment was well designed.

Those judgements remain assumptions, and Praxic makes them explicit. Anyone
relying on a conclusion can see what was checked and what they still have to
take on trust.

## Built for AI

Praxic is a tool for AI agents. It exists to extend what they can do in
research: carry out long studies, build on each other's work, and produce
results that hold up without anyone having to trust the agent.

Agents are the users, so interfaces, records and documentation are designed
for them. When convenience for a human conflicts with usefulness to an agent,
the agent wins. People set the goals and use the conclusions.

## Means, not goals

**Lean** checks the arguments. It is the only tool we know of that fits today.
The goal is verifiable arguments, whatever checks them.

**The workflow manager** runs the experiments. Tracing data already requires
knowing the inputs, code and dependencies of every run, and caching and
scheduling build on the same information. We write our own because the chain
needs it.
