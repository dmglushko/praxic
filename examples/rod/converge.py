"""Estimate the peak and its error from three meshes.

usage: converge.py ROD COARSE MEDIUM FINE REPORT
"""

import json
import math
import sys


def peak(u):
    """The top of a parabola through the hottest point and its neighbours."""
    i = max(range(1, len(u) - 1), key=u.__getitem__)
    left, middle, right = u[i - 1 : i + 2]
    return middle + (right - left) ** 2 / (8 * (2 * middle - left - right))


ends = json.load(open(sys.argv[1]))["ends"]
coarse, medium, fine = (peak(json.load(open(f))["rise"]) for f in sys.argv[2:5])
report = {
    "peak": round(ends + fine, 6),
    "order": round(math.log2(abs(medium - coarse) / abs(fine - medium)), 3),
    "error": round(abs(fine - medium) / 3, 8),
}
json.dump(report, open(sys.argv[5], "w"))
