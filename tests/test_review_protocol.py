from __future__ import annotations

import copy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from praxic.review import review_methods, review_protocol

ROOT = Path(__file__).resolve().parents[1]
REF_A, REF_B = "a" * 64, "b" * 64


def obs(case, method, step, error, calls, **extra):
    return {"case": case, "method": method, "step": step, "error": error, "calls": calls, **extra}


ROWS = [
    obs("p", "a", 4, 0.5, 4), obs("p", "a", 8, 0.05, 8), obs("p", "b", 4, 0.01, 5),
    obs("q", "a", 4, 0.2, 4), obs("q", "a", 8, 0.02, 8), obs("q", "b", 4, 0.3, 5), obs("q", "b", 8, 0.01, 9),
]
PROTOCOL = {
    "format": "praxic-review-protocol",
    "version": 1,
    "name": "synthetic",
    "review": {"match": ["case"], "method": "method", "baseline": "a", "candidate": "b",
               "progress": "step", "quality": "error", "better": "lower", "cost": "calls", "target": 0.1},
    "units": {"quality": "absolute error", "cost": "calls"},
    "cases": [{"match": {"case": "p"}}, {"match": {"case": "q"}}],
}


def protocol(**changes):
    doc = copy.deepcopy(PROTOCOL)
    doc.update(changes)
    return doc


def run(rows, doc=None):
    result = review_protocol(rows, PROTOCOL if doc is None else doc)
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def test_matches_plain_review_and_keeps_declared_case_order():
    result = run(list(reversed(ROWS)))
    plain = review_methods(list(reversed(ROWS)), **PROTOCOL["review"])
    assert result["status"] == plain["status"] == "comparable"
    assert [p["match"]["case"] for p in result["pairs"]] == ["p", "q"]
    assert sorted(result["pairs"], key=lambda p: p["match"]["case"]) == \
        sorted(plain["pairs"], key=lambda p: p["match"]["case"])
    assert result["protocol"] == {"format": "praxic-review-protocol", "version": 1, "name": "synthetic",
                                  "sha256": None}
    assert result["checks"]["declared_cases"] == 2 and result["checks"]["observations"] == 7


def test_case_missing_for_both_methods_is_detected():
    doc = protocol(cases=[*PROTOCOL["cases"], {"match": {"case": "r"}}])
    assert review_methods(ROWS, **PROTOCOL["review"])["status"] == "comparable"
    result = run(ROWS, doc)
    assert result["status"] == "incomplete" and result["pairs"] == []
    assert result["issues"] == ["missing case {'case': 'r'}: no observations of both methods"]


def test_case_missing_for_one_method_or_undeclared():
    result = run([r for r in ROWS if not (r["case"] == "p" and r["method"] == "b")])
    assert result["issues"] == ["missing case {'case': 'p'}: no observations of 'b'"]
    result = run([*ROWS, obs("z", "a", 4, 0.1, 1), obs("z", "b", 4, 0.1, 1)])
    assert result["status"] == "incomplete"
    assert result["issues"] == ["row 7 has undeclared case {'case': 'z'}", "row 8 has undeclared case {'case': 'z'}"]
    # Other methods are ignored, as in review_methods.
    assert run([*ROWS, obs("z", "c", 4, 0.1, 1)])["status"] == "comparable"


def test_replicate_identity_is_part_of_each_case():
    rows = [{**r, "seed": s} for s in (1, 2) for r in ROWS]
    review = {**PROTOCOL["review"], "match": ["case", "seed"]}
    cases = [{"match": {"case": c, "seed": s}} for c in ("p", "q") for s in (1, 2)]
    assert run(rows, protocol(review=review, cases=cases))["status"] == "comparable"
    result = run(rows, protocol(review=review, cases=[*cases, {"match": {"case": "p", "seed": 3}}]))
    assert result["issues"] == ["missing case {'case': 'p', 'seed': 3}: no observations of both methods"]
    # Without the replicate column, repeated observations are ambiguous.
    assert "include replicate IDs" in run(rows)["issues"][0]
    # Scalar type matters: seed "1" is not seed 1.
    bad = [{"match": {"case": c, "seed": str(s)}} for c in ("p", "q") for s in (1, 2)]
    assert run(rows, protocol(review=review, cases=bad))["status"] == "incomplete"


def test_reference_digest_per_case():
    artifact = {"$artifact": {"path": "ref.bin", "content_id": REF_B}}
    rows = [{**r, "ref": REF_A if r["case"] == "p" else artifact} for r in ROWS]
    cases = [{"match": {"case": "p"}, "reference": REF_A}, {"match": {"case": "q"}, "reference": REF_B}]
    doc = protocol(reference_column="ref", cases=cases)
    result = run(rows, doc)
    assert result["status"] == "comparable" and result["checks"]["references"] == 2
    # An undeclared reference is not checked.
    assert run(rows, protocol(reference_column="ref", cases=[cases[0], {"match": {"case": "q"}}]))["status"] \
        == "comparable"
    rows[3] = {**rows[3], "ref": REF_A}
    result = run(rows, doc)
    assert result["status"] == "incomplete" and not result["pairs"]
    assert result["issues"] == ["row 3 reference 'ref' does not match the declared digest for {'case': 'q'}"]
    rows[3] = {k: v for k, v in rows[3].items() if k != "ref"}
    assert run(rows, doc)["issues"][0].startswith("row 3 reference")


def test_unit_columns_must_match_declared_units():
    rows = [{**r, "cost_unit": "calls"} for r in ROWS]
    doc = protocol(unit_columns={"cost": "cost_unit"})
    assert run(rows, doc)["status"] == "comparable"
    rows[-1]["cost_unit"] = "seconds"
    result = run(rows, doc)
    assert result["status"] == "incomplete"
    assert result["issues"] == ["row 6 'calls' unit 'seconds' in 'cost_unit' differs from declared 'calls'"]


def test_invalidating_constraint_prevents_pairs():
    doc = protocol(constraints=[{"name": "nonnegative", "column": "error", "op": ">=", "value": 0}])
    assert run(ROWS, doc)["status"] == "comparable"
    rows = [*ROWS[:-1], obs("q", "b", 8, -0.01, 9)]
    result = run(rows, doc)
    assert result["status"] == "incomplete" and not result["pairs"]
    assert result["issues"] == ["row 6 fails constraint 'nonnegative'"]
    assert result["checks"]["constraints"] == [{"name": "nonnegative", "on_failure": "invalidate", "failed_rows": [6]}]
    # A missing value fails the constraint.
    rows = [*ROWS[:-1], {k: v for k, v in ROWS[-1].items()}, {"case": "q", "method": "c"}]
    assert run(rows, protocol(constraints=[{"name": "flag", "column": "ok", "op": "==", "value": 1}]))["issues"]


def test_excluding_constraint_disqualifies_observations():
    rows = [{**r, "converged": 0 if r["calls"] == 5 else 1} for r in ROWS]
    doc = protocol(constraints=[{"name": "converged", "column": "converged", "op": "==", "value": 1,
                                 "on_failure": "exclude"}])
    result = run(rows, doc)
    assert result["checks"]["excluded_rows"] == [2, 5]
    # Case p has no admissible candidate observation left.
    assert result["status"] == "unmet"
    assert result["issues"] == ["no admissible observation of 'b' meets the requested bound for {'case': 'p'}"]
    pair_p, pair_q = result["pairs"]
    assert pair_p["candidate"] is None and pair_q["candidate"]["index"] == 6


def test_integer_constraint_and_csv_source(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text("case,method,step,error,calls\n"
                    + "".join(f"{r['case']},{r['method']},{r['step']},{r['error']},{r['calls']}\n" for r in ROWS))
    doc = protocol(constraints=[{"name": "whole", "column": "calls", "op": "integer"}])
    result = run(path, doc)
    assert result["status"] == "comparable"
    assert result["source"] == "csv" and result["source_sha256"] == sha256(path.read_bytes()).hexdigest()
    path.write_text(path.read_text().replace(",9\n", ",9.5\n"))
    assert run(path, doc)["issues"] == ["row 6 fails constraint 'whole'"]
    # CSV case fields stay strings, so a numeric case declaration never matches.
    numeric = tmp_path / "numeric.csv"
    numeric.write_text("case,method,step,error,calls\n1,a,1,0.1,1\n1,b,1,0.1,1\n")
    result = run(numeric, protocol(cases=[{"match": {"case": 1}}]))
    assert result["status"] == "incomplete"
    assert "row 0 has undeclared case {'case': '1'}" in result["issues"]


def test_rows_are_read_once():
    consumed = []

    def rows():
        for row in ROWS:
            consumed.append(row)
            yield row

    assert run(rows())["status"] == "comparable"
    assert len(consumed) == len(ROWS)


def test_artifact_case_identity():
    def artifact(cid):
        return {"$artifact": {"path": "data.bin", "content_id": cid}}

    rows = [{**r, "case": artifact(REF_A if r["case"] == "p" else REF_B)} for r in ROWS]
    cases = [{"match": {"case": {"content_id": REF_A}}}, {"match": {"case": {"content_id": REF_B}}}]
    result = run(rows, protocol(cases=cases))
    assert result["status"] == "comparable"
    assert [p["match"] for p in result["pairs"]] == [{"case": {"content_id": REF_A}}, {"case": {"content_id": REF_B}}]


def test_file_digests_and_quadrature_example(tmp_path):
    out = tmp_path / "run"
    subprocess.run([sys.executable, ROOT / "examples" / "quadrature.py", "--out", out], check=True,
                   env={**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache")}, capture_output=True)
    path = ROOT / "examples" / "quadrature-review.json"
    result = run(out, path)
    assert result["status"] == "comparable"
    assert result["protocol"]["sha256"] == sha256(path.read_bytes()).hexdigest()
    assert result["source_sha256"] == sha256((out / "report.json").read_bytes()).hexdigest()
    assert [(p["match"]["case"], p["baseline"]["cost"], p["candidate"]["cost"]) for p in result["pairs"]] \
        == [("exp", 16, 5), ("x4", 16, 5)]
    assert result["checks"]["observations"] == 16
    plain = review_methods(out, **json.loads(path.read_text())["review"])
    assert plain["pairs"] == result["pairs"]


def test_data_errors_are_incomplete(tmp_path):
    assert run([*ROWS, obs("p", "a", 4, 0.1, 1)])["status"] == "incomplete"
    missing = tmp_path / "missing"
    missing.mkdir()
    with pytest.raises(OSError):
        review_protocol(missing, PROTOCOL)
    with pytest.raises(OSError):
        review_protocol(ROWS, tmp_path / "absent.json")
    bad = tmp_path / "report.json"
    bad.write_text("{}")
    result = run(bad)
    assert result["status"] == "incomplete" and result["checks"] is None
    assert result["issues"] == ["expected a saved run"]


def without(key):
    return {k: v for k, v in PROTOCOL.items() if k != key}


@pytest.mark.parametrize("doc, message", [
    (protocol(format="praxic-verification-protocol"), "format must be"),
    (protocol(version=2), "unsupported version"),
    (protocol(version=True), "unsupported version"),
    (without("cases"), "document lacks cases"),
    (protocol(extra=1), "unknown field extra"),
    (protocol(name=" "), "name must be"),
    (protocol(cases=[]), "cases must be a nonempty list"),
    (protocol(cases=[{"match": {"case": "p"}}, {"match": {"case": "p"}}]), "repeats case"),
    (protocol(cases=[{"match": {"case": "p", "seed": 1}}]), "unknown field seed"),
    (protocol(cases=[{"match": {}}]), "lacks case"),
    (protocol(cases=[{"match": {"case": ""}}]), "is blank"),
    (protocol(cases=[{"match": {"case": [1]}}]), "must be a scalar"),
    (protocol(cases=[{"match": {"case": {"content_id": "A" * 64}}}]), "content_id"),
    (protocol(cases=[{"match": {"case": "p"}, "reference": REF_A}]), "without reference_column"),
    (protocol(reference_column="ref", cases=[{"match": {"case": "p"}, "reference": "x"}]), "hex digest"),
    (protocol(reference_column="case"), "must differ"),
    (protocol(units={"cost": "calls"}), "units lacks quality"),
    (protocol(units={"quality": "e", "cost": ""}), "units.cost"),
    (protocol(units={"quality": "e", "cost": "c", "time": "s"}), "unknown field time"),
    (protocol(unit_columns={"progress": "u"}), "unknown field progress"),
    (protocol(unit_columns={"cost": "u", "quality": "u"}), "distinct"),
    (protocol(unit_columns={"cost": "step"}), "must differ"),
    (protocol(review={**PROTOCOL["review"], "budget": 3}), "exactly one of target or budget"),
    (protocol(review={k: v for k, v in PROTOCOL["review"].items() if k != "target"}), "exactly one"),
    (protocol(review={**PROTOCOL["review"], "better": "up"}), "better must be"),
    (protocol(review={**PROTOCOL["review"], "candidate": "a"}), "two distinct methods"),
    (protocol(review={**PROTOCOL["review"], "match": "case"}), "nonempty list"),
    (protocol(review={**PROTOCOL["review"], "match": [["case"]]}), "must be strings"),
    (protocol(constraints={}), "constraints must be a list"),
    (protocol(constraints=[{"name": "c", "column": "x", "op": "~", "value": 1}]), "op must be"),
    (protocol(constraints=[{"name": "c", "column": "x", "op": "<"}]), "value is required"),
    (protocol(constraints=[{"name": "c", "column": "x", "op": "integer", "value": 1}]), "not allowed"),
    (protocol(constraints=[{"name": "c", "column": "x", "op": "<", "value": True}]), "finite number"),
    (protocol(constraints=[{"name": "c", "column": "x", "op": "<", "value": 1, "on_failure": "warn"}]), "on_failure"),
    (protocol(constraints=[{"name": "c", "column": "x", "op": "integer"}] * 2), "distinct"),
])
def test_invalid_declarations_raise(doc, message):
    with pytest.raises(ValueError, match=message):
        review_protocol(ROWS, doc)


def test_invalid_protocol_files_raise(tmp_path):
    path = tmp_path / "protocol.json"
    text = json.dumps(PROTOCOL)
    for bad, message in [
        (text.replace('"version": 1', '"version": 1, "version": 1'), "duplicate JSON key"),
        (text.replace('"target": 0.1', '"target": NaN'), "invalid JSON number"),
        ("[", "not valid JSON"),
    ]:
        path.write_text(bad)
        with pytest.raises(ValueError, match=message):
            review_protocol(ROWS, path)
    with pytest.raises(ValueError, match="path or a mapping"):
        review_protocol(ROWS, [PROTOCOL])
    with pytest.raises(ValueError, match="not valid JSON"):
        review_protocol(ROWS, protocol(review={**PROTOCOL["review"], "target": float("nan")}))
