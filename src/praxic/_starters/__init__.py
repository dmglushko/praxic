"""Small experiments copied as source into new projects."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Experiment:
    methods: tuple[str, str]
    checkpoints: tuple[int, int]
    budget: int
    data: dict
    notes: str
    source: str


EXPERIMENTS = {
    "generic": Experiment(
        ("mean", "median"), (3, 5), 10,
        {"case": "sensor-v1", "readings": [9, 10, 21, 11, 10], "reference": 10},
        "Estimate a calibrated sensor value from successive readings including an outlier. "
        "Each step adds one reading. Score is 100 minus absolute error in points. "
        "Time covers all prefix estimates and scores.",
        '''from statistics import mean, median
from time import perf_counter


def measure(data, method, steps):
    estimate = mean if method == "mean" else median
    start = perf_counter()
    for n in range(1, steps + 1):
        value = estimate(data["readings"][:n])
        score = 100 - abs(value - data["reference"])
    return dict(score=score, elapsed=perf_counter() - start, estimate=value)
'''),
    "numerical-simulation": Experiment(
        ("euler", "midpoint"), (1, 2), 24,
        {"problem": "unit-decay-v1", "initial": 1, "end": 1},
        "Solve y' = -y from t = 0. Compare absolute endpoint error divided by the "
        "absolute exact endpoint value. Each refinement restarts with twice the grid "
        "resolution. Count all right-hand side calls across levels.",
        '''from math import exp


def measure(data, method, levels):
    calls = 0
    for level in range(1, levels + 1):
        steps = 2 ** (level + 1)
        h = data["end"] / steps
        y = data["initial"]
        for _ in range(steps):
            slope = -y
            calls += 1
            if method == "midpoint":
                slope = -(y + h * slope / 2)
                calls += 1
            y += h * slope
    exact = data["initial"] * exp(-data["end"])
    return dict(relative_error=abs(y - exact) / abs(exact), evaluations=calls, endpoint=y)
'''),
    "optimization": Experiment(
        ("slow", "fast"), (2, 6), 6,
        {"instance": "quadratic-v1", "start": 8, "center": 2},
        "Minimize (x - center)^2 over all real numbers by gradient descent with "
        "step sizes 0.05 and 0.25. Count one objective evaluation after each update. "
        "Both methods also use one analytic derivative per update.",
        '''def measure(data, method, iterations):
    x = data["start"]
    rate = 0.05 if method == "slow" else 0.25
    for _ in range(iterations):
        gradient = 2 * (x - data["center"])
        x -= rate * gradient
        objective = (x - data["center"]) ** 2
    return dict(objective=objective, evaluations=iterations, x=x)
'''),
    "machine-learning": Experiment(
        ("slow", "fast"), (1, 6), 10,
        {"split": "threshold-v1", "seed": 17,
         "train": [[-2, 0], [-1, 0], [1, 1], [2, 1]],
         "validation": [[-1.5, 0], [-0.5, 0], [0.5, 1], [1.5, 1]]},
        "Fit a one-feature logistic classifier on the CPU with raw inputs, fixed "
        "initial weights and the same seeded shuffle sequence. Learning rates are "
        "0.02 and 0.3. Time includes shuffling and updates, excluding validation. "
        "Accuracy uses only the four held-out labels.",
        '''from math import exp
from random import Random
from time import perf_counter


def measure(data, method, epochs):
    rng = Random(data["seed"])
    train = data["train"]
    rate = 0.02 if method == "slow" else 0.3
    weight, bias = 0.0, -0.5
    start = perf_counter()
    for _ in range(epochs):
        rng.shuffle(train)
        for x, label in train:
            probability = 1 / (1 + exp(-(weight * x + bias)))
            update = rate * (label - probability)
            weight += update * x
            bias += update
    seconds = perf_counter() - start
    validation = data["validation"]
    correct = sum((weight * x + bias >= 0) == label for x, label in validation)
    return dict(accuracy=correct / len(validation), training_time=seconds, weight=weight, bias=bias)
'''),
    "stochastic-simulation": Experiment(
        ("plain", "control"), (64, 256), 10,
        {"scenario": "uniform-square", "seed": 42},
        "Estimate the integral of x^2 on [0, 1] (exactly 1/3). Both methods use "
        "the same seeded uniform draws. The control subtracts x - 1/2, whose mean "
        "is zero. Standard error assumes independent draws within a method. "
        "Time includes sampling, estimation and standard error.",
        '''from math import sqrt
from random import Random
from statistics import mean, stdev
from time import perf_counter


def measure(data, method, draws):
    rng = Random(data["seed"])
    start = perf_counter()
    values = []
    for _ in range(draws):
        x = rng.random()
        values.append(x * x - (x - 0.5 if method == "control" else 0))
    estimate = mean(values)
    error = stdev(values) / sqrt(draws)
    return dict(standard_error=error, elapsed=perf_counter() - start, estimate=estimate)
'''),
    "signal-processing": Experiment(
        ("box", "triangle"), (1, 3), 10,
        {"recording": "sine-2Hz", "noise": 7, "sample_rate": 64},
        "Generate one second of a 2 Hz sine at 64 Hz with seeded Gaussian noise "
        "(standard deviation 0.4). Apply centered three-point filters with periodic "
        "boundaries. Time covers filtering only. SNR compares aligned clean signal "
        "power to residual power over the full second.",
        '''from math import log10, sin, tau
from random import Random
from time import perf_counter


def measure(data, method, passes):
    rng = Random(data["noise"])
    n = data["sample_rate"]
    clean = [sin(tau * 2 * i / n) for i in range(n)]
    y = [x + rng.gauss(0, 0.4) for x in clean]
    center = 1 if method == "box" else 2
    start = perf_counter()
    for _ in range(passes):
        y = [(y[i - 1] + center * y[i] + y[(i + 1) % n]) / (center + 2) for i in range(n)]
    seconds = perf_counter() - start
    error = sum((x - z) ** 2 for x, z in zip(clean, y))
    return dict(snr=10 * log10(sum(x * x for x in clean) / error), elapsed=seconds)
'''),
    "time-series": Experiment(
        ("trailing-mean", "weekday-mean"), (1, 2), 42,
        {"series": "daily-demand-v1", "split": "days-14-21-28", "horizons": "days-1-2-3",
         "items": [base + offset for offset in (0, 4, 1, 5, 2) for base in (10, 12, 14, 16, 18, 8, 6)]},
        "Forecast daily demand in items. At zero-based cutoffs 14, 21 and 28, use the "
        "preceding one or two weeks to predict the next three days together. The trailing "
        "mean averages all days once per cutoff. The weekday mean averages only matching "
        "weekdays for each lead. MAE weights all nine held-out predictions equally. "
        "These are validation scores used to choose lookback, not independent test scores.",
        '''def forecast(history, method):
    if method == "trailing-mean":
        return [sum(history) / len(history)] * 3, len(history)
    if method == "weekday-mean":
        groups = [history[day::7] for day in range(3)]
        return [sum(group) / len(group) for group in groups], sum(map(len, groups))
    raise ValueError("unknown forecasting method")


def measure(data, method, lookback):
    items = data["items"]
    if lookback not in (1, 2) or len(items) < 31:
        raise ValueError("need one or two weeks of history and data through day 30")
    terms = 0
    forecasts = []
    errors = []
    for cutoff in (14, 21, 28):
        history = items[cutoff - 7 * lookback:cutoff]
        predictions, count = forecast(history, method)
        terms += count
        forecasts.append(dict(cutoff=cutoff, predictions=predictions))
        for day, prediction in enumerate(predictions, start=cutoff):
            errors.append(abs(items[day] - prediction))
    return dict(mae=sum(errors) / len(errors), terms=terms, forecasts=forecasts)
'''),
}
