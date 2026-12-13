"""Declarative workflows share the ordinary module, cache and report contracts."""

import argparse
import json
import os
import runpy
import shutil
from pathlib import Path

import pytest

from praxic import Cache, load_run, review_protocol, run_experiment
from praxic.workflow import WorkflowError, load_workflow, plan_workflow, run_workflow, validate_workflow
from praxic.workflow_cli import dispatch, register

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"


@pytest.fixture
def example(tmp_path):
    root = tmp_path / "example"
    for folder in ("data", "smooth", "score"):
        shutil.copytree(EXAMPLE / folder, root / folder)
    return Path(shutil.copy(EXAMPLE / "workflow.json", root))


def edit(path, key, value):
    data = json.loads(path.read_text())
    target = data
    *parents, field = key.split(".")
    for parent in parents:
        target = target[parent]
    target[field] = value
    path.write_text(json.dumps(data))


@pytest.mark.parametrize(("key", "value", "error"), [
    ("praxic_workflow", True, "version"),
    ("praxic_workflow", 2, "version"),
    ("extra", {}, "unknown field"),
    ("nodes.smooth.unknown", True, "unknown field"),
    ("nodes.smooth.module", "../smooth", "relative path"),
    ("nodes.score.module", "/tmp", "relative path"),
    ("inputs.signal.path", "missing", "missing file"),
    ("inputs.signal.type", "table", "cannot feed"),
    ("inputs.signal.ext", ".csv", "unknown field"),
    ("nodes.score.inputs.estimate", "score.errors", "cannot feed"),
    ("nodes.score.inputs.estimate", "smooth.typo", "unknown output"),
    ("nodes.score.inputs.estimate", "typo.result", "unknown node"),
    ("nodes.score.inputs.reference", "inputs.typo", "unknown external"),
    ("nodes.score.inputs.reference", ["inputs.clean"], "one file"),
    ("nodes.score.inputs.extra", "inputs.clean", "unknown input"),
    ("nodes.score.inputs", {}, "missing required input"),
    ("nodes.smooth.inputs.signal", "smooth.smoothed", "cycle"),
    ("nodes.smooth.settings.window.sweep", "typo", "unknown sweep"),
    ("nodes.smooth.settings.window.extra", 1, "unknown field"),
    ("nodes.smooth.settings.bad", 5, "unknown setting"),
    ("nodes.smooth.settings.window", -1, "window"),
    ("sweeps.window", [1, 5, 52], "window"),
    ("sweeps.window", [1, True], "integer"),
    ("sweeps.method", ["mean", "bad"], "method"),
    ("sweeps.window", [], "at least one"),
    ("sweeps.window", [1, 1], "ambiguous"),
    ("sweeps.other", [2], "unused"),
    ("artifacts.errors", "score.rmse", "unknown output"),
    ("metrics.rmse", "score.errors", "unknown metric"),
    ("metrics.method", "score.rmse", "duplicate result"),
    ("labels.series", {}, "scalar"),
])
def test_bad_graph(example, key, value, error):
    edit(example, key, value)
    assert error in validate_workflow(example)[0]
    with pytest.raises(WorkflowError, match=error):
        plan_workflow(example)


@pytest.mark.parametrize("raw", ['{"x":1,"x":2}', '{"x":NaN}', '{"x":1e999}', '[]', '{'])
def test_bad_json(example, raw):
    example.write_text(raw)
    assert validate_workflow(example)


def test_static_and_probe_do_not_execute(example, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    marker = tmp_path / "executed"
    (example.parent / "smooth/smooth.py").write_text(f"open({str(marker)!r}, 'w').close()")
    data = json.loads(example.read_text())
    data["nodes"] = dict(reversed(data["nodes"].items()))
    example.write_text(json.dumps(data))
    assert validate_workflow(example.parent) == []
    plan = plan_workflow(example)
    assert plan["order"] == ["smooth", "score"]
    assert plan["branches"] == 6 and len(plan["edges"]) == 3
    assert plan["nodes"]["smooth"]["resources"]["mem"] == "512M"
    assert not (tmp_path / ".praxic_cache").exists()
    probe = plan_workflow(example, probe_cache=True)["cache"]
    assert probe["requests"] == 12 and probe["cached"] == 0
    assert probe["resources"]["stages"][0]["mem"] == "512M"
    assert not marker.exists()


def test_saved_example(tmp_path):
    cache = Cache(tmp_path / "cache")
    out = tmp_path / "out"
    workflow = load_workflow(EXAMPLE)
    report = run_workflow(workflow, cache=cache, out=out)
    assert report.cache_misses == 11 and report.cache_hits == 1
    assert plan_workflow(workflow, cache=cache, probe_cache=True)["cache"]["cached"] == 11
    again = run_workflow(EXAMPLE, cache=cache, require_cached=True)
    assert again.cache_misses == 0 and again.cache_hits == 12
    saved = load_run(out)
    assert len(saved) == 6
    assert {(b["method"], b["window"]) for b in saved} == {
        (m, w) for m in ("mean", "median") for w in (1, 5, 9)
    }
    for branch in saved:
        assert branch["method"] == branch.choices["method"]
        assert branch["window"] == branch.choices["window"]
        assert branch["rmse"] == json.loads(branch["errors"].path.read_text())["rmse"]
        assert branch["smoothed"].path.is_file()
    assert review_protocol(out, EXAMPLE / "workflow-review.json")["status"] == "comparable"


def test_fixed_settings_and_defaults(example, tmp_path):
    edit(example, "sweeps", {})
    edit(example, "nodes.smooth.settings", {"window": 3})
    edit(example, "metrics", {})
    report = run_workflow(example, cache=Cache(tmp_path / "cache"))
    assert len(report.branches) == 1
    assert set(report.branches[0].outputs) == {"series", "smoothed", "errors"}


def test_missing_metric(example, tmp_path):
    edit(example.parent / "score/module.json", "metrics.unwritten", {})
    edit(example, "metrics.rmse", "score.unwritten")
    with pytest.raises(WorkflowError, match="unwritten"):
        run_workflow(example, cache=Cache(tmp_path / "cache"))


def test_cli(example, tmp_path, capsys):
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers())

    def invoke(cmd, *extra, code=0):
        args = parser.parse_args(["workflow", cmd, str(example), "--json", *extra])
        assert dispatch(args) == code
        return json.loads(capsys.readouterr().out)

    assert invoke("validate")["status"] == "ok"
    assert invoke("plan")["order"] == ["smooth", "score"]
    options = ["--cache-dir", str(tmp_path / "cache")]
    assert invoke("run", *options, "--out", str(tmp_path / "out"))["rows"][0]["rmse"] > 0
    assert invoke("plan", *options, "--probe-cache")["cache"]["new"] == 0
    edit(example, "nodes", {})
    assert invoke("validate", code=1)["status"] == "error"


def test_python_pipeline_shares_cache_and_scores(tmp_path):
    cache = Cache(tmp_path / "cache")
    pipeline = runpy.run_path(str(EXAMPLE / "pipeline.py"))["pipeline"]
    expected = run_experiment(pipeline, cache=cache)
    actual = run_workflow(EXAMPLE, cache=cache, require_cached=True)
    assert [(b.choices, b["rmse"]) for b in actual.branches] == [
        (b.choices, b["rmse"]) for b in expected.branches
    ]


def test_multiple_optional_and_subtypes(example):
    manifest = example.parent / "score/module.json"
    edit(manifest, "inputs.estimate", {"type": "table", "multiple": True})
    edit(manifest, "inputs.reference", {"type": "file", "optional": True})
    edit(example, "nodes.score.inputs", {"estimate": ["smooth.smoothed", "inputs.clean"]})
    plan = plan_workflow(example)
    assert [e["from"] for e in plan["edges"] if e["to"] == "score.estimate"] == [
        "smooth.smoothed", "inputs.clean"
    ]


def test_executable_plan_skips_dependency_scan(example, tmp_path):
    folder = example.parent / "score"
    edit(folder / "module.json", "runtime", "executable")
    (folder / "score.py").chmod(0o755)
    assert plan_workflow(example)["branches"] == 6
    with pytest.raises(WorkflowError, match="Python modules"):
        plan_workflow(example, probe_cache=True)


@pytest.fixture
def workflow_cli(example, tmp_path, monkeypatch, capsys):
    from praxic.cli import main

    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith("PRAXIC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    def invoke(command, *args, path="example", code=0, warned=False):
        result = main(["workflow", command, path, "--json", *args])
        output = capsys.readouterr()
        data = json.loads(output.out)
        assert result == code, data
        if warned:
            warning, = data["warnings"]
            assert "--config" in warning and "example/praxic.json" in warning
            assert warning in output.err
        else:
            assert "warnings" not in data and "warning:" not in output.err
        return data

    return invoke


def test_workflow_ignores_adjacent_settings(workflow_cli, monkeypatch):
    from praxic import new_config, save_config

    adjacent = Path("example/praxic.json")
    adjacent.write_text("invalid and untrusted")
    assert workflow_cli("validate")["status"] == "ok"
    plan = workflow_cli("plan", path="example/workflow.json", warned=True)
    assert (plan["profile"], plan["preset"], plan["verify_hashes"]) == ("quick", "generic", False)
    save_config("praxic.json", new_config(profile="research"))
    run = workflow_cli("run", "--out", "run", "--select", "window=1", warned=True)
    assert run["profile"] == "research" and run["verify_hashes"] is True
    assert run["settings_sha256"] != plan["settings_sha256"]
    assert "error" in workflow_cli("plan", "--config", str(adjacent), code=2)
    monkeypatch.setenv("PRAXIC_CONFIG", "praxic.json")
    assert workflow_cli("plan")["profile"] == "research"
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    assert workflow_cli("plan")["settings_sha256"] == plan["settings_sha256"]


def test_explicit_workflow_settings(workflow_cli, monkeypatch):
    from praxic import load_config, new_config, save_config

    config = "example/praxic.json"
    save_config(config, {**new_config(profile="research"), "preset": "signal-processing",
                         "cache": {"verify_hashes": False}})
    monkeypatch.setenv("PRAXIC_CONFIG", "missing.json")
    args = ("--config", config, "--select", "window=1")
    plan = workflow_cli("plan", *args, "--probe-cache")
    assert plan["settings_sha256"] == load_config(project=config).fingerprint()
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    run = workflow_cli("run", *args, "--out", "run", "--expect-settings", plan["settings_sha256"])
    saved = load_run("run").report.configuration
    for data in (plan, run):
        assert data["profile"] == saved["profile"] == "research"
        assert data["preset"] == saved["preset"] == "signal-processing"
        assert data["verify_hashes"] is saved["cache"]["verify_hashes"] is False
    warm = workflow_cli("run", *args, "--out", "warm", "--require-cached", "--summary-only")
    assert warm["cache_hits"] and warm["verify_hashes"] is False
    edit(Path(config), "cache.verify_hashes", True)
    refused = workflow_cli("run", *args, "--out", "changed", "--expect-settings", plan["settings_sha256"], code=2)
    assert "settings changed" in refused["error"] and refused["verify_hashes"] is True
    assert not Path("changed").exists()
    monkeypatch.delenv("PRAXIC_NO_CONFIG")
    monkeypatch.delenv("PRAXIC_CONFIG")
    monkeypatch.chdir("example")
    assert workflow_cli("plan", path=".")["settings_sha256"] == refused["settings_sha256"]


def test_workflow_cache_only_preflight(workflow_cli):
    args = ("--out", "run", "--cache-dir", "missing", "--require-cached")
    assert "missing.json" in workflow_cli("run", *args, "--config", "missing.json", code=2)["error"]
    assert "No cache" in workflow_cli("run", *args, code=2)["error"]
    assert not Path("missing").exists() and not Path("run").exists()
