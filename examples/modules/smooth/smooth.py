"""Centered moving mean or median. An ordinary script: run it by hand with the same flags."""

import argparse
import statistics

from series import read_series, write_series


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signal", required=True)
    parser.add_argument("--window", type=int, default=5)
    parser.add_argument("--method", choices=["mean", "median"], default="mean")
    parser.add_argument("--smoothed", required=True)
    args = parser.parse_args()

    times, values = read_series(args.signal)
    half = args.window // 2
    stat = statistics.fmean if args.method == "mean" else statistics.median
    smoothed = [stat(values[max(0, i - half):i + half + 1]) for i in range(len(values))]
    write_series(args.smoothed, times, smoothed)


if __name__ == "__main__":
    main()
