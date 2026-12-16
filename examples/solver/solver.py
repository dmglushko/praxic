"""Count paths across a square grid using only right and down steps."""

import json
import math
import sys
import time

case, method = sys.argv[1:]
size = {"easy": 4, "hard": 30}[case]
if method == "baseline":
    time.sleep(0.05)  # Simulate setup cost so the demo can show a measurable difference.
    row = [1] * (size + 1)
    for _ in range(size):
        for column in range(1, size + 1):
            row[column] += row[column - 1]
    paths = row[-1]
elif method == "candidate":
    paths = math.comb(2 * size, size)
else:
    raise ValueError(method)
print(json.dumps({"paths": paths}))
