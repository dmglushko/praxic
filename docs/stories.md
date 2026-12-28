# Stories

How the researcher wants to use Praxic, from start to finish. The
[promises](promises.md) and scenario tests come from here. Rough and unfinished
is fine. Add the date.

## One agent optimizes, another one checks (2026-12-27)

I work on Poisson, a FEM solver. I ask an agent to improve the preprocessing of the
mesh: use the geometry and the charges to make a good mesh before the first solve,
so that fewer refinement cycles and less time give the same error.

1. The agent tries its ideas in a study and ends with a conclusion.
2. A second agent opens the study. It follows the conclusion back to the cases it was
   tested on, and judges whether they are representative and whether everything makes
   sense. It can also ask the first agent.
3. It tells me what was done, and whether that is what I asked for.

If the improvement was only tested on one special geometry, the second agent sees it.

## Ignore a small difference, and account for it later (2026-12-27)

The number of threads changes my result a little, and I do not care. An agent judges
from a few runs that a metric differs by at most 1e-10. From then on, results
from other numbers of threads are reused. Later I prove a bound on the error, and the
proof uses the same 1e-10. If the judgment turns out to be wrong, I see that the proof
has lost its support.

## Several agents share scarce GPUs (2026-12-27)

I ask a manager agent to run a large GPU study in another project. It divides
the work among research agents. Only one of our jobs can run on the A100
slices at a time, and larger GPUs can take hours to get. Losing a run or
repeating it unnecessarily costs everyone time. The agents run small experiments to
find scaling laws and predict what will happen at production sizes. Only at a
milestone do they spend GPU time on a large run to test a prediction they
wrote down beforehand.

The manager sends problems with Praxic to a maintainer. The maintainer tests
each fix and installs the same version on the laptop and cluster. Jobs already
running finish with their original version. The agents collect their results
and continue the study with the new one.

When an agent finishes a change or a piece of research, a second agent who
took no part in it judges whether it makes sense and what might have been
overlooked. An honest agent can report everything correctly and still be
wrong. The reviewer copies the author's study, runs `verify` and `check`,
then uses `trace` to find the evidence behind each number. This is how I
want the agents to work, in line with [R21](decisions.md#r21-praxic-does-not-prescribe-how-to-do-research-2026-12-27).
The manager combines the reviewed evidence and reports which predictions held.

On 2026-12-28 an agent added predictions for the next experiment to the same
document. I want a reviewer to see exactly what was written before each run.
Writing a later prediction should leave the earlier measurements current.
If a score uses a prediction, changing that prediction should still affect
the score.
