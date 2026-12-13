"""Root mean square and largest absolute error between two t,value CSV series."""

import argparse
import csv
import json
import math


def values(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return [float(row["value"]) for row in csv.DictReader(fh)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--estimate", required=True)
    parser.add_argument("--reference", required=True)
    parser.add_argument("--errors", required=True)
    parser.add_argument("--info")
    args = parser.parse_args()

    estimate, reference = values(args.estimate), values(args.reference)
    if len(estimate) != len(reference):
        raise SystemExit(f"series lengths differ: {len(estimate)} and {len(reference)}")
    diffs = [abs(a - b) for a, b in zip(estimate, reference)]
    result = {"rmse": math.sqrt(sum(d * d for d in diffs) / len(diffs)), "max_error": max(diffs)}
    with open(args.errors, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    if args.info:
        with open(args.info, "w", encoding="utf-8") as fh:
            json.dump(result, fh)


if __name__ == "__main__":
    main()
