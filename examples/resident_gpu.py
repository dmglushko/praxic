"""Measure the variance of a uniform midpoint grid on the current CUDA device."""

import math

import cupy as cp

try:
    import praxic_resident as resident
except ModuleNotFoundError as exc:
    if exc.name != "praxic_resident":
        raise
    from praxic import resident


SAMPLES = 2**19
ARRAY_BYTES = SAMPLES * 8
BUDGET = ARRAY_BYTES + 8  # One float64 vector and one float64 reduction result.
EXPECTED = (1 - 1 / SAMPLES**2) / 12


def device_of(array):
    return f"cuda:{array.device.id}"


def gpu_session(budget=BUDGET):
    device = f"cuda:{cp.cuda.Device().id}"
    return resident.ResidentSession({device: budget}, default_device=device, device_of=device_of)


def centered_midpoints(indices):
    # (i + 0.5) / N - 0.5, with a single subtraction before scaling.
    cp.subtract(indices, (SAMPLES - 1) / 2, out=indices)
    cp.divide(indices, SAMPLES, out=indices)
    return indices


def squared(values):
    return cp.square(values, out=values)


def variance(session):
    with (
        session.call(cp.arange, SAMPLES, settings={"dtype": "float64"}, nbytes=ARRAY_BYTES) as grid,
        session.call(centered_midpoints, grid) as centered,
        session.call(squared, centered) as deviations,
        session.call(cp.mean, deviations, nbytes=8) as result,
    ):
        return session.get(result).item()


def main():
    with gpu_session() as session:
        measured = variance(session)
        if not math.isclose(measured, EXPECTED, rel_tol=1e-13):
            raise ArithmeticError(f"variance {measured} differs from {EXPECTED}")
        print(f"variance={measured:.15g} expected={EXPECTED:.15g} peak_bytes={session.peak()}")


if __name__ == "__main__":
    main()
