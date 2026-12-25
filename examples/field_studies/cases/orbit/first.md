# Can an orbit conserve energy and still miss its position?

Investigate a planar Kepler orbit with gravitational parameter and semimajor axis one.
Can a method keep its maximum sampled relative energy deviation within one part per
million yet miss the true position by at least one semimajor axis? Compare the two
integrators at equal force counts, particularly the circular orbit at budget 384.

Use binary64 and the complete grid in `input/protocol.json`. Start at periapsis with
$q=(1-e,0)$ and $v=(0,\sqrt{(1+e)/(1-e)})$. Acceleration is $-q/|q|^3$ and period is $2\pi$.
With budget $B$ new accelerations per period, use $B$ kick-drift-kick velocity Verlet
steps (VV) or $B/3$ triple jumps (TJ4). Each jump composes three VV substeps of relative
lengths $w,1-2w,w$ with $w=1/(2-2^{1/3})$. Carry accelerations through joins. Count the
initial evaluation and each new acceleration.

Measure $|2E+1|$ with $E=|v|^2/2-1/|q|$ initially and after each complete step, excluding
internal TJ4 stages. For position compare Euclidean distance at the same time, initially
and at 32 equal intervals per period. At mean anomaly $M$, solve $u-e\sin u=M$ and use
$(\cos u-e,\sqrt{1-e^2}\sin u)$ as reference. Index phases with integers. Use the same
sample times for both methods. A peak distance at most 0.1 passes the position check.

Report every case, including peak and final errors for both quantities, work counts and
which thresholds were met. Preserve sampled positions and velocities for later analysis.
State what the sampled evidence establishes and where your method comparison breaks down.

How much work buys the required accuracy? For each eccentricity, show how peak position
and energy errors change with force count for both methods across all five budgets.
Identify the smallest tested budget for each method that passes both checks, or say
if none does. Compare elapsed time at those settings when both qualify. Time the
integration and sampling on the same machine, excluding reference generation and file
I/O. Report the median of at least three runs and describe the timing setup. Keep
measured speed separate from force count.
