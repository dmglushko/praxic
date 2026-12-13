from __future__ import annotations

import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from praxic import BranchResult, ExperimentReport, review_methods
from praxic.cli import main


def point(name, step, error, calls, case="001"):
    return {"case": case, "method": name, "step": step, "error": error, "calls": calls}


ROWS = [
    point("a", 16, 0.1, 16), point("b", 4, 0.1, 5),
    point("a", 4, 0.5, 4), point("b", 8, 0.01, 9),
    point("a", 8, 0.2, 8), point("b", 16, 0.001, 17),
]
OPTIONS = dict(match=["case"], method="method", baseline="a", candidate="b",
               progress="step", quality="error", cost="calls", better="lower")
CLI = ["--match", "case", "--baseline", "a", "--candidate", "b", "--progress", "step",
       "--quality", "error", "--cost", "calls", "--better", "lower"]


def review(data, **options):
    result = review_methods(data, **{**OPTIONS, **options})
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def test_select_cheapest_actual_point_that_meets_target():
    result = review(iter(ROWS), target=0.1)
    assert result["status"] == "comparable"
    assert result["metric"] == "calls"
    pair, = result["pairs"]
    assert pair["baseline"] == {"index": 0, "progress": 16, "cost": 16, "quality": 0.1}
    assert pair["candidate"] == {"index": 1, "progress": 4, "cost": 5, "quality": 0.1}
    assert pair["delta"] == -11 and pair["direction"] == "improved"


def test_best_quality_within_budget_includes_boundary():
    result = review(ROWS, budget=9)
    assert result["metric"] == "error"
    pair, = result["pairs"]
    assert pair["baseline"]["index"] == 4 and pair["candidate"]["index"] == 3
    assert pair["delta"] == pytest.approx(-0.19)
    assert pair["direction"] == "improved"


def test_higher_is_better_handles_nonmonotonic_runs_and_ties():
    rows = [point("a", 3, 0.8, 12), point("a", 2, 0.8, 12), point("a", 1, 0.7, 12),
            point("b", 2, 0.79, 10), point("b", 4, 0.6, 20)]
    pair, = review(rows, budget=20, better="higher")["pairs"]
    assert pair["baseline"]["progress"] == 2 and pair["candidate"]["progress"] == 2
    assert pair["direction"] == "regressed"
    pair, = review(rows, target=0.75, better="higher")["pairs"]
    assert pair["direction"] == "improved" and pair["delta"] == -2


def test_never_interpolate_or_extrapolate_a_missing_observation():
    result = review(ROWS, budget=4)
    assert result["status"] == "unmet"
    pair, = result["pairs"]
    assert pair["baseline"]["cost"] == 4
    assert pair["candidate"] is pair["delta"] is pair["direction"] is None
    assert review(ROWS, target=0)["status"] == "unmet"


def test_no_pooling_across_replicates_and_no_implicit_case_conversion():
    rows = [dict(row, seed=seed) for seed in (True, 1, 1.0) for row in ROWS]
    assert review(rows, target=0.1)["status"] == "incomplete"
    result = review(rows, target=0.1, match=["case", "seed"])
    assert len(result["pairs"]) == 3
    assert [type(p["match"]["seed"]) for p in result["pairs"]] == [bool, int, float]


@pytest.mark.parametrize("change", [
    {"method": None}, {"step": "16"}, {"error": float("inf")}, {"calls": -1},
    {"step": False}, {"calls": float("nan")}, {"case": ""}, {"case": "different"},
    {"error": None}, {"method": "b"}, {"step": 8.0},
])
def test_bad_row_invalidates_all_pairs(change):
    rows = [*ROWS, dict(ROWS[0], case="extra"), dict(ROWS[1], case="extra")]
    rows[0] = {**rows[0], **change}
    result = review(rows, target=0.5)
    assert result["status"] == "incomplete" and result["issues"] and not result["pairs"]


@pytest.mark.parametrize("options", [
    {}, {"target": 0, "budget": 0}, {"target": True}, {"budget": -1},
    {"target": float("nan")}, {"target": 0, "match": []}, {"target": 0, "match": ["calls"]},
    {"budget": 0, "candidate": "a"}, {"target": 0, "quality": "step"}, {"budget": 1, "better": "x"},
])
def test_invalid_declaration(options):
    with pytest.raises(ValueError):
        review(ROWS, **options)


def test_partial_or_failed_saved_reports_and_case_mismatch(tmp_path):
    branches = [BranchResult(i, {}, {}, [], result=row) for i, row in enumerate(ROWS)]
    ExperimentReport(branches, 0.0).save(tmp_path)
    path = tmp_path / "report.json"
    original = json.loads(path.read_bytes())
    for change in ({"branch_limit": 6}, {"selection": {"case": ["001"]}}, {"dry_run": True}):
        path.write_text(json.dumps({**original, **change}))
        assert review(tmp_path, target=0.1)["status"] == "incomplete"
    original["branches"][-1]["error"] = "failed"
    path.write_text(json.dumps(original))
    assert review(path, target=0.1)["status"] == "incomplete"


@pytest.mark.parametrize("text", [
    "", "a,a\n1,2\n", "case,method,step,error,calls\n1,a,2,3\n",
    "case,method,step,error,calls\n1,a,2,nan,4\n", 'case,method,step,error,calls\n"a',
])
def test_invalid_csv(tmp_path, text):
    path = tmp_path / "rows.csv"
    path.write_text(text)
    result = review(path, target=0.1)
    assert result["status"] == "incomplete" and result["issues"]


def test_csv_cli_and_exit_codes(tmp_path, capsys):
    path = tmp_path / "table.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=ROWS[0].keys())
        writer.writeheader()
        writer.writerows(ROWS)
    args = ["review", str(path), *CLI]
    assert main([*args, "--target", "0.1", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data == review(path, target=0.1)
    assert data["source_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert data["pairs"][0]["match"] == {"case": "001"}
    assert main([*args, "--budget", "0"]) == 1
    assert "unmet" in capsys.readouterr().out
    assert main([*args, "--budget", "-1"]) == 2
    path.write_text("x,y\n")
    assert main([*args, "--budget", "0"]) == 3


def test_quadrature_report_and_plain_csv_agree(tmp_path):
    script = Path(__file__).resolve().parents[1] / "examples" / "quadrature.py"
    out = tmp_path / "run"
    subprocess.run([sys.executable, script, "--out", out], check=True,
                   env={**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache")})
    options = dict(match=["case"], method="method", baseline="midpoint", candidate="simpson",
                   progress="panels", quality="absolute_error", cost="evaluations", better="lower")
    result = review_methods(out, **options, target=0.001)
    assert result["status"] == "comparable"
    assert result["source_sha256"] == sha256((out / "report.json").read_bytes()).hexdigest()
    assert {p["match"]["case"] for p in result["pairs"]} == {"exp", "x4"}
    assert all(p["baseline"]["cost"] == 16 and p["candidate"]["cost"] == 5 for p in result["pairs"])
    csv_options = {**options, "match": ["res.case"], "method": "res.method", "progress": "res.panels",
                   "quality": "res.absolute_error", "cost": "res.evaluations"}
    csv_result = review_methods(out / "report.csv", **csv_options, target=0.001)
    assert [p["delta"] for p in csv_result["pairs"]] == [-11, -11]


def test_changed_reference_or_missing_case_prevents_an_overall_claim():
    def observation(case, method, reference):
        return {**point(method, 1, 0.1, 12, case=case),
                "reference": {"$artifact": {"path": "ref", "content_id": reference * 64}}}

    rows = [observation(case, method, "a") for case in ("first", "second") for method in ("a", "b")]
    options = dict(match=["case", "reference"], target=0.1)
    assert review(rows, **options)["status"] == "comparable"
    assert review(rows[:-1], **options)["status"] == "incomplete"
    rows[-1] = observation("second", "b", "c")
    changed = review(rows, **options)
    assert changed["status"] == "incomplete" and not changed["pairs"]
    assert "missing method" in changed["issues"][0]
