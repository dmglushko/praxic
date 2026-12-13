"""Pair plain and stratified Monte Carlo estimates of the integral of x**8 on [0, 1]."""

import random

from praxic import compare, experiment_main, load_value, python_stage

SEEDS = [f"seed-{i:02}" for i in range(1, 13)]


@python_stage
def integrate(inputs, *, seed, method, samples):
    rng = random.Random(seed)
    calls = 0

    def integrand(x):
        nonlocal calls
        calls += 1
        return x**8

    total = 0.0
    for i in range(samples):
        # Both methods draw the same u. Stratification puts it in interval i.
        u = rng.random()
        x = u if method == "plain" else (i + u) / samples
        total += integrand(x)
    return {
        "case": "x8",
        "seed": seed,
        "method": method,
        "samples": samples,
        "evaluations": calls,
        "absolute_error": abs(total / samples - 1 / 9),
    }


def experiment(run):
    seed = compare("seed", SEEDS)
    method = compare("method", ["plain", "stratified"])
    result = integrate(run, seed=seed, method=method, samples=8)
    if not run.dry_run:
        return load_value(result)


if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
