import json
import os
from pathlib import Path
import subprocess
import sys

from praxic import paired_uncertainty, review_protocol, verify
from praxic.cli import main


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
REVIEW = EXAMPLES / "replications-review.json"


def test_paired_replications(tmp_path, capsys):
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

    saved = str(tmp_path / "cold")
    assert main(["compare", saved, str(tmp_path / "warm"), "--all-outputs", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"
    assert main(["compare", saved, saved, "--all-outputs", "--metric", "error", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    columns = str(EXAMPLES / "replications-columns.json")
    table = tmp_path / "export"
    args = [saved, str(table), "--columns", columns, "--json"]
    assert main(["table", "export", *args]) == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["rows"] == 24
    assert main(["table", "check", *args]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"
    csv = table / "table.csv"
    assert review_protocol(csv, REVIEW)["pairs"] == pairs
    assert main(["uncertainty", str(csv), "--protocol", str(REVIEW), "--replicate", "seed", "--json"]) == 0
    from_csv = json.loads(capsys.readouterr().out)
    assert from_csv["review"]["source_sha256"] == exported["table_sha256"]
    assert from_csv["groups"] == paired_uncertainty(saved, REVIEW, replicate="seed")["groups"]
    group, = from_csv["groups"]
    assert group["counts"] == {"improved": 7, "regressed": 5, "unchanged": 0}
    assert group["summary"]["n"] == 12
    csv.write_bytes(csv.read_bytes().replace(b"seed-01", b"seed-99"))
    assert main(["table", "check", *args]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "mismatch"
    assert main(["uncertainty", str(csv), "--protocol", str(REVIEW), "--replicate", "seed", "--json"]) == 3
    assert json.loads(capsys.readouterr().out)["groups"] == []
    duplicated = tmp_path / "columns.json"
    duplicated.write_text('{"seed":"seed","seed":"method"}')
    assert main(["table", "check", saved, str(table), "--columns", str(duplicated), "--json"]) == 2
    assert "duplicate" in json.loads(capsys.readouterr().out)["error"]
