from hashlib import sha256
import json
import math
from pathlib import Path

import pytest

from praxic import Artifact, BranchResult, Cache, ExperimentReport, UnresolvedRecord, compare, run_experiment
from praxic.reproduction import compare_reproduction


def save(directory, *rows):
    branches = [BranchResult(i, {}, labels, [], result=outputs) for i, (labels, outputs) in enumerate(rows)]
    ExperimentReport(branches, 0.0).save(directory, bundle="none")
    return directory / "report.json"


def check(a, b, status, **kwargs):
    result = compare_reproduction(a, b, **kwargs)
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["status"] == status, result
    assert bool(result["issues"]) == (status == "incomplete")
    assert bool(result["changes"]) == (status == "different")
    return result


def test_adaptive_reordered_runs(tmp_path):
    def run(name, options):
        def pipeline(ctx):
            method = compare("method", options)
            return {"score": compare("depth", [2, 3]) if method == "tree" else 0}

        report = run_experiment(pipeline, cache=Cache(tmp_path / f"cache-{name}"))
        report.save(tmp_path / name)
        return tmp_path / name / "report.json"

    a = run("a", ["tree", "line"])
    b = run("b", ["line", "tree"])
    doc = json.loads(b.read_bytes())
    doc["branches"].reverse()
    doc["branches"][0]["choice_values"] = {}
    b.write_text(json.dumps(doc, sort_keys=True))
    result = check(str(a.parent), b, "match")
    assert result["baseline_branches"] == result["reproduced_branches"] == 3
    assert result["baseline_sha256"] == sha256(a.read_bytes()).hexdigest()
    assert result["reproduced_sha256"] == sha256(b.read_bytes()).hexdigest()
    assert str(tmp_path) not in json.dumps(result)


def test_branch_changes(tmp_path):
    a = save(tmp_path / "a", ({"a": "x"}, 1), ({"a": "y"}, 2))
    b = save(tmp_path / "b", ({"a": "X"}, 1))
    assert check(a, b, "different")["changes"] == [
        {"choices": {"a": "X"}, "kind": "extra_branch", "path": []},
        {"choices": {"a": "x"}, "kind": "missing_branch", "path": []},
        {"choices": {"a": "y"}, "kind": "missing_branch", "path": []},
    ]


def test_nested_changes(tmp_path):
    def run(name, data):
        return save(tmp_path / name, ({"case": "one"}, {"$map": [UnresolvedRecord("point", data)]}))

    a = run("a", {"$artifact": (True, 1, None), "key.x": "1", "removed": None})
    b = run("b", {"$artifact": (1, 2), "key.x": 1, "new": None})
    assert check(a, b, "different")["changes"] == [
        {"choices": {"case": "one"}, "kind": kind, "path": ["$map", 0, *path]}
        for kind, path in [
            ("type", ["$artifact", 0]), ("value", ["$artifact", 1]), ("missing", ["$artifact", 2]),
            ("type", ["key.x"]), ("extra", ["new"]), ("missing", ["removed"]),
        ]
    ]


@pytest.mark.parametrize("a,b", [
    (True, 1), (False, 0.0), ("1", 1), (None, False), ([], ()), ("a", "A"),
    (Path("a"), "a"), (Path("/private/a"), Path("/private/b")),
    (UnresolvedRecord("A", {}), UnresolvedRecord("B", {})),
])
def test_strict_types(tmp_path, a, b):
    left = save(tmp_path / "a", ({}, {"x": a}))
    right = save(tmp_path / "b", ({}, {"x": b}))
    result = check(left, right, "different", atol=100)
    assert "/private" not in json.dumps(result)


def test_numeric_extremes(tmp_path):
    def pair(a, b):
        return save(tmp_path / "a", ({}, a)), save(tmp_path / "b", ({}, b))

    a, b = pair([0, 100, 1, 2**60, 10**400, -1e308], [0.125, 101, 1.0, 2**60 + 1, 0, 1e308])
    assert [c["path"][-1] for c in check(a, b, "different")["changes"]] == [0, 1, 3, 4, 5]
    result = check(a, b, "different", atol=0.125, rtol=0.01)
    assert [c["path"][-1] for c in result["changes"]] == [4, 5]
    assert result["atol"] == 0.125 and result["rtol"] == 0.01
    check(a, b, "match", rtol=2)


@pytest.mark.parametrize("name", ["atol", "rtol"])
@pytest.mark.parametrize("value", [-1, True, None, "1", math.nan, math.inf, -math.inf])
def test_bad_tolerances(name, value):
    with pytest.raises(ValueError, match=name):
        compare_reproduction("a", "b", **{name: value})


def test_artifacts(tmp_path):
    def run(name, cid="a", size=5):
        return save(tmp_path / name, ({}, Artifact(tmp_path / name / "absent", cid * 64, size_bytes=size)))

    a = run("a")
    check(a, run("b"), "match")
    for other in (run("c", "b"), run("d", size=6)):
        result = check(a, other, "different", atol=1000)
        assert result["changes"] == [{"choices": {}, "kind": "value", "path": ["result"]}]
        assert str(tmp_path) not in json.dumps(result)


@pytest.mark.parametrize("patch", [
    {"dry_run": True}, {"saved_run": 1}, {"format_version": 1}, {"format_version": 2.0},
    {"branch_count": True}, {"branch_count": 2}, {"selection": {}}, {"branch_limit": 1},
    {"max_branches": 5}, {"branches": [], "branch_count": 0}, {"branches": [None]},
])
def test_invalid_report(tmp_path, patch):
    a = save(tmp_path / "a", ({}, 1))
    b = tmp_path / "b"
    b.write_text(json.dumps({**json.loads(a.read_bytes()), **patch}))
    check(a, b, "incomplete")


@pytest.mark.parametrize("patch", [
    {"index": 0}, {"index": True}, {"index": 2}, {"error": ""}, {"dry_run_stopped": "stage"},
    {"choices": {"x": "a"}}, {"choices": {"x": 1}}, {"choices": {"x": "/private/file"}},
    {"stages": [{"dry_run": True, "status": "HIT"}]}, {"stages": [{"dry_run": False, "status": "FAILED"}]},
    {"outputs": {}}, {"outputs": []}, {"outputs": {"$unknown": 1}},
])
def test_invalid_branch_suppresses_changes(tmp_path, patch):
    a = save(tmp_path / "a", ({"x": "a"}, 1), ({"x": "b"}, 2))
    doc = json.loads(a.read_bytes())
    doc["branches"][0]["outputs"] = {"x": 99}
    doc["branches"][1].update(patch)
    b = tmp_path / "b"
    b.write_text(json.dumps(doc))
    result = check(b, a, "incomplete")
    assert result["issues"][0].startswith("baseline:")
    assert "/private" not in json.dumps(result)


@pytest.mark.parametrize("bad", [
    '1e999', 'NaN', 'Infinity', '{"x":1,"x":2}', '{"$float":"nan"}', '{"$unserializable":"X"}',
    '{"$path":1}', '{"$tuple":{}}', '{"$map":{"x":1}}', '{"$record":"T","data":[]}',
    '{"$tuple":[],"other":0}', '{"$artifact":{}}', '{"$artifact":{"path":"x","content_id":"bad","size_bytes":2}}',
    '{"$artifact":{"path":"x","content_id":"' + "a" * 64 + '","size_bytes":true}}',
])
def test_invalid_nested_value_even_in_unmatched_branch(tmp_path, bad):
    a = save(tmp_path / "a", ({}, 1))
    b = save(tmp_path / "b", ({"x": "a"}, ["BAD"]))
    b.write_text(b.read_text().replace('"BAD"', bad))
    result = check(a, b, "incomplete")
    assert result["reproduced_sha256"] == sha256(b.read_bytes()).hexdigest()


def test_unreadable_and_invalid(tmp_path):
    bad = tmp_path / "bad"
    bad.write_bytes(b"{")
    result = check(tmp_path / "missing", bad, "incomplete")
    assert len(result["issues"]) == 2
    assert result["baseline_sha256"] is None
    assert str(tmp_path) not in json.dumps(result)


def test_execution_metadata_and_artifact_location_are_ignored(tmp_path):
    a = save(tmp_path / "a", ({}, Artifact(tmp_path / "absent", "a" * 64, size_bytes=2)))
    doc = json.loads(a.read_bytes())
    doc.update(total_wall_time_s=999, cache_root="/private/cache", hostname="private-host")
    branch = doc["branches"][0]
    branch["stages"] = [{"dry_run": False, "status": "HIT", "time_s": 12}]
    branch["outputs"]["result"]["$artifact"].update(path="/private/other", cached=True)
    b = tmp_path / "b"
    b.write_text(json.dumps(doc))
    result = check(a, b, "match")
    assert "private" not in json.dumps(result)


def test_nonempty_mapping_can_hold_null(tmp_path):
    a = save(tmp_path / "a", ({}, {"x": None}))
    check(a, a, "match")
    check(a, save(tmp_path / "b", ({}, None)), "incomplete")


def test_selected_values_behind_identical_labels(tmp_path):
    def save_choice(name, value):
        def pipeline(ctx):
            compare("density", {"fixed": value})
            return {"constant": 1}

        return run_experiment(pipeline, cache=Cache(tmp_path / "cache")).save(tmp_path / name)

    first = save_choice("first", 1)
    other = save_choice("other", 1.0)
    changed = check(first, other, "different", atol=100)
    assert changed["decisions"] == {"checked": 1, "unchecked": 0, "lost": 0}
    assert changed["changes"] == [
        {"choices": {"density": "fixed"}, "kind": "decision_value", "path": ["density"]},
    ]
    doc = json.loads((other / "report.json").read_bytes())
    doc["branches"][0]["decisions"][0]["label"] = "different"
    (other / "report.json").write_text(json.dumps(doc))
    assert "malformed decisions" in check(first, other, "incomplete")["issues"][0]
    del doc["branches"][0]["decisions"]
    (other / "report.json").write_text(json.dumps(doc))
    assert check(first, other, "match")["decisions"] == {"checked": 0, "unchecked": 1, "lost": 1}
    assert check(other, first, "match")["decisions"] == {"checked": 0, "unchecked": 1, "lost": 0}
