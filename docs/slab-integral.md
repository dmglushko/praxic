# Correcting a quadrature assumption on the screened slab

The original Poisson error report sums values at a finite set of points in
each tetrahedron. Rounding that result upward covers the rounding step.
It does not bound the integration error. The distinction matters even
when every worker, scheduler and native error file agrees.

The [independent integral](../examples/science/slab_integral.py) uses the
exact binary64 coordinates and P2 nodal data in the saved files. It bounds
the relative $L^2$ error against the analytic reference over the recorded
tetrahedra. It does not use the reported element contributions. The
[discrete checker](poisson-check.md) separately checks how those files
relate to the linear system and to the P2 mesh.

## Scope of the premise

Assume the saved mesh describes the intended single screened slab, the
stored coefficients and degree-of-freedom ordering represent the intended
piecewise quadratic field, and the prescribed analytic solution is the
reference of interest. Also assume the derivation and the integer program
below were applied correctly to those files. Under these premises the
upper endpoints bound the intended relative error. The explicit assumption
in the corrected study links the intended integer ceiling for each mesh to
its computed upper endpoint, rounded upward to parts per billion.

Lean checks the integer inferences, including the direction of rounding.
The continuous mathematics, file interpretation, code and correspondence
to physical reality remain outside that Lean proof. The result concerns
these stored fields. Changing physical parameters, units, boundary conditions,
the solution family or the mesh requires another review.

## Polynomial integrals

The box is $[0,4]\times[0,2]\times[0,2]$. It has volume 16. Let
$S(x)=\sinh(2x/3)$ and $u(x)=S(x)/S(4)$. For the stored field $v$, the
relative error equals $\|S(4)v-S\|_2/\|S\|_2$. Use the degree-25 odd Taylor
polynomial $P(x)$ of $S(x)$ at zero. The program computes three rationals

$$
A=\int v^2,\qquad B=\int vP,\qquad C=\int P^2 .
$$

On a tetrahedron with barycentric coordinates $\lambda_i$, vertex values
$v_i$ and edge midpoint values $v_{ij}$, the interpolant is

$$
v=\sum_i v_i\lambda_i^2+
\sum_{i<j}(4v_{ij}-v_i-v_j)\lambda_i\lambda_j .
$$

This follows by expanding the usual nodal basis and using
$\sum_i\lambda_i=1$. Edge values follow the vertices in lexicographic
order of the sorted global endpoint pairs. All decoded finite binary64
values are exact dyadic rationals. A common power of two suffices to
clear their denominators.

For vertex abscissae $x_i$, set $z_i=2x_i/3$. Let $J$ be the absolute
determinant of the three edge vectors from one vertex. For nonnegative
integers $k$ and multi-indices $\alpha$,

$$
\int_T \lambda^\alpha \frac{(\sum_i z_i\lambda_i)^k}{k!}\,dx
=
\frac{J\prod_i\alpha_i!}{(k+|\alpha|+3)!}
[t^k]\prod_i(1-z_i t)^{-(1+\alpha_i)} .
$$

Expand the power by the multinomial theorem and integrate each monomial
using $\int_T\lambda^\beta\,dx=J\prod_i\beta_i!/(|\beta|+3)!$.
Each factor in the remaining sum is
$\binom{\alpha_i+j}{j}z_i^j$, giving the displayed coefficient.
For one extra factor $(1-z_it)^{-1}$ the recurrence is
$g_0=f_0$ and $g_k=f_k+z_i g_{k-1}$. The square $P^2$ uses the finite
convolution of the two odd series. At even order $k$ its multiplier
on $(2x/3)^k/k!$ is the sum of $\binom{k}{j}$ over odd $j$ with
$1\le j,k-j\le25$. These formulas require no point quadrature.

## A uniform remainder and outward rounding

Put $b=8/3$ and $n=25$. The first omitted term of the positive odd
series at $b$ bounds the first omitted term everywhere in the box. All
successive ratios are at most $b^2/((n+3)(n+4))<1$. Therefore

$$
0\le S(x)-P(x)\le
E=\frac{b^{n+2}}{(n+2)!}\frac{1}{1-b^2/((n+3)(n+4))}.
$$

Let $F=P(4)^2 A-2P(4)B+C$ and $\rho=E(\sqrt A+4)$.
By the triangle inequality, the numerator differs from $\sqrt F$ by
at most $\rho$. The reference norm is at least $\sqrt C$ by positivity
and at most $\sqrt C+4E$. Hence

$$
\frac{\max(0,\sqrt F-\rho)}{\sqrt C+4E}
\le \frac{\|v-u\|_2}{\|u\|_2}
\le \frac{\sqrt F+\rho}{\sqrt C}.
$$

For $s=10^{30}$, $k=\lfloor\sqrt{\lfloor s^2a/b\rfloor}\rfloor$ yields
$k/s\le\sqrt{a/b}<(k+1)/s$. The program uses integer square roots and
the conservative endpoint of each interval. It rounds the two final
endpoints outward to multiples of $10^{-15}$. For a nonnegative endpoint
stored as the integer $t$, its ceiling in ppb is
$\lfloor(t+999999)/1000000\rfloor$.

[Tests](../tests/test_slab_integral.py) integrate a known quadratic on a box
partitioned into six tetrahedra and compare every moment with a separate
product of one-dimensional integrals. They also reverse local vertex order,
exercise the zero field and repeat the five stored cases at degree 29.
