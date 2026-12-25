"""Put a solution back into the equations. usage: residual.py ROD SOLUTION REPORT"""

import json
import math
import sys

rod, solution = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
u, h = solution["rise"], rod["length"] / solution["panels"]
worst = scale = 0.0
for i in range(1, len(u) - 1):
    source = rod["heat"] * math.exp(-(((i * h - rod["heater"]) / rod["width"]) ** 2))
    flow = rod["conductivity"] * (2 * u[i] - u[i - 1] - u[i + 1]) / h**2
    worst, scale = max(worst, abs(flow - source)), max(scale, source)
json.dump({"relative_residual": worst / scale}, open(sys.argv[3], "w"))
