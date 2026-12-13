"""Read and write t,value CSV series with the standard library only."""

import csv


def read_series(path):
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    return [float(r["t"]) for r in rows], [float(r["value"]) for r in rows]


def write_series(path, times, values):
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["t", "value"])
        writer.writerows([[f"{t:.6g}", f"{v:.6f}"] for t, v in zip(times, values)])
