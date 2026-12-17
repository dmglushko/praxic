# Two arguments about the same five fields

One way to test a research graph is to remove a source and ask which
conclusions survive. In this example two calculations constrain the same
five integer quantities. Both methods use the stored fields and analytic
slab model. They differ in how they integrate the error. A common problem
with the underlying model or the files would affect both.

1. The [first argument](slab-integral.md) uses exact polynomial moments
   and a remainder bound. Five Praxic workers consume the original mesh
   and solution artifacts. Lean rounds the upper endpoints and checks
   the threshold, given the documented interpretation of those bounds.
2. An independent review supplied [five interval pairs](../examples/science/independent-integrals.json).
   [The second argument](../examples/science/external_bounds.py) treats
   these as external data. It requires the same field hashes, mesh sizes
   and original readings. It checks interval overlap by cross-multiplication
   and imports the exact integers. The evidence includes a copy of the
   original dataset, its digest, a locator and the unchecked premise.

## What the external intervals mean

Let $v$ be the recorded P2 function and $u(x)=\sinh(2x/3)/\sinh(8/3)$.
The external review used the exact dyadic coordinates and coefficients,
expressed $v$ in a quadratic barycentric basis and integrated $v^2$
using polynomial moments. It evaluated the mixed products with the two
exponentials using Hermite divided differences, repeating knots for
barycentric factors. Equal knots use derivatives divided by factorials.
For $0\le y<1$, $1+y\le e^y\le 1/(1-y)$ supplies initial bounds.
Repeated squaring with outward rounding propagates them to the desired
argument. The 416-bit and 512-bit runs agreed on the intervals below.

Each row contains two integer intervals $[a,b]$ and $[c,d]$, all with the
same denominator $10^{18}$. The first encloses $\int(v-u)^2$ and the
second encloses $\int u^2$. The denominator interval for every mesh is
$[2873111177437710176,2873111177437710177]/10^{18}$.
The import treats this mathematical interpretation as an external premise.
The supplied intervals and source-file digests are retained. The original
divided-difference computation is a separate review, outside the Lean proof.

Let $q=\lceil 10^9\|v-u\|_2/\|u\|_2\rceil$ denote the intended ceiling
for one mesh. For each nonnegative integer $x$, the premise gives two
implications, using the particular result IDs for that row.

$$
x^2d<10^{18}a\ \Longrightarrow\ x<q,\qquad
10^{18}b\le x^2c\ \Longrightarrow\ q\le x.
$$

Lean checks the ten integer comparisons for the five pairs $x=n-1$ and
$x=n$, using 20 measurements. Applying the implications gives $n-1<q\le n$.
The integer order rules imply $q=n$. Another proof uses these exact values
to establish the existing threshold statement. The existing downstream
proof needs no changes. The proof does not check the analytic formula,
the external integration program or the integrity of the source author.

## Reproduce the support test

Use the [revised project](../examples/engines/README.md#inspect-the-saved-result)
and a new destination. The external data refer to these five specific
fields. A different mesh, solver result or reading must be reviewed again.

```bash
study="$HOME/praxic-lab/verified/revised"
lean="$HOME/.cache/praxic/fieldtrial/lean/lean-4.37.0-linux"
pin=9ee8aab873febb2d74110ad578cdd3665a691d867caf8a88dc4dba4fabc6ce95
out=$(mktemp -d)/both
python3 -B -m examples.science.external_bounds "$study" "$out" \
    --snapshot "$pin" --toolchain "$lean"
```

The program creates a new history and exports its records. It repeats
Lean replay from the exported handoff. It then tests each withdrawal
order in a disposable copy. Removing either independent premise leaves
one proof supporting the threshold. Removing both leaves the threshold
and its dependent conclusion unsupported. The historical records, including
the rejected strict threshold and both superseded premises, remain present.
Keep the output inventory digest alongside the conclusion ID.
