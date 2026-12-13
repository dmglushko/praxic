"""First-order decay. Praxic contributors, Apache-2.0."""

import argparse
import json
import math
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rates", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--method", choices=["euler", "heun"], required=True)
    parser.add_argument("--steps", type=int, required=True)
    parser.add_argument("--endpoint", type=Path, required=True)
    parser.add_argument("--info", type=Path, required=True)
    args = parser.parse_args()
    rate = json.loads(args.rates.read_text())[args.case]
    if type(rate) not in (int, float) or not math.isfinite(rate) or not 0 < rate <= args.steps:
        parser.error("expected a positive rate with rate times step size at most one")

    calls = 0

    def derivative(y):
        nonlocal calls
        calls += 1
        return -rate * y

    h = 1 / args.steps
    y = 1.0
    for _ in range(args.steps):
        slope = derivative(y)
        if args.method == "heun":
            slope = (slope + derivative(y + h * slope)) / 2
        y += h * slope

    exact = math.exp(-rate)
    args.endpoint.write_text(json.dumps({"estimate": y, "exact": exact}))
    args.info.write_text(json.dumps({"error": abs(y - exact), "calls": calls}))


if __name__ == "__main__":
    main()
