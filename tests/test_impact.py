"""Portable workflow evidence and conservative change propagation."""

import argparse
import json
import shutil
from pathlib import Path
from types import MappingProxyType

import pytest

from praxic.impact import _digest, compare_workflow, snapshot_workflow
from praxic.impact_cli import dispatch, register
from praxic.modules import Module

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"


@pytest.fixture
def project(tmp_path):
    return shutil.copytree(EXAMPLE, tmp_path / "example")


def read(path):
    return json.loads(path.read_text())


def write(path, data):
    path.write_text(json.dumps(data, allow_nan=False))


def test_portable_and_passive(project, tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    entry = project / "smooth/smooth.py"
    entry.write_text(f"open({str(marker)!r}, 'w').close()\n")
    (project / "data/signal.csv").write_text("private-input")
    workflow = project / "workflow.json"
    data = read(workflow)
    data["labels"]["series"] = "private-label"
    data["sweeps"]["window"] = [37, 39]
    write(workflow, data)
    monkeypatch.setattr(Module, "stage", lambda *a, **k: pytest.fail("constructed a stage"))
    before = snapshot_workflow(workflow)
    assert before["branches"] == 4
    assert before["edges"][0]["accepts"] == "table/csv/series"
    assert before["nodes"]["smooth"]["axes"]["window"] == "window"
    moved = shutil.copytree(project, tmp_path / "moved")
    (moved / "unrelated").write_text("extra")
    (moved / "pipeline.py").write_text("raise AssertionError")
    report = compare_workflow(moved, MappingProxyType(before))
    assert report["changed"] is False
    assert report["original"] == report["current"] == before
    assert report["unaffected"]["nodes"] == ["score", "smooth"]
    assert report["direct"] == {}
    raw = json.dumps(report, allow_nan=False)
    for value in (str(tmp_path), "private-input", "private-label", "median", "[37, 39]", "smooth.py"):
        assert value not in raw
    assert not marker.exists()


@pytest.mark.parametrize(("file", "cause"), [
    ("smooth/series.py", "code"), ("smooth/smooth.py", "entry"), ("data/signal.csv", "inputs.signal"),
])
def test_upstream(project, file, cause):
    before = snapshot_workflow(project)
    with (project / file).open("a") as stream:
        stream.write("\n# edit\n")
    result = compare_workflow(project, before)
    assert result["direct"] == {"smooth": [cause]}
    assert result["downstream"] == ["score"]
    assert result["affected"] == {"nodes": ["score", "smooth"], "artifacts": ["errors", "smoothed"],
                                  "metrics": ["max_error", "rmse"]}
    assert result["original"]["id"] != result["current"]["id"]


def test_independent_branch_and_external_input(project):
    path = project / "workflow.json"
    data = read(path)
    data["nodes"]["other"] = {"module": "smooth", "inputs": {"signal": "inputs.signal"}}
    data["artifacts"]["extra"] = "other.smoothed"
    write(path, data)
    before = snapshot_workflow(project)
    (project / "data/clean.csv").write_text("changed")
    result = compare_workflow(project, before)
    assert result["direct"] == {"score": ["inputs.clean"]}
    assert result["unaffected"] == {"nodes": ["other", "smooth"], "artifacts": ["extra", "smoothed"],
                                    "metrics": []}
    data["sweeps"]["window"].append(11)
    write(path, data)
    result = compare_workflow(project, before)
    assert result["current"]["branches"] == 8
    assert result["direct"]["smooth"] == ["sweep.window"]
    assert result["unaffected"]["nodes"] == ["other"]


def test_report_only_and_contract(project):
    before = snapshot_workflow(project)
    path = project / "workflow.json"
    data = read(path)
    data["labels"]["series"] = "new"
    data["metrics"]["error"] = data["metrics"].pop("rmse")
    del data["artifacts"]["errors"]
    write(path, data)
    manifest = project / "score/module.json"
    spec = read(manifest)
    spec["metrics"]["rmse"]["label"] = "new"
    write(manifest, spec)
    result = compare_workflow(project, before)
    assert result["changed"] and not result["direct"]
    assert result["changes"]["labels"] == ["series"]
    assert result["changes"]["manifests"] == ["score"]
    assert result["affected"] == {"nodes": [], "artifacts": ["errors"], "metrics": ["error", "rmse"]}
    spec["version"] = "2"
    write(manifest, spec)
    assert compare_workflow(project, before)["direct"] == {"score": ["contract"]}


def test_removed_node_and_rebinding(project):
    path = project / "workflow.json"
    data = read(path)
    data["nodes"]["middle"] = {"module": "smooth", "inputs": {"signal": "smooth.smoothed"}}
    data["nodes"]["score"]["inputs"]["estimate"] = "middle.smoothed"
    write(path, data)
    before = snapshot_workflow(project)
    shutil.copy(EXAMPLE / "workflow.json", path)
    result = compare_workflow(project, before)
    assert result["direct"] == {"middle": ["removed"], "score": ["bindings"]}
    assert result["affected"]["nodes"] == ["middle", "score"]
    assert result["unaffected"]["artifacts"] == ["smoothed"]
    assert compare_workflow(project, result["current"])["changed"] is False


@pytest.mark.parametrize("bad", [
    lambda d: d.update(praxic_impact_snapshot=True),
    lambda d: d.update(praxic_impact_snapshot=2),
    lambda d: d.update(branches=7),
    lambda d: d.update(extra="unexpected"),
    lambda d: d["edges"].clear(),
    lambda d: d["metrics"].update(rmse="score.unknown"),
    lambda d: d["nodes"]["score"].update(code=[123]),
    lambda d: d["nodes"]["smooth"].update(axes={"window": "missing"}),
    lambda d: d["inputs"]["clean"].update(sha256="/absolute/path"),
])
def test_invalid_even_with_matching_digest(project, bad):
    data = snapshot_workflow(project)
    bad(data)
    del data["id"]
    data["id"] = _digest(data)
    with pytest.raises(ValueError, match="snapshot"):
        compare_workflow(project, data)


def test_cli(project, tmp_path, capsys):
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers())
    out = tmp_path / "saved.json"

    def run(*args):
        return dispatch(parser.parse_args(["impact", args[0], str(project), *args[1:]]))

    assert run("snapshot", "--out", str(out), "--json") == 0
    before = read(out)
    assert json.loads(capsys.readouterr().out) == before
    (project / "data/clean.csv").write_text("changed")
    assert run("snapshot", "--out", str(out), "--json") == 2
    assert "already exists" in json.loads(capsys.readouterr().out)["error"]
    assert read(out) == before
    assert run("check", str(out), "--json") == 0
    assert json.loads(capsys.readouterr().out)["direct"] == {"score": ["inputs.clean"]}
    assert run("check", str(out)) == 0
    assert "Potential impact only" in capsys.readouterr().out
    for raw in ('{"id":1,"id":2}', 'NaN', '[]', '{}', '1e999', '{"bad":'):
        out.write_text(raw)
        assert run("check", str(out), "--json") == 2
        assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_invalid_declarations_and_checksum(project, tmp_path):
    before = snapshot_workflow(project)
    before["labels"].clear()
    with pytest.raises(ValueError, match="snapshot"):
        compare_workflow(project, before)
    path = project / "workflow.json"
    data = read(path)
    data["inputs"]["signal"]["path"] = "../outside"
    (tmp_path / "outside").write_text("private")
    write(path, data)
    with pytest.raises(ValueError, match="workflow") as exc:
        snapshot_workflow(project)
    assert str(tmp_path) not in str(exc.value)


def test_free_text_metrics_and_relabelled_sweeps(project):
    path = project / "workflow.json"
    manifest = project / "score/module.json"
    spec = read(manifest)
    spec["metrics"]["/private/name"] = spec["metrics"].pop("rmse")
    spec["metrics"]["errors"] = {}
    write(manifest, spec)
    data = read(path)
    data["metrics"]["rmse"] = "score./private/name"
    write(path, data)
    before = snapshot_workflow(project)
    assert "/private/name" not in json.dumps(before)
    data["sweeps"]["width"] = data["sweeps"].pop("window")
    data["nodes"]["smooth"]["settings"]["window"]["sweep"] = "width"
    write(path, data)
    result = compare_workflow(project, before)
    assert result["changes"]["axis_bindings"] == ["smooth"]
    assert not result["direct"]


def test_decay_setting_and_typed_declaration(tmp_path):
    project = shutil.copytree(EXAMPLE.parent / "contributions/decay", tmp_path / "decay")
    path = project / "workflow.json"
    data = read(path)
    del data["sweeps"]["steps"]
    data["nodes"]["solve"]["settings"]["steps"] = 4
    write(path, data)
    before = snapshot_workflow(project)
    data["nodes"]["solve"]["settings"]["steps"] = 8
    data["inputs"]["rates"]["type"] += "/subtype"
    write(path, data)
    result = compare_workflow(project, before)
    assert result["direct"] == {"solve": ["setting.steps", "inputs.rates"]}
    assert result["current"]["edges"][0]["type"].endswith("/subtype")
    assert result["affected"]["metrics"] == ["calls", "error"]


def test_split_shared_sweep(project):
    path = project / "workflow.json"
    data = read(path)
    data["nodes"]["other"] = {
        "module": "smooth", "inputs": {"signal": "smooth.smoothed"},
        "settings": {"window": {"sweep": "window"}},
    }
    write(path, data)
    before = snapshot_workflow(project)
    data["sweeps"]["independent"] = data["sweeps"]["window"]
    data["nodes"]["other"]["settings"]["window"]["sweep"] = "independent"
    write(path, data)
    result = compare_workflow(project, before)
    assert result["current"]["branches"] == 18
    assert result["direct"] == {"other": ["sweep.window"]}


def test_pinned_dependency_change_is_a_direct_cause(project):
    from praxic import compare_workflow, snapshot_workflow

    manifest = project / "smooth/module.json"
    old = snapshot_workflow(project)
    write(manifest, {**read(manifest), "python_lock": {"another-package": "9.0.0"}})
    new = compare_workflow(project, old)
    assert new["direct"] == {"smooth": ["contract"]}
    assert new["downstream"] == ["score"]


def test_declaration_order_matters_for_limited_runs(project):
    old = snapshot_workflow(project)
    file = project / "workflow.json"
    doc = read(file)
    doc["sweeps"] = dict(reversed(doc["sweeps"].items()))
    write(file, doc)
    report = compare_workflow(project, old)
    assert report["changed"]
    assert report["changes"]["sweep_order"] == ["method", "window"]
    assert report["direct"] == {"smooth": ["sweep_order"]}
    assert report["downstream"] == ["score"]
