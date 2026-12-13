"""Compare the composite midpoint and Simpson rules on [0, 1]."""

import math

from praxic import compare, experiment_main, load_value, python_stage

# Each case pairs an integrand with its exact integral over [0, 1].
CASES = {
    "exp": (math.exp, math.e - 1),
    "x4": (lambda x: x**4, 0.2),
}


@python_stage
def integrate(inputs, *, case, method, panels):
    f, exact = CASES[case]
    calls = 0

    def counted(x):
        nonlocal calls
        calls += 1
        return f(x)

    h = 1 / panels
    if method == "midpoint":
        total = h * sum(counted((i + 0.5) * h) for i in range(panels))
    else:
        # Simpson weights 1, 4, 2, 4, ..., 2, 4, 1 need an even panel count.
        weights = [1] + [4 if i % 2 else 2 for i in range(1, panels)] + [1]
        total = h / 3 * sum(w * counted(i * h) for i, w in enumerate(weights))
    return {
        "case": case,
        "method": method,
        "panels": panels,
        "evaluations": calls,
        "absolute_error": abs(total - exact),
    }


def experiment(run):
    case = compare("case", list(CASES))
    method = compare("method", ["midpoint", "simpson"])
    panels = compare("panels", [4, 8, 16, 32])
    result = integrate(run, case=case, method=method, panels=panels)
    if not run.dry_run:
        return load_value(result)


if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
