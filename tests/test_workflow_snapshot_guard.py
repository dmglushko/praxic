"""Admission against reviewed workflow evidence, before opening a cache."""

import json
import os
import shutil
from pathlib import Path

import pytest

from praxic import load_workflow, run_workflow, snapshot_workflow
from praxic.cli import main
from praxic.workflow import WorkflowError


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith("PRAXIC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "study")


def test_reviewed_partial_and_warm_run(project, capsys):
    assert main(["impact", "snapshot", str(project), "--out", "review.json", "--json"]) == 0
    reviewed = json.loads(capsys.readouterr().out)
    assert main(["workflow", "plan", str(project), "--json"]) == 0
    settings = json.loads(capsys.readouterr().out)["settings_sha256"]
    args = ["workflow", "run", str(project), "--json", "--select", "method=median",
            "--select", "window=5", "--expect-settings", settings, "--expect-snapshot", reviewed["id"],
            "--cache-dir", "custom/cache"]
    for out, limit in (("cold", 2), ("warm", 0)):
        assert main([*args, "--out", out, "--max-new-stage-executions", str(limit)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "partial" and result["branches"] == 1
        assert result["new_stage_executions"] == limit and result["cache_hits"] == 2 - limit
        assert result["snapshot_id"] == reviewed["id"]
        assert json.loads(Path(out, "workflow-snapshot.json").read_bytes()) == reviewed
    assert Path("custom/cache").is_dir() and not Path(".praxic_cache").exists()


def test_relocated_project(project):
    reviewed = snapshot_workflow(project)
    moved = project.rename("moved")
    report = run_workflow(load_workflow(moved), expected_snapshot=reviewed["id"], out="run")
    assert len(report.branches) == 6 and all(b.ok for b in report.branches)
    assert report.workflow_evidence == {"status": "stable", "snapshot_id": reviewed["id"]}
    assert json.loads(Path("run/workflow-snapshot.json").read_bytes()) == reviewed


@pytest.mark.parametrize("change", ["smooth/smooth.py", "smooth/series.py", "smooth/module.json",
                                    "data/clean.csv", "sweep_order", "labels", "invalid_id", "wrong_id"])
def test_refusal_precedes_execution(project, change, capsys, monkeypatch):
    workflow = load_workflow(project)
    expected = snapshot_workflow(workflow)["id"]
    if change == "invalid_id":
        expected = ""
    elif change == "wrong_id":
        expected = "0" * 64
    elif change in ("sweep_order", "labels"):
        data = json.loads(workflow.path.read_bytes())
        if change == "sweep_order":
            data["sweeps"] = dict(reversed(data["sweeps"].items()))
        else:
            data["labels"]["series"] = "other"
        workflow.path.write_text(json.dumps(data))
    else:
        with (project / change).open("a") as file:
            file.write("\n")

    def unexpected_run(*args, **kwargs):
        pytest.fail("started experiment before checking the reviewed snapshot")

    monkeypatch.setattr("praxic.workflow.run_experiment", unexpected_run)
    with pytest.raises(WorkflowError, match="snapshot"):
        run_workflow(workflow, out="run", expected_snapshot=expected)
    assert main(["workflow", "run", str(project), "--out", "run", "--expect-snapshot", expected,
                 "--cache-dir", "new/cache", "--json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error" and "snapshot" in result["error"]
    assert set(Path.cwd().iterdir()) == {project}


def test_guard_rechecks_after_execution(project, monkeypatch):
    from praxic.workflow import run_experiment

    def change_after_run(*args, **kwargs):
        report = run_experiment(*args, **kwargs)
        (project / "data/clean.csv").write_text("changed")
        return report

    monkeypatch.setattr("praxic.workflow.run_experiment", change_after_run)
    report = run_workflow(project, expected_snapshot=snapshot_workflow(project)["id"],
                          out="changed", select={"window": "5", "method": "median"})
    assert report.workflow_evidence == {"status": "changed"}
    assert not report.branches[0].ok
    assert not Path("changed/workflow-snapshot.json").exists()
