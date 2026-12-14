"""Gauss-Seidel with an absolute stopping tolerance and selectable storage order."""


def relax(system, tol=1e-6, order="forward"):
    """Return one value per unknown, optionally in reverse index order."""
    matrix, rhs = system["A"], system["b"]
    x = [0.] * len(rhs)
    if order not in ("forward", "reverse") or tol <= 0:
        raise ValueError("Choose forward or reverse and a positive absolute tolerance")
    for _ in range(1000):
        for i, row in enumerate(matrix):
            x[i] = (rhs[i] - sum(a * x[j] for j, a in enumerate(row) if i != j)) / row[i]
        if max(abs(b - sum(a * v for a, v in zip(row, x))) for row, b in zip(matrix, rhs)) <= tol:
            return x if order == "forward" else x[::-1]
    raise ArithmeticError("No convergence in 1000 iterations")
