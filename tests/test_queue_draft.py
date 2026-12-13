"""Headless queue editing and explicit confirmation before launch."""

import argparse
import json
import os
import shutil
from pathlib import Path

import pytest

from praxic import queue_cli
from praxic.config import new_config, save_config
from praxic.queue import plan_queue, run_queue
from praxic.queue_draft import QueueDraft


@pytest.fixture
def draft(tmp_path, monkeypatch):
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    monkeypatch.delenv("PRAXIC_PROFILE", raising=False)
    (tmp_path / "job.py").write_text("raise AssertionError('must never import this script')")
    (tmp_path / "input").write_text("original")
    draft = QueueDraft(tmp_path / "queue.json")
    draft.set_job(dict(id="first", script="job.py", inputs=["input"]))
    return draft


def test_partial_edit_and_round_trip(draft):
    assert draft.dirty and draft.path.is_absolute()
    draft.set_job(dict(id="last", depends_on=["first"]))
    with pytest.raises(ValueError, match="script or workflow"):
        draft.save()
    assert not draft.path.exists()
    with pytest.raises(ValueError, match="depends on"):
        draft.remove_job("first")
    draft.set_job(dict(id="last", depends_on=["first"], script="job.py"))
    draft.set_limits(cores=1, gpu_ids=[0])
    draft.set_limits(memory_mb=0, gpu_ids=[])
    assert draft.data["limits"] == {"memory_mb": 0, "gpu_ids": []}
    draft.set_limits()
    assert "limits" not in draft.data
    preview = draft.validate()
    assert not draft.path.exists()
    assert [j["id"] for j in preview["jobs"]] == ["first", "last"]
    assert draft.data["jobs"][0] == dict(id="first", script="job.py", inputs=["input"])
    assert draft.save() == draft.path
    assert not draft.dirty
    assert json.loads(draft.path.read_bytes()) == draft.data
    assert json.loads(json.dumps(preview)) == plan_queue(draft.path)
    edited = QueueDraft.open(draft.path)
    assert not edited.dirty
    edited.data["jobs"][0]["priority"] = 2
    assert edited.dirty
    edited.remove_job("last")
    edited.save()
    assert not edited.dirty
    assert QueueDraft.open(edited.path).data == edited.data


def test_revision_conflicts(draft):
    path = draft.save()
    other = QueueDraft.open(path)
    draft.set_limits(cores=1)
    draft.save()
    saved = path.read_bytes()
    other.set_limits(memory_mb=0)
    with pytest.raises(ValueError, match="changed"):
        other.save()
    assert other.dirty and path.read_bytes() == saved
    fresh = QueueDraft(path)
    fresh.set_job(dict(id="new", script="job.py"))
    with pytest.raises(FileExistsError):
        fresh.save()
    path.write_bytes(saved + b" ")
    with pytest.raises(ValueError, match="changed"):
        draft.save()
    assert path.read_bytes() == saved + b" "


def test_replaced_by_symlink(draft):
    path = draft.save()
    target = path.rename(path.with_suffix(".old"))
    path.symlink_to(target)
    draft.set_limits(cores=1)
    with pytest.raises(OSError):
        draft.save()
    assert path.is_symlink() and "limits" not in json.loads(target.read_bytes())


@pytest.mark.parametrize("explicit", [True, False])
def test_child_directory(draft, monkeypatch, explicit):
    project = draft.path.parent
    caller = project / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    monkeypatch.delenv("PRAXIC_NO_CONFIG")
    monkeypatch.delenv("PRAXIC_CONFIG", raising=False)
    monkeypatch.setenv("PRAXIC_CACHE_DIR", "cache")
    monkeypatch.setenv("PRAXIC_MACHINE_CONFIG", "machine.json")
    save_config(project / "machine.json", new_config("machine"))
    filename = "local.json" if explicit else "praxic.json"
    if explicit:
        monkeypatch.setenv("PRAXIC_CONFIG", filename)
    save_config(project / filename, new_config(profile="publication"))
    env = os.environ.copy()
    editor = QueueDraft(draft.path, project_directory=True)
    editor.data = draft.data
    preview = editor.validate()
    editor.save()
    assert QueueDraft.open(editor.path, project_directory=True).validate() == preview
    assert Path.cwd() == caller and os.environ == env
    monkeypatch.chdir(project)
    assert plan_queue(editor.path) == preview


@pytest.mark.parametrize("change", ["script", "input", "config", "plan", "limits", "workflow"])
def test_confirmation_rejects_drift(draft, tmp_path, change, monkeypatch):
    if change == "workflow":
        shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "modules")
        draft.set_job(dict(id="graph", workflow="modules"))
    path = draft.save()
    before = plan_queue(path)
    options = {}
    if change == "config":
        monkeypatch.setenv("PRAXIC_PROFILE", "publication")
    elif change == "plan":
        draft.data["jobs"][0]["priority"] = 1
        draft.save()
    elif change == "limits":
        options["memory_mb"] = 0 if before["limits"]["memory_mb"] else 1
        assert plan_queue(path, **options)["fingerprint"] == before["fingerprint"]
    else:
        file = {"script": "job.py", "input": "input", "workflow": "modules/smooth/series.py"}[change]
        (tmp_path / file).write_text("changed")
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="confirmation"):
        run_queue(path, out, expected_plan=before["confirmation_sha256"], **options)
    assert not out.exists()


def test_cli_confirmation(draft, tmp_path, capsys):
    (tmp_path / "job.py").write_text("pass")
    path = draft.save()
    parser = argparse.ArgumentParser()
    queue_cli.register(parser.add_subparsers(required=True))

    def cli(*args):
        return queue_cli.dispatch(parser.parse_args(["queue", *map(str, args), "--json"]))

    assert cli("plan", path) == 0
    token = json.loads(capsys.readouterr().out)["confirmation_sha256"]
    out = tmp_path / "out"
    assert cli("run", path, "--out", out, "--expect-plan", "wrong") == 2
    assert "confirmation" in json.loads(capsys.readouterr().out)["error"]
    assert not out.exists()
    assert cli("run", path, "--out", out, "--expect-plan", token) == 0
    assert json.loads(capsys.readouterr().out)["confirmation_sha256"] == token


def test_resume_without_confirmation_field(draft, tmp_path):
    (tmp_path / "job.py").write_text(
        "import pathlib, sys\npathlib.Path(sys.argv[sys.argv.index('--out') + 1]).mkdir()\n"
    )
    path = draft.save()
    previous = tmp_path / "previous"
    status = run_queue(path, previous)
    del status["confirmation_sha256"]
    (previous / "status.json").write_text(json.dumps(status))
    token = plan_queue(path, memory_mb=0)["confirmation_sha256"]
    resumed = run_queue(path, tmp_path / "next", resume_from=previous, expected_plan=token, memory_mb=0)
    assert resumed["state"] == "succeeded"
    assert resumed["jobs"][0]["attempts"] == 0
