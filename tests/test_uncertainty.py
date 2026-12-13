from __future__ import annotations

import copy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys

import pytest

from praxic.review import review_protocol
from praxic.uncertainty import MAX_TOTAL_DRAWS, paired_uncertainty

ROOT = Path(__file__).resolve().parents[1]
REF = "c" * 64


def obs(case, seed, method, step, error, calls, **extra):
    return {"case": case, "seed": seed, "method": method, "step": step, "error": error, "calls": calls, **extra}


# Baseline "a" reaches error 0.1 at 10 + seed calls, candidate "b" at 6 + seed or 6 + 2 * seed.
def rows_for(cases=("p", "q"), seeds=(1, 2, 3, 4, 5)):
    rows = []
    for case in cases:
        for seed in seeds:
            extra = seed if case == "p" else 2 * seed
            rows += [obs(case, seed, "a", 1, 0.5, 4), obs(case, seed, "a", 2, 0.05, 10 + seed),
                     obs(case, seed, "b", 1, 0.08, 6 + extra)]
    return rows


ROWS = rows_for()
PROTOCOL = {
    "format": "praxic-review-protocol",
    "version": 1,
    "name": "replicated",
    "review": {"match": ["case", "seed"], "method": "method", "baseline": "a", "candidate": "b",
               "progress": "step", "quality": "error", "better": "lower", "cost": "calls", "target": 0.1},
    "units": {"quality": "absolute error", "cost": "calls"},
    "cases": [{"match": {"case": c, "seed": s}} for c in ("p", "q") for s in (1, 2, 3, 4, 5)],
}


def protocol(**changes):
    doc = copy.deepcopy(PROTOCOL)
    doc.update(changes)
    return doc


def cases(values, seeds):
    return [{"match": {"case": c, "seed": s}} for c in values for s in seeds]


def run(rows, doc=None, **options):
    result = paired_uncertainty(rows, PROTOCOL if doc is None else doc, **{"replicate": "seed", **options})
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def test_groups_are_paired_by_replicate_and_summarized_separately():
    result = run(ROWS)
    assert result["status"] == "complete" and result["issues"] == []
    assert result["group_by"] == ["case"] and result["metric"] == "calls" and result["better"] == "lower"
    p, q = result["groups"]
    assert p["match"] == {"case": "p"} and q["match"] == {"case": "q"}
    assert p["replicates"] == [1, 2, 3, 4, 5]
    # Candidate needs 6 + seed calls, baseline 10 + seed: every paired delta is -4 for p.
    assert [x["delta"] for x in p["pairs"]] == [-4] * 5
    assert [x["delta"] for x in q["pairs"]] == [-3, -2, -1, 0, 1]
    assert [(x["baseline"]["index"], x["candidate"]["index"]) for x in q["pairs"]] == \
        [(16, 17), (19, 20), (22, 23), (25, 26), (28, 29)]
    assert q["counts"] == {"improved": 3, "regressed": 1, "unchanged": 1}
    summary = q["summary"]
    assert summary["n"] == 5 and summary["mean"] == -1.0
    assert summary["std"] == pytest.approx(statistics.stdev([-3, -2, -1, 0, 1]))
    assert summary["standard_error"] == pytest.approx(summary["std"] / math.sqrt(5))
    interval = summary["interval"]
    assert -3 <= interval["lower"] < -1 < interval["upper"] <= 1 and interval["confidence"] == 0.95
    assert any("Only 5 replicates" in c for c in q["cautions"])
    # The review result is embedded unchanged as the authority for the pairs.
    review = review_protocol(ROWS, PROTOCOL)
    assert result["review"] == review
    assert [x["candidate"] for g in result["groups"] for x in g["pairs"]] == [x["candidate"] for x in review["pairs"]]


def test_constant_deltas_and_single_replicate_are_flagged():
    p = run(ROWS)["groups"][0]
    assert p["summary"] == {"n": 5, "mean": -4.0, "std": 0.0, "standard_error": 0.0,
                            "interval": {"lower": -4.0, "upper": -4.0, "confidence": 0.95}}
    assert any("Zero observed spread does not show zero uncertainty" in c for c in p["cautions"])

    result = run(rows_for(seeds=(7,)), protocol(cases=cases("pq", (7,))))
    single = result["groups"][1]["summary"]
    assert single == {"n": 1, "mean": 3.0, "std": None, "standard_error": None, "interval": None}
    assert result["status"] == "complete"
    assert "Only one replicate" in result["groups"][1]["cautions"][0]


def test_review_protocol_is_called_once_and_rows_are_read_once(monkeypatch):
    import praxic.uncertainty as module

    calls = []
    consumed = []

    def counted(source, doc):
        calls.append(1)
        return review_protocol(source, doc)

    def rows():
        for row in ROWS:
            consumed.append(row)
            yield row

    monkeypatch.setattr(module, "review_protocol", counted)
    assert module.paired_uncertainty(rows(), PROTOCOL, replicate="seed")["status"] == "complete"
    assert len(calls) == 1 and len(consumed) == len(ROWS)


def test_deterministic_and_independent_of_case_order_and_other_groups():
    noisy = [{**r, "calls": r["calls"] + (r["seed"] ** 2 % 7 if r["method"] == "b" else 0)} for r in ROWS]
    first = run(noisy, seed=3)
    assert run(noisy, seed=3) == first
    assert run(list(reversed(noisy)), protocol(cases=list(reversed(PROTOCOL["cases"]))), seed=3)["groups"][::-1] \
        != first["groups"]  # pairs keep the declared order ...
    flipped = run(list(reversed(noisy)), protocol(cases=list(reversed(PROTOCOL["cases"]))), seed=3)
    by_case = {g["match"]["case"]: g["summary"] for g in flipped["groups"]}
    assert by_case == {g["match"]["case"]: g["summary"] for g in first["groups"]}  # ... statistics do not.
    alone = run([r for r in noisy if r["case"] == "q"], protocol(cases=cases("q", (1, 2, 3, 4, 5))), seed=3)
    assert alone["groups"][0]["summary"] == first["groups"][1]["summary"]


def test_bootstrap_matches_an_independent_reference():
    deltas = [2.5, -1.0, 0.25, 4.0, 3.0, -0.5, 1.5, 2.0, 0.0, 6.0, 1.25, -2.0]
    seeds = range(len(deltas))
    rows = []
    for s, d in zip(seeds, deltas):
        rows += [obs("p", s, "a", 1, 0.0, 100), obs("p", s, "b", 1, 0.0, 100 + d)]
    result = run(rows, protocol(cases=cases("p", seeds)), resamples=4000, confidence=0.9)
    summary = result["groups"][0]["summary"]
    assert summary["mean"] == pytest.approx(statistics.mean(deltas))
    assert summary["std"] == pytest.approx(statistics.stdev(deltas))
    # A nearest-rank interval from a different generator agrees to within resampling noise.
    rng = random.Random(1)
    means = sorted(statistics.mean(rng.choices(deltas, k=len(deltas))) for _ in range(20000))
    assert summary["interval"]["lower"] == pytest.approx(means[1000], abs=0.25)
    assert summary["interval"]["upper"] == pytest.approx(means[18999], abs=0.25)
    assert result["groups"][0]["cautions"] == []
    other = run(rows, protocol(cases=cases("p", seeds)), resamples=4000, confidence=0.9, seed=1)
    assert other["groups"][0]["summary"]["mean"] == summary["mean"]
    assert other["groups"][0]["summary"]["interval"] != summary["interval"]


def test_missing_cases_and_failed_checks_are_incomplete():
    rows = [r for r in ROWS if not (r["case"] == "q" and r["seed"] == 3)]
    result = run(rows)
    assert result["status"] == "incomplete" and result["groups"] == []
    assert result["issues"] == ["missing case {'case': 'q', 'seed': 3}: no observations of both methods"]
    assert result["review"]["status"] == "incomplete"
    # An undeclared extra replicate is also incomplete rather than silently dropped.
    result = run([*ROWS, obs("p", 6, "a", 1, 0.05, 1), obs("p", 6, "b", 1, 0.05, 1)])
    assert result["status"] == "incomplete" and "undeclared case" in result["issues"][0]
    # An invalidating constraint stops the summary as well.
    doc = protocol(constraints=[{"name": "few_calls", "column": "calls", "op": "<", "value": 16}])
    result = run(ROWS, doc)
    assert result["status"] == "incomplete" and result["groups"] == []
    assert result["issues"] == ["row 29 fails constraint 'few_calls'"]


def test_missed_bound_is_unmet_not_zero():
    rows = [r if not (r["case"] == "q" and r["seed"] == 2 and r["method"] == "b") else {**r, "error": 0.2}
            for r in ROWS]
    result = run(rows)
    assert result["status"] == "unmet"
    assert result["issues"] == ["no admissible observation of 'b' meets the requested bound for "
                                "{'case': 'q', 'seed': 2}"]
    p, q = result["groups"]
    assert p["status"] == "complete" and p["summary"]["mean"] == -4.0
    assert q["status"] == "unmet" and q["summary"] is None
    assert q["unmet"] == [{"replicate": 2, "missed": ["candidate"]}]
    assert q["pairs"][1]["delta"] is None and q["pairs"][1]["candidate"] is None
    assert "unknown, not zero" in q["cautions"][0]


def test_typed_replicate_and_group_identity():
    # 1, 1.0, True and "1" are distinct groups, and an artifact keeps its content ID.
    labels = [1, 1.0, True, "1", {"$artifact": {"path": "x.bin", "content_id": REF}}]
    declared = [1, 1.0, True, "1", {"content_id": REF}]
    rows = [obs(c, s, m, 1, 0.0, 5 + (m == "b") * (i + 1)) for i, c in enumerate(labels)
            for s in ("r1", "r2") for m in ("a", "b")]
    result = run(rows, protocol(cases=cases(declared, ("r1", "r2"))))
    assert result["status"] == "complete"
    assert [g["match"]["case"] for g in result["groups"]] == declared
    assert [type(g["match"]["case"]) for g in result["groups"]] == [int, float, bool, str, dict]
    assert [g["summary"]["mean"] for g in result["groups"]] == [1.0, 2.0, 3.0, 4.0, 5.0]
    # Replicate values keep their declared type too.
    rows = [obs("p", s, m, 1, 0.0, 5 + (m == "b") * k) for k, s in enumerate((0, 0.0, False, "0"), 1)
            for m in ("a", "b")]
    group = run(rows, protocol(cases=cases("p", (0, 0.0, False, "0"))))["groups"][0]
    assert group["replicates"] == [0, 0.0, False, "0"]
    assert [type(v) for v in group["replicates"]] == [int, float, bool, str]
    assert group["summary"]["n"] == 4


def test_replicate_only_match_forms_one_group_and_budget_mode():
    rows = [{k: v for k, v in r.items() if k != "case"} for r in ROWS if r["case"] == "q"]
    review = {**{k: v for k, v in PROTOCOL["review"].items() if k != "target"}, "match": ["seed"], "budget": 10}
    doc = protocol(review=review, cases=[{"match": {"seed": s}} for s in (1, 2, 3, 4, 5)])
    result = run(rows, doc)
    assert result["group_by"] == [] and result["metric"] == "error" and result["better"] == "lower"
    (group,) = result["groups"]
    assert group["match"] == {}
    # Within 10 calls the baseline only reaches step 1 (error 0.5). The candidate needs
    # 6 + 2 * seed calls, so seeds 3 to 5 miss the budget and have no delta.
    assert [p["delta"] for p in group["pairs"]] == [pytest.approx(-0.42)] * 2 + [None] * 3
    assert result["status"] == "unmet" and group["summary"] is None
    assert group["unmet"] == [{"replicate": s, "missed": ["candidate"]} for s in (3, 4, 5)]


def test_csv_source(tmp_path):
    path = tmp_path / "rows.csv"
    columns = ["case", "seed", "method", "step", "error", "calls"]
    path.write_text(",".join(columns) + "\n" + "".join(",".join(str(r[c]) for c in columns) + "\n" for r in ROWS))
    doc = protocol(cases=cases("pq", ("1", "2", "3", "4", "5")))
    result = run(path, doc)
    assert result["status"] == "complete" and result["review"]["source"] == "csv"
    assert result["review"]["source_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert result["groups"][0]["replicates"] == ["1", "2", "3", "4", "5"]
    assert [g["summary"] for g in result["groups"]] == [g["summary"] for g in run(ROWS)["groups"]]
    # CSV fields stay strings, so integer replicate declarations do not match.
    assert run(path)["status"] == "incomplete"


EXPERIMENT = '''
import random
from praxic import compare, experiment_main, load_value, python_stage


@python_stage
def solve(inputs, *, case, seed, method):
    rng = random.Random(f"{case}:{seed}")
    work = rng.randint(20, 40) * (2 if case == "hard" else 1)
    calls = work if method == "old" else work - rng.randint(0, 6)
    return {"case": case, "seed": seed, "method": method, "step": 1, "error": 0.0, "calls": calls}


def experiment(run):
    result = solve(run, case=compare("case", ["easy", "hard"]), seed=compare("seed", [1, 2, 3, 4]),
                   method=compare("method", ["old", "new"]))
    if not run.dry_run:
        return load_value(result)


if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
'''


def test_real_saved_run(tmp_path):
    script = tmp_path / "experiment.py"
    script.write_text(EXPERIMENT)
    out = tmp_path / "run"
    env = {**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache"),
           "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    subprocess.run([sys.executable, script, "--out", out], check=True, env=env, capture_output=True)
    doc = protocol(review={**PROTOCOL["review"], "baseline": "old", "candidate": "new", "target": 0.0},
                   cases=cases(("easy", "hard"), (1, 2, 3, 4)))
    path = tmp_path / "protocol.json"
    path.write_text(json.dumps(doc))
    result = run(out, path)
    assert result["status"] == "complete"
    assert result["review"]["source"] == "report"
    assert result["review"]["source_sha256"] == sha256((out / "report.json").read_bytes()).hexdigest()
    assert result["review"]["protocol"]["sha256"] == sha256(path.read_bytes()).hexdigest()
    report = json.loads((out / "report.json").read_text())
    outputs = {b["index"]: b["outputs"] for b in report["branches"]}
    for group in result["groups"]:
        assert group["replicates"] == [1, 2, 3, 4]
        for pair in group["pairs"]:
            before, after = outputs[pair["baseline"]["index"]], outputs[pair["candidate"]["index"]]
            assert (before["method"], after["method"]) == ("old", "new")
            assert before["case"] == after["case"] == group["match"]["case"]
            assert before["seed"] == after["seed"] == pair["replicate"]
            assert pair["delta"] == after["calls"] - before["calls"] <= 0
        assert group["summary"]["mean"] == pytest.approx(statistics.mean(p["delta"] for p in group["pairs"]))
    assert run(out, path) == result


def test_quadrature_protocol_has_no_replicate_column():
    with pytest.raises(ValueError, match="not a declared match column"):
        paired_uncertainty([], ROOT / "examples" / "quadrature-review.json", replicate="seed")


def test_numeric_edge_cases():
    huge = 1e308
    rows = []
    for s, d in enumerate([huge, -huge, huge, huge]):
        rows += [obs("p", s, "a", 1, 0.0, 1), obs("p", s, "b", 1, d, 1)]
    # Budget mode compares quality, which may be negative.
    review = {**{k: v for k, v in PROTOCOL["review"].items() if k != "target"}, "budget": 1, "better": "higher"}
    doc = protocol(cases=cases("p", range(4)), review=review)
    result = run(rows, doc)
    summary = result["groups"][0]["summary"]
    assert summary["mean"] == pytest.approx(0.5e308)
    assert summary["std"] == pytest.approx(1e308)
    assert summary["interval"]["lower"] >= -huge and summary["interval"]["upper"] <= huge
    # Tiny and integer deltas are summarized without losing them to rounding.
    tiny = [5e-324, 1e-323, 1.5e-323]
    rows = [obs("p", s, m, 1, 0.0, d if m == "b" else 0.0) for s, d in enumerate(tiny) for m in ("a", "b")]
    summary = run(rows, protocol(cases=cases("p", range(3))))["groups"][0]["summary"]
    assert summary["mean"] == 1e-323 and summary["std"] > 0
    rows = [obs("p", s, m, 1, 0.0, (2**60 + s) if m == "b" else 0) for s in range(3) for m in ("a", "b")]
    summary = run(rows, protocol(cases=cases("p", range(3))))["groups"][0]["summary"]
    assert summary["mean"] == float(2**60 + 1) and summary["std"] == 1.0  # 2**60 + s is not exact as a float


def test_integer_delta_beyond_float_range_is_incomplete():
    rows = [obs("p", s, m, 1, 0.0, 10**400 if m == "b" else 0) for s in range(2) for m in ("a", "b")]
    result = run(rows, protocol(cases=cases("p", range(2))))
    assert result["status"] == "incomplete" and result["groups"] == []
    assert "too large to summarize" in result["issues"][0]


@pytest.mark.parametrize("options, message", [
    ({"replicate": ""}, "replicate must name"),
    ({"replicate": 1}, "replicate must name"),
    ({"replicate": "method"}, "not a declared match column"),
    ({"replicate": "calls"}, "not a declared match column"),
    ({"confidence": 1}, "strictly between"),
    ({"confidence": 0.0}, "strictly between"),
    ({"confidence": float("nan")}, "strictly between"),
    ({"confidence": True}, "strictly between"),
    ({"confidence": "0.9"}, "strictly between"),
    ({"resamples": 999}, "resamples must be"),
    ({"resamples": 1_000_001}, "resamples must be"),
    ({"resamples": 2000.0}, "resamples must be"),
    ({"resamples": True}, "resamples must be"),
    ({"resamples": 1000, "confidence": 0.99}, "each tail"),
    ({"seed": 1.5}, "seed must be"),
    ({"seed": False}, "seed must be"),
])
def test_invalid_options(options, message):
    with pytest.raises(ValueError, match=message):
        run(ROWS, **options)


def test_invalid_protocol_raises():
    with pytest.raises(ValueError, match="protocol: unsupported version"):
        run(ROWS, protocol(version=2))
    with pytest.raises(ValueError, match="path or a mapping"):
        run(ROWS, [PROTOCOL])


def test_cost_guard():
    seeds = range(41)
    rows = [obs("p", s, m, 1, 0.0, s if m == "b" else 0) for s in seeds for m in ("a", "b")]
    doc = protocol(cases=cases("p", seeds))
    assert 41 * 1_000_000 > MAX_TOTAL_DRAWS
    with pytest.raises(ValueError, match="bootstrap draws exceed"):
        run(rows, doc, resamples=1_000_000)
    assert run(rows, doc, resamples=2000)["status"] == "complete"
