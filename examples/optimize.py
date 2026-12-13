"""Plan a round trip through every stop on a hilly island."""

import json
import math
import random

from praxic import compare, experiment_main, load_value, python_stage


@python_stage
def travel_times(inputs, *, stops, seed):
    rng = random.Random(seed)
    points = [(rng.random(), rng.random()) for _ in range(stops)]
    # Steep roads are slow. A detour via another stop can save time.
    times = [
        [math.dist(a, b) + 4 * (a[1] - b[1]) ** 2 for b in points]
        for a in points
    ]
    # Floyd-Warshall computes the fastest trip between every pair.
    for k, via in enumerate(times):
        for row in times:
            to_k = row[k]
            for j, onward in enumerate(via):
                row[j] = min(row[j], to_k + onward)
    return times


@python_stage
def tour(inputs, *, start, method):
    times = json.loads(inputs["times"].read_text())
    remaining = set(range(len(times))) - {start}
    route = [start]
    while remaining:
        stop = min(remaining, key=times[route[-1]].__getitem__)
        route.append(stop)
        remaining.remove(stop)
    route.append(start)

    def cost():
        return sum(times[a][b] for a, b in zip(route, route[1:]))

    greedy = cost()
    if method == "2-opt":
        # Reverse a segment when reconnecting its two ends shortens the tour.
        improved = True
        while improved:
            improved = False
            for i in range(1, len(route) - 2):
                for j in range(i + 1, len(route) - 1):
                    a, b = route[i - 1], route[i]
                    c, d = route[j], route[j + 1]
                    if times[a][c] + times[b][d] < times[a][b] + times[c][d] - 1e-12:
                        route[i:j + 1] = reversed(route[i:j + 1])
                        improved = True
    total = cost()
    return {"travel_time": total, "savings_pct": 100 * (1 - total / greedy)}


def experiment(run):
    times = travel_times(run, stops=100, seed=42)
    # Counting needs the choice labels, but the matrix may not exist yet.
    starts = {"central": 0, "remote": 1}
    if not times.content_id.startswith("dryrun:"):
        totals = list(map(sum, load_value(times)))
        starts = {"central": totals.index(min(totals)), "remote": totals.index(max(totals))}
    start = compare("start", starts)
    method = compare("method", ["greedy", "2-opt"])
    result = tour(run, inputs={"times": times}, start=start, method=method)
    if not run.dry_run:
        return load_value(result)


if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
