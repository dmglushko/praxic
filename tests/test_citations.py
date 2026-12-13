"""One saved observation, with no access to the underlying artifact."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from praxic import citation_cli
from praxic.citations import check_citation, cite_result
from praxic.study import add_study_entry, create_study

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def report():
    return {"saved_run": True, "format_version": 2, "dry_run": False, "branch_count": 2,
            "cache_root": "/private/cache", "branches": [
                {"index": 1, "choices": {"method": "test"}, "error": None,
                 "stages": [{"status": "MISS", "dry_run": False, "command": "private"}],
                 "outputs": {"$map": {"$x": {"$tuple": [[{"0": -0.0}]]}, "a.b": 1,
                                      "record": {"$record": "sample", "data": {"score": 1.25}},
                                      "mesh": {"$artifact": {"content_id": "a" * 64, "size_bytes": 17,
                                                             "path": "/private/missing", "info": "private"}}}}},
                {"index": 0, "choices": {"method": "private"}, "outputs": {"x": 4}, "stages": [], "error": None}
            ]}


def save(tmp_path, report):
    path = tmp_path / "report.json"
    path.write_bytes(json.dumps(report).encode() + b"\r\n")
    return path


def test_typed_path_and_exact_bytes(tmp_path, report, monkeypatch):
    path = save(tmp_path, report)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    reads = []
    read = Path.read_bytes

    def track(file):
        reads.append(file)
        return read(file)

    monkeypatch.setattr(Path, "read_bytes", track)
    item = cite_result(tmp_path, branch=1, output=["$x", "0", 0, "0"])
    assert item == {"praxic_citation": 1, "report_sha256": digest, "branch": 1, "choices": {"method": "test"},
                    "coverage": "full", "output": ["$x", 0, 0, "0"],
                    "result": {"kind": "scalar", "type": "float", "value": -0.0}}
    assert check_citation(path, item)["status"] == "verified"
    mesh = cite_result(path, branch=1, output="mesh")
    assert mesh["result"] == {"kind": "artifact", "content_id": "a" * 64, "size_bytes": 17}
    assert "private" not in json.dumps(mesh)
    assert check_citation(path, mesh)["status"] == "verified"
    assert reads == [path] * 4
    assert cite_result(path, branch=1, output=("record", "score"))["result"]["value"] == 1.25
    for value in (0.0, 0, False):
        item["result"]["value"] = value
        assert check_citation(path, item)["status"] == "mismatch"
    mesh["result"]["size_bytes"] += 1
    assert check_citation(path, mesh)["status"] == "mismatch"


def test_binding(tmp_path, report):
    path = save(tmp_path, report)
    citation = cite_result(path, branch=1, output="a.b")
    for patch in ({"choices": {}}, {"coverage": "limited"}, {"report_sha256": "0" * 64},
                  {"extra": True}, {"result": {"kind": "scalar", "type": "int", "value": True}}):
        assert check_citation(path, {**citation, **patch})["status"] == "mismatch"
    for patch in ({"praxic_citation": True}, {"praxic_citation": 2}, {"branch": False}, {"output": []}):
        assert check_citation(path, {**citation, **patch})["status"] == "incomplete"
    path.write_bytes(path.read_bytes().strip())
    assert check_citation(path, citation)["status"] == "mismatch"
    path.unlink()
    assert check_citation(path, citation)["status"] == "incomplete"


@pytest.mark.parametrize("patch,coverage", [
    ({"selection": {"method": ["test"]}}, "selected"),
    ({"branch_limit": 1}, "limited"), ({"max_branches": 4}, "limited"),
    ({"selection": {"method": ["test"]}, "branch_limit": 1}, "selected_limited"),
])
def test_partial(tmp_path, report, patch, coverage):
    index = 7 if "selection" in patch else 0
    report["branches"][0]["index"] = index
    report.update(patch, branches=report["branches"][:1], branch_count=1)
    path = save(tmp_path, report)
    item = cite_result(path, branch=index, output="a.b")
    assert item["branch"] == index and item["coverage"] == coverage
    assert check_citation(path, item) == {"status": "verified", "coverage": coverage, "issues": []}
    assert check_citation(path, dict(item, coverage="full"))["status"] == "mismatch"


@pytest.mark.parametrize("change", [
    lambda r: r.update(saved_run=1), lambda r: r.update(format_version=2.0),
    lambda r: r.update(dry_run=True), lambda r: r.pop("dry_run"),
    lambda r: r.update(branch_count=1), lambda r: r.update(selection={}),
    lambda r: r.update(selection={"method": ["test"]}), lambda r: r.update(branch_limit=True),
    lambda r: r.update(branch_limit=1), lambda r: r.update(workflow_evidence={"status": "changed"}),
    lambda r: r["branches"][1].update(index=1), lambda r: r["branches"][1].update(index=2),
    lambda r: r["branches"][1].pop("error"), lambda r: r["branches"][1].update(error="private"),
    lambda r: r["branches"][1].update(dry_run_stopped="stage"),
    lambda r: r["branches"][0]["stages"][0].update(status="WOULD_RUN"),
    lambda r: r["branches"][0]["stages"][0].pop("dry_run"),
    lambda r: r["branches"][0].update(decisions=[]),
    lambda r: r["branches"][0].update(choices={"case": "C:\\private"}),
    lambda r: r["branches"][0].update(choices={"case": "run --private"}),
])
def test_invalid_report(tmp_path, report, change):
    path = save(tmp_path, report)
    item = cite_result(path, branch=1, output="a.b")
    change(report)
    save(tmp_path, report)
    with pytest.raises(ValueError):
        cite_result(path, branch=1, output="a.b")
    assert check_citation(path, item)["status"] == "incomplete"


@pytest.mark.parametrize("bad", [None, [], {}, {"$float": "nan"}, {"$path": "/private"},
                                 {"$artifact": {"content_id": "a" * 64, "size_bytes": True, "path": "x"}},
                                 {"$artifact": {"content_id": "bad", "size_bytes": 1, "path": "x"}},
                                 "/private", "python script.py", {"$artifact": {}, "other": 1}])
def test_invalid_result(tmp_path, report, bad):
    report["branches"][0]["outputs"]["$map"]["a.b"] = bad
    path = save(tmp_path, report)
    with pytest.raises(ValueError):
        cite_result(path, branch=1, output="a.b")


@pytest.mark.parametrize("raw", [b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e999}', b'\xff'])
def test_strict_json(tmp_path, report, raw):
    path = save(tmp_path, report)
    item = cite_result(path, branch=1, output="mesh")
    file = tmp_path / "citation.json"
    file.write_bytes(raw)
    assert check_citation(path, file)["status"] == "incomplete"
    path.write_bytes(raw[:-1] + b"," + path.read_bytes()[1:])
    assert check_citation(path, item)["status"] == "incomplete"


def test_cli_and_study(tmp_path, report, capsys):
    path = save(tmp_path, report)
    dest = tmp_path / "citation.json"
    parser = argparse.ArgumentParser()
    citation_cli.register(parser.add_subparsers(dest="command"))

    def invoke(*args):
        return citation_cli.dispatch(parser.parse_args(["cite", *map(str, args)]))

    create = ["create", tmp_path, "--branch", 1, "--output", "record", "--output", "score", "--out", dest, "--json"]
    assert invoke(*create) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(dest.read_bytes())
    with pytest.raises(ValueError):
        invoke(*create)
    assert invoke("check", path, dest, "--json") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"
    notebook = tmp_path / "study.json"
    create_study(notebook, "Scores")
    entry = add_study_entry(notebook, "score", "observation", "One score", files=[("other", dest.name)])
    assert entry["files"][0]["sha256"] == hashlib.sha256(dest.read_bytes()).hexdigest()
    path.write_bytes(path.read_bytes() + b" ")
    assert invoke("check", path, dest) == 1
    assert invoke("check", path, tmp_path / "missing") == 3


@pytest.mark.skipif(sys.platform == "win32", reason="Execution engine requires POSIX")
def test_workflow_and_adaptive_example(tmp_path):
    from praxic import Cache
    from praxic.workflow import run_workflow

    workflow = tmp_path / "workflow"
    run_workflow(ROOT / "examples/modules", cache=Cache(tmp_path / "cache"), out=workflow)
    adaptive = tmp_path / "adaptive"
    subprocess.run([sys.executable, ROOT / "examples/optimize.py", "--out", adaptive], cwd=tmp_path,
                   check=True, env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, capture_output=True)
    for run, metric, artifact in [(workflow, "rmse", "errors"), (adaptive, "travel_time", "matrix")]:
        for output, kind in [(metric, "scalar"), (artifact, "artifact")]:
            item = cite_result(run, branch=1, output=output)
            assert item["result"]["kind"] == kind
            assert check_citation(run, item)["status"] == "verified"


@pytest.mark.parametrize("output", [
    [], ["missing"], ["a", "b"], ["$x", True], ["$x", -1], ["$x", "00"],
    ["$x", 0, 0, 0], ["mesh", "$artifact", "size_bytes"], ["record", "data", "score"],
])
def test_invalid_route(tmp_path, report, output):
    path = save(tmp_path, report)
    with pytest.raises(ValueError):
        cite_result(path, branch=1, output=output)


def test_missing_fields(tmp_path, report):
    path = save(tmp_path, report)
    item = cite_result(path, branch=1, output="a.b")
    for field in item:
        partial = item.copy()
        del partial[field]
        assert check_citation(path, partial)["status"] == "incomplete"


@pytest.mark.skipif(sys.platform == "win32", reason="Execution engine requires POSIX")
def test_saved_selection_preserves_index(tmp_path):
    from praxic import Cache, compare, run_experiment

    def experiment(run):
        return {"score": compare("case", {"first": 1, "second": 2})}

    report = run_experiment(experiment, cache=Cache(tmp_path / "cache"), select={"case": "second"})
    run = report.save(tmp_path / "selected", allow_partial=True)
    item = cite_result(run, branch=1, output="score")
    assert item["choices"] == {"case": "second"}
    assert item["coverage"] == "selected"
    assert item["result"]["value"] == 2
    with pytest.raises(ValueError):
        cite_result(run, branch=0, output="score")
