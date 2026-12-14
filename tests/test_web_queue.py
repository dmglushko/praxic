"""Browser queue lifecycle on an isolated local project."""
import json
from pathlib import Path
import shutil
import time

import pytest

from praxic.web_studio import Project


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "series")
    return Project(tmp_path)


def save(project, jobs=None):
    data = {"plan": {"version": 1, "jobs": jobs or [{"id": "test", "workflow": "series"}]},
            "path": "batch.json"}
    saved = project.request("queue-save", data)
    return {"path": "batch.json", "queueRevision": saved["revision"], "out": "first"}


def wait(project, directory, accepted):
    for _ in range(300):
        snapshot = project.request("queue-status", {"directory": directory})
        if snapshot["state"] in accepted:
            return snapshot
        time.sleep(0.05)
    pytest.fail(str(snapshot))


def test_queue_edits_conflict_and_escape(project, tmp_path):
    options = save(project)
    file = tmp_path / "batch.json"
    initial = project.request("queue-open", options)
    project.request("queue-save", {**options, "plan": initial["plan"]})
    assert initial == project.request("queue-open", options)
    file.write_text(file.read_text() + "\n")
    with pytest.raises(ValueError, match="changed"):
        project.request("queue-save", {**options, "plan": initial["plan"]})
    outside = tmp_path.parent / "elsewhere.json"
    (tmp_path / "alias").symlink_to(tmp_path.parent)
    for path in ("../elsewhere.json", "alias/elsewhere.json"):
        with pytest.raises(ValueError, match="inside"):
            project.request("queue-save", {"path": path, "plan": initial["plan"]})
    assert not outside.exists()


def test_queue_confirm_run_logs_results_and_resume(project, tmp_path):
    options = save(project)
    preview = project.request("queue-plan", options)
    assert not (tmp_path / "first").exists()
    assert preview["plan"]["jobs"][0]["id"] == "test"
    options["command"] = preview["command"]
    with pytest.raises(ValueError, match="changed"):
        project.request("queue-run", {**options, "out": "other"})
    target = tmp_path / "series/data/signal.csv"
    target.write_text(target.read_text() + "\n")
    with pytest.raises(ValueError, match="changed"):
        project.request("queue-run", options)
    options["command"] = project.request("queue-plan", options)["command"]
    assert project.request("queue-run", options)["directory"] == "first"
    result = wait(project, "first", {"succeeded", "failed"})
    assert result["state"] == "succeeded", result
    query = {"directory": "first", "job": "test"}
    assert "branches" in project.request("queue-attempt", {**query, "stream": "stdout"})["log"]
    assert len(project.request("queue-attempt", {**query, "stream": "results"})["rows"]) == 6
    options.update(out="next", resume="first")
    options["command"] = project.request("queue-plan", options)["command"]
    project.request("queue-run", options)
    assert wait(project, "next", {"succeeded"})["jobs"][0]["attempts"] == 0


def test_controls_and_shared_pool(project, tmp_path):
    (tmp_path / "delay.py").write_text("import time\ntime.sleep(10)\n")
    options = save(project, [{"id": "slow", "script": "delay.py"}])
    options["pool"] = "reservations"
    options["command"] = project.request("queue-plan", options)["command"]
    result = project.request("queue-run", options)
    wait(project, "first", {"running"})
    try:
        assert "capacity" in project.request("queue-pool", result)
        for control, state in [("pause", "paused"), ("continue", "running")]:
            project.request("queue-control", {**result, "control": control})
            wait(project, "first", {state})
    finally:
        project.request("queue-control", {**result, "control": "cancel"})
    wait(project, "first", {"cancelled"})


def test_refuse_external_status_paths(project, tmp_path):
    (tmp_path / "status.json").write_text(json.dumps({
        "version": 1, "jobs": [{"id": "bad", "stderr": "../stderr.log"}],
        "resource_pool": "../pool"}))
    with pytest.raises(ValueError, match="inside"):
        project.request("queue-attempt", {"directory": ".", "job": "bad", "stream": "stderr"})
    with pytest.raises(ValueError, match="inside"):
        project.request("queue-pool", {"directory": "."})


def test_preserves_numeric_types(project, tmp_path):
    path = tmp_path / "batch.json"
    initial = '{"version": 1, "jobs":[{"id":"test","workflow":"series","timeout_s":1.0}]}'
    path.write_text(initial)
    draft = project.request("queue-open", {"path": "batch.json"})
    draft["plan"]["jobs"][0]["timeout_s"] = 1
    project.request("queue-save", {"path": "batch.json", "queueRevision": draft["revision"], "plan": draft["plan"]})
    assert path.read_text() == initial
