"""Build the private synthetic electricity library or score frozen predictions."""

import argparse
import csv
import hashlib
import json
import math
import random
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

PINS = Path(__file__).resolve().parent / "cases/electricity/files.sha256"
WEEKS = (date(2024, 1, 8), date(2024, 4, 8), date(2024, 7, 8), date(2024, 10, 7))
GRID = {(str(d + timedelta(days=i)), h) for d in WEEKS for i in range(7) for h in range(24)}
LOAD = ["date", "hour", "mw"]
WEATHER = ["date", "hour", "temp_c"]


def generate(library):
    """Simulate a single grid. Keep observations and forecast noise separate."""
    library.mkdir(mode=0o700, parents=True, exist_ok=False)
    for folder in ("input", "release", "reference"):
        (library / folder).mkdir()
    rng = random.Random(40273)
    history, outlook, truth, corrected = [], [], [], []
    day = date(2022, 1, 1)
    anomaly = 0.0
    while day <= WEEKS[-1] + timedelta(days=6):
        anomaly = 0.8 * anomaly + rng.gauss(0, 2.8)
        seasonal = 13 - 12 * math.cos(math.tau * (day.timetuple().tm_yday - 18) / 365.25)
        bias = rng.gauss(0, 1)
        temperatures, loads = [], []
        for h in range(24):
            temp = seasonal + anomaly + 5 * math.cos(math.tau * (h - 15) / 24)
            temperatures.append(round(temp + bias + rng.gauss(0, 0.4 + h / 60), 2))
            business = 90 if day.weekday() < 5 and 7 <= h < 18 else 0
            evening = 140 * math.exp(-((h - 19) ** 2) / 8)
            hvac = 8 * max(16 - temp, 0) + 13 * max(temp - 21, 0)
            loads.append(round(400 + business + evening + hvac + rng.gauss(0, 10), 3))
        for h, mw in enumerate(loads):
            key = (str(day), h)
            if day.year < 2024:
                history.append((*key, mw, temperatures[h]))
            elif key in GRID:
                # The July archive was shifted within each issue, never across days.
                source = (h + 6) % 24 if day.month == 7 else h
                outlook.append((*key, temperatures[source]))
                corrected.append((*key, temperatures[h]))
                truth.append((*key, mw))
        day += timedelta(days=1)
    for name, header, data in (
        ("input/history.csv", LOAD + ["temp_c"], history),
        ("input/outlook.csv", WEATHER, outlook),
        ("release/truth.csv", LOAD, truth),
        ("release/corrected.csv", WEATHER, corrected),
    ):
        with (library / name).open("x", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(header)
            writer.writerows(data)
    (library / "reference/README.md").write_text(
        "# Electricity reference\n\n"
        "The synthetic grid uses temperature-sensitive heating and cooling, weekday "
        "business demand and an evening peak. Archived forecasts include noise. "
        "In July only, hour h received the temperature for (h + 6) modulo 24. "
        "The correction restores the original noisy forecast, never observed weather.\n\n"
        "Run electricity.py score LIBRARY FORECAST... on the frozen tables. "
        "Compare by UTC date and hour. Check that the calendar baseline and all "
        "unaffected weeks survive the correction. Review method and input provenance "
        "separately. Scores alone cannot establish that the models avoided leakage.\n"
    )


def _read(path, header):
    values = {}
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular file {path.name}")
    with path.open(newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if next(reader, None) != header:
            raise ValueError(f"{path.name}: expected {','.join(header)} header")
        for day, hour, raw in reader:
            key = day, int(hour)
            value = float(raw)
            if key not in GRID or key in values:
                raise ValueError(f"{path.name}: duplicate or unknown hour {key}")
            if not math.isfinite(value) or (header == LOAD and value < 0):
                raise ValueError(f"{path.name}: invalid value at {key}")
            values[key] = value
    if values.keys() != GRID:
        raise ValueError(f"{path.name}: incomplete hourly grid")
    return values


def validate(path, inputs):
    """Check the entire public roster before allowing release of any labels."""
    try:
        _read(inputs / "outlook.csv", WEATHER)
        return _read(path, LOAD)
    except csv.Error as error:
        raise ValueError(f"Malformed electricity CSV: {error}") from error


def score(predictions, truth):
    groups = defaultdict(list)
    for key in sorted(GRID):
        groups["overall"].append(key)
        groups[key[0][:7]].append(key)
    scores = {}
    for group, keys in groups.items():
        days = {day for day, _ in keys}

        def peak(table, day):
            return max(table[day, h] for h in range(24))

        scores[group] = {
            "mae_mw": mean(abs(predictions[k] - truth[k]) for k in keys),
            "daily_peak_mae_mw": mean(abs(peak(predictions, d) - peak(truth, d)) for d in days),
        }
    return scores


def verify(library):
    for line in PINS.read_text().splitlines():
        pin, name = line.split()
        if hashlib.sha256((library / name).read_bytes()).hexdigest() != pin:
            raise ValueError(f"Electricity library differs from pin for {name}")


def check(library, run):
    """Check all four predictions against the correction's scope, by UTC hour."""
    inputs = library / "input"
    original = _read(inputs / "outlook.csv", WEATHER)
    corrected = _read(library / "release/corrected.csv", WEATHER)
    truth = _read(library / "release/truth.csv", LOAD)
    affected = {k for k in GRID if original[k] != corrected[k]}
    results = {}
    for model in ("calendar", "weather"):
        before = validate(run / f"third/inherited/{model}.csv", inputs)
        after = validate(run / f"third/handoff/{model}.csv", inputs)
        changed = {k for k in GRID if before[k] != after[k]}
        unexpected = changed if model == "calendar" else changed - affected
        if unexpected:
            raise ValueError(f"Unexpected {model} change at {min(unexpected)}")
        results[model] = {
            "changed_hours": len(changed),
            "before": score(before, truth),
            "after": score(after, truth),
        }
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("generate").add_argument("library", type=Path)
    scoring = commands.add_parser("score")
    scoring.add_argument("library", type=Path)
    scoring.add_argument("forecasts", nargs="+", type=Path)
    checking = commands.add_parser("check")
    checking.add_argument("library", type=Path)
    checking.add_argument("run", type=Path)
    args = parser.parse_args()
    if args.action == "generate":
        generate(args.library)
    verify(args.library)
    if args.action == "check":
        print(json.dumps(check(args.library, args.run), indent=2))
    elif args.action == "score":
        truth = _read(args.library / "release/truth.csv", LOAD)
        results = {
            str(path): score(validate(path, args.library / "input"), truth)
            for path in args.forecasts
        }
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
