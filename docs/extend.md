# Extend a checked conclusion with fresh results

A new question about the screened slab is whether the P2 fields stay
between the prescribed potentials 0 and 1 throughout each tetrahedron.
Checking only the nodes can miss the behavior of a quadratic between
them. The [range experiment](../examples/science/extend.py) starts from
the [earlier accuracy conclusion](independent-integrals.md), reopens
its five mesh and solution pairs, and runs two fresh local analyses.
It requires no new solve.

## Reproduce the handoff

The [study script](../examples/engines/study.sh) runs the whole chain.
To repeat just the extension on an existing corrected or corroborated
handoff, set `base` to the directory containing `handoff` and
`inventory.sha256`. Use an allowed CPU and a Python with h5py and NumPy.

```sh
dest=$(mktemp -d)/extended
"$POISSON_PYTHON" -B -m examples.science.extend "$base/handoff" "$dest" \
    --snapshot "$(cat "$base/inventory.sha256")" --cpu 10 \
    --toolchain "$PRAXIC_LEAN_TOOLCHAIN"
key=$(cat "$dest/handoff/conclusion.id")
python3 -B -m praxic_evidence --root "$dest/handoff" science replay "$key" \
    --snapshot "$(cat "$dest/inventory.sha256")" \
    --toolchain "$PRAXIC_LEAN_TOOLCHAIN" --require-supported
```

`report.json` identifies the plan, both runs, input files, readings, policy,
failed comparison, proof and controlled withdrawal. `trace.json` links
these to the original workers. `replay.json` records a new check with
Lean on the exported copy. `science catalog` and `science history PLAN_ID`
help a new investigator navigate the project.

## What was measured

The [worker](../examples/science/field_range.py) reads P2 values at the
vertices and at the midpoints of the lexicographically ordered mesh edges.
For barycentric coordinates $\lambda_i$, the degree-two Bernstein basis
has weights $\lambda_i^2$ and $2\lambda_i\lambda_j$ for $i<j$.
The vertex coefficients are the values $u_i$. For the midpoint value
$m_{ij}$ the edge coefficient is

$$
b_{ij}=\frac{4m_{ij}-u_i-u_j}{2}.
$$

Within the tetrahedron these weights are nonnegative and sum to
$(\sum_i\lambda_i)^2=1$. Coefficients in $[0,1]$ therefore suffice to
bound the field there. A coefficient outside the interval would leave
the test inconclusive. The code converts each stored binary64 value to
an exact dyadic fraction and checks integer inequalities, including
the two endpoints.

| Maximum mesh size | Vertex coefficients | Edge coefficients | Outside $[0,1]$ |
| ---: | ---: | ---: | ---: |
| 2.00 | 352 | 1,784 | 0 |
| 0.42 | 404 | 2,095 | 0 |
| 0.36 | 606 | 3,251 | 0 |
| 0.32 | 769 | 4,164 | 0 |
| 0.28 | 1,093 | 6,106 | 0 |

The original comparison ran locally and through Parsl. Both reported
**20,624 coefficients** over **11,836 tetrahedra**, with zero outside.
The local reproduction requires two distinct fresh producers with matching
staged inputs, code, runtime, environment and CPU affinity. It tests
repeatability on one scheduler. A repeated submission under the same name
recovered the existing execution and failed the freshness check. Independent
launches of one program can share a programming error.

## What Lean established

1. A first proof checks the recorded counts, two zero readings and the
   integer indicating that the two fresh analyses met the policy.
2. An explicit unchecked assumption connects one reading to a quantity
   $q$ representing whether any of the five fields leaves the interval.
   It states $0\le q\le\mathrm{reported\ count}$. Its citation identifies
   the exact program. The interpretation relies on the reader, field
   numbering, coefficient calculation and Bernstein argument.
3. Lean derives $q=0$ and combines that fact and the comparison decision
   with the earlier checked accuracy and degree statement. The two
   alternative supports for accuracy remain part of the resulting proof
   history.

In a disposable copy, withdrawing the new Result that names the first
solution invalidates the range analyses and the combined statement.
The previous accuracy statement remains supported. It uses the original
solver outputs independently of the newly created file label. Withdrawing
a specific interpretation and removing the source bytes have different
effects. The source handoff stays intact throughout.
