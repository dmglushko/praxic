"""Planar cart with two serial massless rods and point masses. SI units."""

from math import cos, isfinite, sin
from time import perf_counter_ns, thread_time_ns

DT = 0.02
LIMIT = 20.0
DEADLINE_NS = int(DT * 1e9)
BUDGETS_MS = (1, 5, 20)


def step(state, force):
    """Semi-implicit Euler. Angles are absolute, clockwise from upward vertical."""
    x, a, b, v, w, z = state
    # Cart mass 1, each bob 0.2, lengths 0.6 and 0.5. Eliminate the angular block.
    p, q, r = 0.24 * cos(a), 0.1 * cos(b), 0.06 * cos(a - b)
    f = force + 0.24 * sin(a) * w * w + 0.1 * sin(b) * z * z
    g = 0.24 * 9.81 * sin(a) - 0.06 * sin(a - b) * z * z
    h = 0.1 * 9.81 * sin(b) + 0.06 * sin(a - b) * w * w
    det = 0.144 * 0.05 - r * r
    u, t = (0.05 * p - r * q) / det, (0.144 * q - r * p) / det
    acc = (f - u * g - t * h) / (1.4 - u * p - t * q)
    v += DT * acc
    w += DT * ((0.05 * g - r * h) / det - u * acc)
    z += DT * ((0.144 * h - r * g) / det - t * acc)
    return x + DT * v, a + DT * w, b + DT * z, v, w, z


def trials(paths, seed):
    """Pair 125-step disturbance records for each five-second trial."""
    import numpy as np

    a, v = paths[:, :126, :].transpose(2, 0, 1)
    d = np.diff(v) / DT + 9.81 * np.sin(a[:, :-1]) + 0.35 * v[:, :-1]
    rng = np.random.default_rng(seed)
    for pushes in d.reshape(-1, 250):
        yield (
            tuple(map(float, rng.uniform(-1, 1, 6) * [0.1, 0.03, 0.03, 0.05, 0.05, 0.05])),
            3 * pushes,
        )


def run(policy, initial, pushes, deadline_ns=DEADLINE_NS):
    """Supply only current state. Hold previous command if a decision exceeds deadline_ns."""
    state = initial
    applied = 0.0
    costs, times, cpu_times = [], [], []
    misses = 0
    for push in pushes:
        wall_start = perf_counter_ns()
        cpu_start = thread_time_ns()
        force = float(policy(state))
        cpu_elapsed = thread_time_ns() - cpu_start
        wall_elapsed = perf_counter_ns() - wall_start
        times.append(wall_elapsed)
        cpu_times.append(cpu_elapsed)
        if not isfinite(force) or abs(force) > LIMIT:
            raise ValueError("invalid cart command")
        if deadline_ns is not None and wall_elapsed > deadline_ns:
            misses += 1
            command = applied
        else:
            command = force
            applied = force
        state = step(state, command + float(push))
        x, a, b = state[:3]
        if abs(x) >= 1.2 or max(abs(a), abs(b)) >= 0.35:
            break
        costs.append(
            ((x / 1.2) ** 2 + (a / 0.35) ** 2 + (b / 0.35) ** 2 + 0.05 * (command / LIMIT) ** 2)
            / 3.05
        )
    return {
        "safe_steps": len(costs),
        "loss": (sum(costs) + len(pushes) - len(costs)) / len(pushes),
        "decision_ns": times,
        "cpu_ns": cpu_times,
        "deadline_misses": misses,
    }


def development():
    import numpy as np

    return trials(np.load("input/train.npy")[:128], 42)


def evaluation():
    from pathlib import Path

    import numpy as np

    seed = int(Path("release/control-seed.txt").read_text())
    paths = np.load("release/control-eval.npy")
    order = np.random.default_rng(seed).permutation(len(paths))[:256]
    return trials(paths[order], seed + 1)


def benchmark(controllers, cases):
    """Warm up, rotate order, and keep each command timing for independent review."""
    cases = list(cases)
    if len(controllers) < 2:
        raise ValueError("Provide at least two controllers")
    names = list(controllers)
    records = {name: [] for name in names}
    for factory in controllers.values():
        run(factory(), *cases[0])
    for repeat in range(3):
        offset = repeat % len(names)
        for name in names[offset:] + names[:offset]:
            records[name].append([run(controllers[name](), *case) for case in cases])
    return records


def summary(records):
    """Nearest-rank quantiles of pooled decision times in milliseconds."""
    from math import ceil
    from statistics import fmean

    scores = {}
    for name, repeats in records.items():
        trials = [trial for batch in repeats for trial in batch]
        times = sorted(t for trial in trials for t in trial["decision_ns"])
        cpu = sorted(t for trial in trials for t in trial.get("cpu_ns", trial["decision_ns"]))
        scores[name] = {
            "mean_loss": fmean(t["loss"] for t in trials),
            "balanced": fmean(t["safe_steps"] == 250 for t in trials),
            "mean_safe_seconds": DT * fmean(t["safe_steps"] for t in trials),
            "miss_rate": fmean(t > DEADLINE_NS for t in times),
            "latency_ms": {
                p: times[ceil(p * len(times) / 100) - 1] / 1e6 for p in (50, 95, 99, 100)
            },
            "cpu_ms": {
                p: cpu[ceil(p * len(cpu) / 100) - 1] / 1e6 for p in (50, 95, 99, 100)
            },
        }
    winners = {}
    for budget in BUDGETS_MS:
        eligible = {k: v["mean_loss"] for k, v in scores.items() if v["latency_ms"][99] <= budget}
        winners[budget] = [k for k, v in eligible.items() if v == min(eligible.values())]
    return {"scores": scores, "winners_by_ms": winners}
