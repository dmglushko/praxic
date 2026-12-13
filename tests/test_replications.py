import csv
import json
import os
from pathlib import Path
import subprocess
import sys

from praxic import review_protocol, verify


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
REVIEW = EXAMPLES / "replications-review.json"


def test_paired_replications(tmp_path):
    def run(directory):
        subprocess.run(
            [sys.executable, EXAMPLES / "replications.py", "--out", directory],
            env={**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache")},
            check=True,
        )
        report = json.loads((directory / "report.json").read_text())
        assert report["branch_count"] == 24
        evidence = verify(directory, EXAMPLES / "replications-checks.json")
        assert evidence["status"] == "pass"
        assert evidence["summary"]["pass"] == 2
        review = review_protocol(directory, REVIEW)
        assert review["status"] == "comparable"
        return report, review["pairs"]

    cold, pairs = run(tmp_path / "cold")
    warm, cached_pairs = run(tmp_path / "warm")
    assert cold["cache_misses"] == warm["cache_hits"] == 24
    assert warm["cache_misses"] == 0
    assert cached_pairs == pairs
    assert [p["match"] for p in pairs] == [
        {"case": "x8", "seed": f"seed-{i:02}"} for i in range(1, 13)
    ]
    assert all(p["baseline"]["cost"] == p["candidate"]["cost"] == 8 for p in pairs)
    assert [p["direction"] for p in pairs].count("improved") == 7
    assert [p["direction"] for p in pairs].count("regressed") == 5

    # Keep only branch outputs and strip the wide report's column prefix.
    table = tmp_path / "observations.csv"
    with (tmp_path / "cold" / "report.csv").open(newline="") as src, table.open("w", newline="") as dst:
        reader = csv.DictReader(src)
        columns = [key for key in reader.fieldnames if key.startswith("res.")]
        writer = csv.writer(dst)
        writer.writerow([key.removeprefix("res.") for key in columns])
        for row in reader:
            writer.writerow([row[key] for key in columns])
    assert review_protocol(table, REVIEW)["pairs"] == pairs
