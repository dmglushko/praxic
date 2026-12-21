r"""Bound the relative L2 error of the saved P2 slab fields by rational integration.

Only the file reader uses floating point, to decode the exact stored binary64
values.

Scope of the premise. Assume the saved mesh describes the intended single
screened slab, the stored coefficients and degree-of-freedom ordering represent
the intended piecewise quadratic field, and the prescribed analytic solution is
the reference of interest. Also assume this derivation and program were applied
correctly to those files. The upper endpoints then bound the intended relative
error. Lean checks only the later integer inferences. Another mesh, boundary
condition or solution family requires a new review.

Polynomial integrals. On the box [0,4] x [0,2] x [0,2] let S(x) = sinh(2x/3)
and u = S/S(4). The relative error of the stored field v is
||S(4)v - S|| / ||S||. With P the degree-25 odd Taylor polynomial of S at zero,
compute the rationals A = int v^2, B = int vP and C = int P^2. On a tetrahedron
with barycentric coordinates l_i, vertex values v_i and edge midpoints v_ij,

    v = sum_i v_i l_i^2 + sum_{i<j} (4 v_ij - v_i - v_j) l_i l_j.

For vertex abscissae x_i put z_i = 2 x_i/3 and let J be the absolute determinant
of the edge vectors. For a multi-index a,

    int l^a (sum_i z_i l_i)^k / k! dx
        = J prod_i a_i! / (k+|a|+3)! [t^k] prod_i (1 - z_i t)^-(1+a_i).

This follows from the multinomial theorem and
int l^b dx = J prod_i b_i! / (|b|+3)!. No point quadrature is used.

Remainder and rounding. With b = 8/3 and n = 25, the omitted positive terms
satisfy 0 <= S - P <= E everywhere in the box, where

    E = b^(n+2)/(n+2)! / (1 - b^2/((n+3)(n+4))).

Let F = P(4)^2 A - 2 P(4) B + C and r = E (sqrt(A) + 4). Then

    max(0, sqrt(F) - r) / (sqrt(C) + 4E) <= relative error
        <= (sqrt(F) + r) / sqrt(C).

Integer square roots bound each root, and the final endpoints are rounded
outward to multiples of 1e-15.
"""

from __future__ import annotations

import hashlib
import json
import math
from fractions import Fraction
from itertools import combinations
from pathlib import Path

ORDER = 25
SCALE = 10**15
EDGES = tuple(combinations(range(4), 2))
PAIRS = tuple((i, i) for i in range(4)) + EDGES


def _check(condition, reason):
    if not condition:
        raise ValueError(reason)


def _dyadic(values):
    ratios = [float(v).as_integer_ratio() for v in values]
    scale = max(d for _, d in ratios)
    return [n * (scale // d) for n, d in ratios], scale


def _jacobian(vertices):
    a, b, c = [[x - y for x, y in zip(v, vertices[0], strict=True)] for v in vertices[1:]]
    return abs(
        a[0] * (b[1] * c[2] - b[2] * c[1])
        + a[1] * (b[2] * c[0] - b[0] * c[2])
        + a[2] * (b[0] * c[1] - b[1] * c[0])
    )


def _extra(terms, x):
    """Multiply a truncated generating series by 1/(1-xt)."""
    updated = [terms[0]]
    for value in terms[1:]:
        updated.append(value + x * updated[-1])
    return updated


def _weight(indices):
    return math.prod(math.factorial(indices.count(i)) for i in range(4))


# Every basis function is represented in the homogeneous quadratic monomials.
MASS = tuple(
    (i, j, (1 if i == j else 2) * _weight(a + b))
    for i, a in enumerate(PAIRS)
    for j, b in enumerate(PAIRS)
    if i <= j
)


def _moments(vertices, elements, values, n):
    raw, d = _dyadic(x for vertex in vertices for x in vertex)
    coords = list(zip(raw[::3], raw[1::3], raw[2::3], strict=True))
    _check(
        all(0 <= x <= 4 * d and 0 <= y <= 2 * d and 0 <= z <= 2 * d for x, y, z in coords),
        "Coordinates outside the screened slab",
    )
    u, du = _dyadic(values)
    cells = [tuple(map(int, cell)) for cell in elements]
    _check(
        all(
            len(t) == 4 and len(set(t)) == 4 and min(t) >= 0 and max(t) < len(coords) for t in cells
        ),
        "Invalid tetrahedral connectivity",
    )
    edges = sorted({pair for cell in cells for pair in combinations(sorted(cell), 2)})
    edge_dofs = dict(zip(edges, u[len(coords) :], strict=True))
    _check(len(u) == len(coords) + len(edges), "Wrong P2 degrees of freedom")

    volume = uu = 0
    up, pp = [0] * (n + 1), [0] * (2 * n + 1)
    for cell in cells:
        v = [coords[i] for i in cell]
        jdet = _jacobian(v)
        _check(jdet > 0, "Degenerate tetrahedron")
        volume += jdet
        c = [u[i] for i in cell]
        for i, j in EDGES:
            midpoint = edge_dofs[tuple(sorted((cell[i], cell[j])))]
            c.append(4 * midpoint - c[i] - c[j])
        uu += jdet * sum(scale * c[i] * c[j] for i, j, scale in MASS)
        xs = [2 * point[0] for point in v]
        base = [1] + [0] * (2 * n)
        for x in xs:
            base = _extra(base, x)
        for k in range(2, 2 * n + 1, 2):
            pp[k] += jdet * base[k]
        raised = [_extra(base[: n + 1], x) for x in xs]
        for a, (i, j) in zip(c, PAIRS, strict=True):
            terms = _extra(raised[i], xs[j])
            factor = jdet * a * (2 if i == j else 1)
            for k in range(1, n + 1, 2):
                up[k] += factor * terms[k]

    _check(volume == 6 * 16 * d**3, "The tetrahedra do not have the full slab volume")
    # Apply Jacobians and fixed denominators once after the exact integer sums.
    a = Fraction(uu, math.factorial(7) * d**3 * du**2)
    b = sum(
        Fraction(up[k], math.factorial(k + 5) * (3 * d) ** k * d**3 * du)
        for k in range(1, n + 1, 2)
    )
    c = sum(
        Fraction(
            pp[k] * sum(math.comb(k, i) for i in range(max(1, k - n), min(k, n + 1), 2)),
            math.factorial(k + 3) * (3 * d) ** k * d**3,
        )
        for k in range(2, 2 * n + 1, 2)
    )
    return a, b, c


def _sqrt(x):
    _check(x >= 0, "A squared norm was negative")
    scale = 10**30
    k = math.isqrt(x.numerator * scale**2 // x.denominator)
    return Fraction(k, scale), Fraction(k + 1, scale)


def _ceil(value):
    return -(-value.numerator // value.denominator)


def enclose(vertices, elements, values, *, order=ORDER):
    _check(type(order) is int and 3 <= order <= 35 and order % 2, "Use an odd order from 3 to 35")
    a, b, c = _moments(vertices, elements, values, order)
    top = Fraction(8, 3)
    at_end = sum(top**k / math.factorial(k) for k in range(1, order + 1, 2))
    first = top ** (order + 2) / math.factorial(order + 2)
    tail = first / (1 - top**2 / ((order + 3) * (order + 4)))
    # Bound |sinh(8/3) u_h - sinh(2x/3)| in L2, then divide by the reference norm.
    lo, hi = _sqrt(at_end**2 * a - 2 * at_end * b + c)
    ref_lo, ref_hi = _sqrt(c)
    _check(ref_lo > 0, "Zero reference norm")
    radius = tail * (_sqrt(a)[1] + 4)
    lower = max(0, lo - radius) / (ref_hi + 4 * tail)
    upper = (hi + radius) / ref_lo
    return {
        "lower_1e15": math.floor(lower * SCALE),
        "upper_1e15": _ceil(upper * SCALE),
        "lower_ceil_ppb": _ceil(lower * 10**9),
        "upper_ceil_ppb": _ceil(upper * 10**9),
        "order": order,
        "n_elements": len(elements),
        "n_nodes": len(vertices),
        "n_dofs": len(values),
        "volume": 16,
    }


def _read(file, name, dtype, width=None):
    import h5py
    import numpy as np

    parent = file
    for part in name.split("/"):
        _check(isinstance(parent.get(part, getlink=True), h5py.HardLink), "Indirect HDF5 input")
        parent = parent[part]
    _check(
        isinstance(parent, h5py.Dataset)
        and parent.dtype == np.dtype(dtype)
        and parent.shape[1:] == (() if width is None else (width,))
        and 0 < parent.shape[0] <= 1_000_000
        and not parent.is_virtual
        and not parent.external
        and not parent.id.get_create_plist().get_nfilters(),
        f"Unexpected layout for {name}",
    )
    return parent[...].tolist()


def measure(mesh, solution, *, order=ORDER):
    import h5py

    with h5py.File(mesh, "r") as grid, h5py.File(solution, "r") as field:
        _check(grid.attrs["screened"] == 1 and field.attrs["degree"] == 2, "Expected screened P2")
        vertices = _read(grid, "nodes", "f8", 3)
        elements = _read(grid, "elements/node", "u4", 4)
        values = _read(field, "u", "f8")
    return enclose(vertices, elements, values, order=order)


def main():
    mesh, solution = Path("mesh.h5"), Path("solution.h5")
    row = {
        "case_id": hashlib.sha256(mesh.read_bytes()).hexdigest(),
        "solution": hashlib.sha256(solution.read_bytes()).hexdigest(),
        **measure(mesh, solution),
    }
    Path("bounds.json").write_text(json.dumps(row, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
