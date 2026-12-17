"""Check the exact Bernstein coefficients of five P2 fields, including edge terms."""

import hashlib
import json
import sys
from itertools import combinations
from pathlib import Path

if __package__:
    from .slab_integral import _check, _dyadic, _jacobian, _read
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from slab_integral import _check, _dyadic, _jacobian, _read


def coefficients(vertices, elements, values):
    """Check each distinct vertex and mesh edge with exact integer arithmetic."""
    n = len(vertices)
    _check(n >= 4 and len(elements) > 0, "Empty mesh")
    points, _ = _dyadic(v for point in vertices for v in point)
    xyz = list(zip(points[::3], points[1::3], points[2::3], strict=True))
    edges, used = set(), set()
    for cell in elements:
        _check(
            len(cell) == len(set(cell)) == 4 and min(cell) >= 0 and max(cell) < n,
            "Invalid tetrahedron",
        )
        _check(_jacobian([xyz[i] for i in cell]) > 0, "Degenerate tetrahedron")
        used.update(cell)
        edges.update(combinations(sorted(cell), 2))
    _check(len(used) == n and len(values) == n + len(edges), "Invalid P2 numbering")
    raw, d = _dyadic(values)
    # Vertices have coefficient u_i. At an edge midpoint the Lagrange value is
    # (u_i + 2 b_ij + u_j)/4. Test b_ij on the same denominator 2d as the vertices.
    corners = [2 * v for v in raw[:n]]
    control = [4 * m - raw[i] - raw[j] for (i, j), m in zip(sorted(edges), raw[n:], strict=True)]
    return {
        "cells": len(elements),
        "vertices": n,
        "edges": len(control),
        "coefficients": len(values),
        "below": sum(v < 0 for v in corners + control),
        "above": sum(v > 2 * d for v in corners + control),
        "nodal_outside": sum(v < 0 or v > d for v in raw),
    }


def inspect(mesh, solution):
    import h5py

    with h5py.File(mesh, "r") as grid, h5py.File(solution, "r") as field:
        _check(grid.attrs["screened"] == 1 and field.attrs["degree"] == 2, "Expected screened P2")
        vertices = _read(grid, "nodes", "f8", 3)
        elements = _read(grid, "elements/node", "u4", 4)
        values = _read(field, "u", "f8")
    return {
        "mesh": hashlib.sha256(mesh.read_bytes()).hexdigest(),
        "solution": hashlib.sha256(solution.read_bytes()).hexdigest(),
        **coefficients(vertices, elements, values),
    }


def analyze(root):
    rows = [inspect(root / f"mesh{i}.h5", root / f"solution{i}.h5") for i in range(5)]
    _check(len({r["mesh"] for r in rows}) == len(rows), "Repeated mesh")
    _check(len({r["solution"] for r in rows}) == len(rows), "Repeated solution")
    return {
        "case_id": "field-range",
        "meshes": len(rows),
        "cells": sum(r["cells"] for r in rows),
        "coefficients": sum(r["coefficients"] for r in rows),
        "outside": sum(r["below"] + r["above"] for r in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    Path("reading.json").write_text(json.dumps(analyze(Path.cwd()), sort_keys=True) + "\n")
