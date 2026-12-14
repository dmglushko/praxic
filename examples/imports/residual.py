"""Independent check in the original equation and unknown order."""

import math


def residual(system, solution):
    """Infinity norm of A x - b divided by the infinity norm of the original b."""
    rows, rhs = system["A"], system["b"]
    if not rhs or len(rows) != len(rhs) or len(solution) != len(rhs):
        raise ValueError("Expected one finite solution value per equation")
    if not all(math.isfinite(x) for x in solution):
        raise ValueError("Nonfinite solution")
    scale = max(map(abs, rhs))
    if not scale:
        raise ValueError("Relative residual is undefined for a zero right-hand side")
    errors = [math.fsum([*(a * x for a, x in zip(row, solution, strict=True)), -b])
              for row, b in zip(rows, rhs)]
    return max(map(abs, errors)) / scale
