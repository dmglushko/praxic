# Stories

What the researcher said about real use, in their words. The [promises](promises.md)
come from here. Rough and unfinished is fine. Add the date.

## Why there is a database (2026-12-27)

> I was thinking about why we actually need this database, and what guides the
> design. It is how well we can trace the dependencies, and how correctly we can
> trust them.

Led to: trace-both-ways, current-means-current.

## A result that held only in one case (2026-12-27)

This is why Praxic exists. The researcher works on Poisson, a FEM solver for the
Poisson equation, and asked an AI to improve the preprocessing of the mesh: use the
geometry and the charges to make a good mesh before the first solve, so that fewer
adaptive refinement cycles and less time give the same error.

> I was getting spectacular results. AI was telling me that we got the same error as
> if you would solve the thing for nine adaptive mesh refinement cycles. However,
> later I learned that it worked only on a very specific geometry, in a very specific
> case.

> First I wanted to make a tool that would prevent AI from lying, something like Lean,
> that would check the claims that AI makes. It doesn't prevent AI from lying, but it
> forces AI into a structure where it needs to make a formal proof, and which will be
> easy to check if it lied.

Led to: the goal, open-assumptions, proofs-show-their-basis. No promise yet says that
a conclusion shows the cases it was tested on.

## Done, but not what was asked (2026-12-27)

> I ask it to optimize or do something, and then it says "oh yeah, I've done it". Then
> some time later I discover that this is not quite what I wanted.

Led to: nothing yet.
