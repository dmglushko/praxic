"""How often do two people in a room share a birthday?"""

import math
import random
import statistics

from praxic import experiment_main, load_value, python_stage


@python_stage
def birthdays(inputs, *, people, rooms, seed):
    rng = random.Random(seed)
    matches = 0
    for _ in range(rooms):
        days = {rng.randrange(365) for _ in range(people)}
        matches += len(days) < people
    return matches / rooms


def experiment(run):
    people = 23
    # Give each replication its own random stream and cache entry.
    samples = [
        birthdays(run, people=people, rooms=5000, seed=seed)
        for seed in range(8)
    ]
    if run.dry_run:
        return

    estimates = [load_value(sample) for sample in samples]
    probability = statistics.mean(estimates)
    exact = 1 - math.prod(1 - i / 365 for i in range(people))
    return {
        "probability": probability,
        "standard_error": statistics.stdev(estimates) / math.sqrt(len(estimates)),
        "absolute_error": abs(probability - exact),
    }


if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
