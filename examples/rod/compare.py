"""Largest difference between two solutions. usage: compare.py A B REPORT"""

import json
import sys

a, b = (json.load(open(f))["rise"] for f in sys.argv[1:3])
worst = max(abs(x - y) for x, y in zip(a, b, strict=True))
json.dump({"identical": a == b, "largest_difference": worst}, open(sys.argv[3], "w"))
