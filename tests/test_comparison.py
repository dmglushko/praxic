from hashlib import sha256
import json
import math

import pytest

from praxic import Artifact, BranchResult, ExperimentReport, StageTrace
from praxic.comparison import compare_runs


def save(directory, *rows):
    branches = [
        BranchResult(i, {}, {"case": "same"}, [], result={"seed": seed, "score": score})
        for i, (seed, score) in enumerate(rows)
    ]
    ExperimentReport(branches, 0.0).save(directory, bundle="none")
    return directory / "report.json"


def compare(left, right, better="lower"):
    result = compare_runs(left, right, metric="score", match=["seed"], better=better)
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def incomplete(result):
    assert result["status"] == "incomplete"
    assert result["issues"]
    assert result["pairs"] == []


def test_reordered_pairs_and_digests(tmp_path):
    a = save(tmp_path / "a", (True, 4), (1, 3.5), (1.0, 7))
    b = save(tmp_path / "b", (1.0, 7), (True, 2), (1, 5))
    result = compare(str(a.parent), b)
    assert result["status"] == "comparable"
    assert result["issues"] == []
    assert result["baseline_sha256"] == sha256(a.read_bytes()).hexdigest()
    assert result["candidate_sha256"] == sha256(b.read_bytes()).hexdigest()
    pairs = result["pairs"]
    assert pairs[0] == {
        "baseline_index": 0, "candidate_index": 1, "match": {"seed": True},
        "baseline": 4, "candidate": 2, "delta": -2, "direction": "improved",
    }
    assert [p["delta"] for p in pairs] == [-2, 1.5, 0]
    assert [p["direction"] for p in pairs] == ["improved", "regressed", "unchanged"]
    assert [p["direction"] for p in compare(a, b, "higher")["pairs"]] == [
        "regressed", "improved", "unchanged",
    ]


def test_cached_stage_does_not_exclude_numeric_outputs(tmp_path):
    stage = StageTrace("sample", True, None, {}, {}, 0.1, None, {})
    branch = BranchResult(0, {}, {}, [stage], result={"seed": 1, "score": 2})
    ExperimentReport([branch], 0.1).save(tmp_path)
    assert compare(tmp_path, tmp_path)["status"] == "comparable"


def test_artifact_and_escaped_output_names(tmp_path):
    def run(name, cid, seed=3):
        data = Artifact(tmp_path / name / "input", cid)
        outputs = {"$dataset": data, "seed": seed, "score": 5}
        branch = BranchResult(0, {}, {"case": name}, [], result=outputs)
        ExperimentReport([branch], 0.0).save(tmp_path / name, bundle="none")
        return tmp_path / name

    a = run("a", "a" * 64)

    def check(other):
        return compare_runs(a, other, metric="score", match=["$dataset", "seed"], better="lower")

    pair, = check(run("b", "a" * 64))["pairs"]
    assert pair["match"] == {"$dataset": {"content_id": "a" * 64}, "seed": 3}
    incomplete(check(run("c", "b" * 64)))
    incomplete(check(run("d", "a" * 64, 4)))
    incomplete(compare(save(tmp_path / "e", ("a" * 64, 2)),
                       save(tmp_path / "f", (Artifact(tmp_path / "x", "a" * 64), 1))))


@pytest.mark.parametrize("rows", [
    [], [(1, 1)], [(1, 1), (1, 2)], [(1, 1), (2, 2), (3, 3)],
    [(1, 1), (True, 2)], [(1, 1), (2.0, 2)], [(1, 1), ("2", 2)],
])
def test_no_partial_results(tmp_path, rows):
    a = save(tmp_path / "a", (1, 4), (2, 5))
    b = save(tmp_path / "b", *rows)
    incomplete(compare(a, b))
    incomplete(compare(b, a))


@pytest.mark.parametrize("bad", [True, None, "1", [1], {}, math.nan, math.inf, -math.inf])
def test_invalid_metric(tmp_path, bad):
    a = save(tmp_path / "a", (0, bad))
    incomplete(compare(a, a))


@pytest.mark.parametrize("bad", [None, [], {}, math.nan, math.inf])
def test_invalid_match(tmp_path, bad):
    a = save(tmp_path / "a", (bad, 2))
    incomplete(compare(a, a))


@pytest.mark.parametrize("damage", [
    lambda r: r.update(saved_run=False),
    lambda r: r.update(format_version=True),
    lambda r: r.update(format_version=999),
    lambda r: r.update(branch_count=1),
    lambda r: r.update(dry_run=True),
    lambda r: r.update(total_wall_time_s=math.nan),
    lambda r: r.pop("dry_run"),
    lambda r: r.update(selection={"case": ["same"]}),
    lambda r: r.update(branch_limit=2),
    lambda r: r.update(max_branches=0),
    lambda r: r["branches"][1].update(index=0),
    lambda r: r["branches"][1].update(error=""),
    lambda r: r["branches"][1].pop("error"),
    lambda r: r["branches"][1].update(dry_run_stopped="stage"),
    lambda r: r["branches"][1].update(stages=[{"dry_run": True, "status": "WOULD_RUN"}]),
    lambda r: r["branches"][1]["outputs"].pop("score"),
    lambda r: r["branches"][1]["outputs"].pop("seed"),
    lambda r: r["branches"][1]["outputs"].update(seed={"$artifact": {"path": "x", "content_id": "bad"}}),
])
def test_invalid_report(tmp_path, damage):
    a = save(tmp_path / "a", (0, 3), (1, 4))
    b = save(tmp_path / "b", (0, 1), (1, 2))
    data = json.loads(b.read_bytes())
    damage(data)
    b.write_text(json.dumps(data))
    incomplete(compare(a, b))


def test_unreadable_or_invalid_json(tmp_path):
    a = save(tmp_path / "a", (1, 2))
    b = tmp_path / "missing"
    assert compare(a, b)["candidate_sha256"] is None
    for raw in [b"{", b"[]", b"\xff", a.read_bytes().replace(b'"score":', b'"score": 1, "score":')]:
        b.write_bytes(raw)
        result = compare(a, b)
        incomplete(result)
        assert result["candidate_sha256"] == sha256(raw).hexdigest()


def test_overflow(tmp_path):
    incomplete(compare(save(tmp_path / "a", (0, -1e308)), save(tmp_path / "b", (0, 1e308))))


@pytest.mark.parametrize("kwargs", [
    {"match": []}, {"match": "seed"}, {"match": ["seed", "seed"]}, {"match": ["score"]},
    {"match": [None]}, {"metric": ""}, {"better": "small"},
])
def test_invalid_declaration(kwargs):
    options = dict(metric="score", match=["seed"], better="lower")
    with pytest.raises(ValueError):
        compare_runs("a", "b", **(options | kwargs))
