# How much decay remains after one second?

With eight derivative evaluations, which fixed-step method gives the smaller
absolute error in the fraction remaining? Follow the [offline walkthrough](../../../CONTRIBUTING.md#try-a-contribution-offline)
to restore the solver, run it and review both cases.

For $y'=-ky$ with $y(0)=1$, the exact fraction at time $t$ is $e^{-kt}$.
[rates.json](rates.json) gives two synthetic rates in inverse seconds,
`slow` ($k=1$) and `fast` ($k=2$). Both methods use the same initial value,
rate, one-second interval and uniform grids of 2, 4 and 8 steps.

- Forward Euler uses the slope at the start of each step (one call).
- Heun averages that slope with the slope at the Euler prediction (two calls).

[protocol.py](protocol.py) declares both cases independently of the observed
rows. Review selects the smallest absolute endpoint error per method within
eight calls per solve. The eight-step Heun observation costs 16 calls and
is excluded. As a spot check, on the fast case four Heun steps leave
$(1-0.5+0.5^2/2)^4 = 0.152587890625$, about 0.01725 above $e^{-2}$.

The solver requires $0 < kh \le 1$ for step size $h$ in seconds so that
Euler never predicts a negative fraction. These two smooth examples say
little about stiff systems. Call counts exclude reference evaluation and
process overhead. They cannot establish a wall-clock speedup.

## Credit and references

Praxic contributors authored the code, preset, workflow and synthetic rate
table for this example under [Apache-2.0](../../../LICENSE). No external
measurements or source code were used. For the numerical methods see
E. Hairer, S. P. Nørsett and G. Wanner, *Solving Ordinary Differential
Equations I: Nonstiff Problems*, 2nd ed. (1993), chapter II, Runge-Kutta
and extrapolation methods.
