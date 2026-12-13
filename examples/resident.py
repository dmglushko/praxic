"""Smooth one signal with several window widths, keeping every intermediate in memory.

Each branch is an ordinary Praxic stage that returns scalars only. Inside the stage a
`ResidentSession` holds the signal, its centered copy and each smoothed copy as live Python
objects: nothing between the steps is serialized, hashed, copied to disk or cached by Praxic.
Only the standard library is used (`array.array` stands in for a NumPy or GPU array).
"""

import math
from array import array

from praxic import compare, experiment_main, load_value, python_stage
from praxic.resident import ResidentSession


def size(values):
    """Bytes held by an `array.array` (it has no `.nbytes`)."""
    return values.itemsize * len(values)


def make_signal(samples, *, seed):
    """Two sine waves plus deterministic noise from a small linear congruential generator."""
    state = seed
    out = array("d", bytes(8 * samples))
    for i in range(samples):
        state = (1103515245 * state + 12345) % 2**31
        noise = state / 2**31 - 0.5
        out[i] = 3.0 + math.sin(i / 50) + 0.5 * math.sin(i / 7) + 0.3 * noise
    return out


def center(values):
    mean = math.fsum(values) / len(values)
    return array("d", (v - mean for v in values))


def smooth(values, *, window):
    """Moving average over `window` samples (shorter at the start)."""
    out = array("d", bytes(8 * len(values)))
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= window:
            total -= values[i - window]
        out[i] = total / min(i + 1, window)
    return out


def rms_difference(a, b):
    return math.sqrt(math.fsum((x - y) ** 2 for x, y in zip(a, b)) / len(a))


def analyze(samples, seed, windows, budget):
    """Run the resident pipeline and return plain scalars."""
    out = {}
    with ResidentSession(budgets={"cpu": budget}) as session:
        signal = session.put(make_signal(samples, seed=seed), nbytes=size)
        centered = session.call(center, signal, key="center", nbytes=size)
        # Each smoothed copy is released after use but stays cached for reuse. The budget fits the
        # two held arrays plus two cached copies, so older copies are evicted to make room.
        for window in windows:
            with session.call(smooth, centered, key="smooth", settings={"window": window}, nbytes=size) as h:
                out[f"rms_window_{window}"] = rms_difference(session.get(centered), session.get(h))
        # Asking again for an existing step reuses the same object instead of recomputing it.
        again = session.call(center, signal, key="center", nbytes=size)
        assert session.get(again) is session.get(centered)
        again_smooth = session.call(smooth, centered, key="smooth", settings={"window": windows[-1]}, nbytes=size)
        out["last_window_reused"] = session.hits == 2
        session.release(again_smooth)
        summary = session.summary()
    out.update(
        hits=summary["hits"],
        misses=summary["misses"],
        evictions=summary["evictions"],
        peak_bytes=summary["devices"]["cpu"]["peak"],
        array_bytes=8 * samples,
    )
    return out


@python_stage
def resident_pipeline(inputs, *, samples, seed, windows, budget):
    return analyze(samples, seed, windows, budget)


def experiment(run):
    seed = compare("seed", [1, 2])
    result = resident_pipeline(run, samples=20000, seed=seed, windows=[4, 16, 64, 256], budget="700K")
    if not run.dry_run:
        return load_value(result)


if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
