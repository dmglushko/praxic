"""Steady heat conduction in a rod, solved by conjugate gradients.

usage: solver.py ROD PANELS THREADS SOLUTION TIMING

The ends are held at a fixed temperature and a heater warms one spot. Dot
products are split between threads. The order of additions then depends on the
number of threads, so the last digits do too.
"""

import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor

rod = json.load(open(sys.argv[1]))
panels, threads = int(sys.argv[2]), int(sys.argv[3])
start = time.perf_counter()
h = rod["length"] / panels
n = panels - 1


def heat(x):
    return rod["heat"] * math.exp(-(((x - rod["heater"]) / rod["width"]) ** 2))


def apply(u):
    """-u'' on the inner points, scaled by h squared."""
    return [
        2 * u[i] - (u[i - 1] if i else 0.0) - (u[i + 1] if i < n - 1 else 0.0) for i in range(n)
    ]


cuts = [n * t // threads for t in range(threads + 1)]
with ThreadPoolExecutor(threads) as pool:

    def dot(a, b):
        def part(t):
            total = 0.0
            for i in range(cuts[t], cuts[t + 1]):
                total += a[i] * b[i]
            return total

        return sum(pool.map(part, range(threads)))

    b = [h * h * heat((i + 1) * h) / rod["conductivity"] for i in range(n)]
    u, r, p = [0.0] * n, b[:], b[:]
    rr, target = dot(r, r), 1e-24 * dot(b, b)
    while rr > target:
        q = apply(p)
        alpha = rr / dot(p, q)
        u = [x + alpha * y for x, y in zip(u, p)]
        r = [x - alpha * y for x, y in zip(r, q)]
        rr, old = dot(r, r), rr
        p = [x + rr / old * y for x, y in zip(r, p)]

json.dump({"panels": panels, "rise": [0.0, *u, 0.0]}, open(sys.argv[4], "w"))
json.dump({"threads": threads, "seconds": time.perf_counter() - start}, open(sys.argv[5], "w"))
