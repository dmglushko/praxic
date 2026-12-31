# Stories

How the researcher wants to use Praxic, from start to finish. The
[promises](promises.md) and scenario tests come from here. Rough and unfinished
is fine. Add the date.

## Try a finer calculation and return to the original (2026-12-31)

I import a colleague's study under `base/`, lower its tolerance and let the
results choose more steps. I can take their updates while keeping my experiment.
When I want their version again, I discard my changes under `base/` in one
import. I see which names changed and which disappeared. My own analysis
outside the prefix stays, and I can check which results need another run.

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

I ask a manager agent to coordinate a GPU study in another project. It
delegates the research to several agents. Computing time is scarce, so
the agents use small experiments to infer scaling laws and save large
runs for milestones.

The agents report problems with Praxic to the manager. I want a record of
what the agents say about Praxic, including every issue they encounter.
The manager asks another agent to fix the problems on a separate branch.
The study uses that branch as the work continues. I review the fixes and
decide which to keep.

When an agent finishes a change or a piece of research, another agent
reviews the work. Even an honest agent can report everything correctly
and still be wrong. The reviewer checks whether the work makes sense and
what the first agent might have overlooked.

## Walk back from a result one step at a time (2026-12-29)

I have an output and ask which operation made it. Then I ask for two layers: that
operation, and the operations that made its inputs. I go further only where
something looks interesting, without reading the whole trace.

## Use the same allocation for the next mesh (2026-12-29)

An agent submits a coarse solve and asks the jobs to wait two minutes
between rounds. It collects the solution while the jobs are still there,
reads the error and decides to refine. It declares a finer mesh and adds
the solve to the same pool. On inspecting that result it spots a solver
bug. It fixes the source, adds the corrected solve under the same name,
then closes the pool. Another agent can inspect both attempts, their logs
and the inputs used for each.

## Size a worker and decide when to export (2026-12-29)

An agent checks the Slurm request for four one-core cases before spending
an allocation. It submits one four-core job, collects the first case and
adds a follow-up while the others run. A second agent inspects progress
from another host. After the workers leave, the first agent checks whether
the entire pool succeeded, including the follow-up. Only then does it check
the named results and save them for review.

## Prepare a mesh, solve and post-process in one pool (2026-12-29)

I declare a mesh generator, a GPU solve and CPU post-processing once.
I ask for CPU and GPU jobs in different partitions. The GPU job starts
first. It waits for the mesh. The CPU job stays for post-processing while
the solve runs. I collect the final result and check which job ran each
step. If the GPU job ran out of time, I want to see that and submit the
same target with more time, keeping the mesh.

## Use Praxic on a machine it does not support (2026-12-30)

I want to run my study on a cluster that Praxic does not know, and its usual way of
submitting jobs is refused there. I write an adapter for that machine, without waiting
for Praxic to support it. My studies then run there like anywhere else.

## Find a better run and diagnose a failure (2026-12-31)

An agent changes a solver and gets a worse answer. I find both runs by
the result name, save the old answer and compare the files. A six-hour
GPU repeat fails. I inspect its partial solution, checkpoint and log.
I set a budget for these files so repeated failures cannot use up the
study disk. The next agent sees what we tried, including the names of
files we no longer have, and continues from a checked result.
