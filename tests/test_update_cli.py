"""Project installs and updates use a fresh source tree and the intended Python."""

import subprocess
import sys

import pytest

from praxic import cli, update_cli


@pytest.fixture
def commands(monkeypatch):
    calls = []
    monkeypatch.setattr(update_cli.subprocess, "run", lambda args, **kw: calls.append(args))
    monkeypatch.setattr(update_cli.subprocess, "check_output", lambda *a, **kw: "abc123\n")
    monkeypatch.setattr(update_cli.venv, "create", lambda path, **kw: calls.append(["create", path]))
    monkeypatch.setattr(sys, "prefix", "/project/venv")
    monkeypatch.setattr(update_cli, "_origin", lambda: {})
    return calls


def test_new_project(tmp_path, monkeypatch, commands, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["install", "--studio"]) == 0
    create, pip = commands
    assert create == ["create", tmp_path / ".venv"]
    assert pip == [str(tmp_path / ".venv/bin/python"), "-m", "pip", "install", "--upgrade",
                   f"praxic[studio] @ git+{update_cli._REPOSITORY}@abc123"]
    assert "abc123" in capsys.readouterr().out


def test_update_uses_running_environment(commands):
    assert cli.main(["update"]) == 0
    resolve, reinstall = commands
    requirement = f"praxic @ git+{update_cli._REPOSITORY}@abc123"
    pip = [sys.executable, "-m", "pip", "install"]
    assert resolve == [*pip, "--upgrade", requirement]
    assert reinstall == [*pip, "--force-reinstall", "--no-deps", requirement]


def test_current_commit_needs_no_forced_reinstall(commands, monkeypatch):
    monkeypatch.setattr(update_cli, "_origin", lambda: {"vcs_info": {"commit_id": "abc123"}})
    assert cli.main(["update"]) == 0
    assert not commands
    assert cli.main(["update", "--studio"]) == 0
    assert len(commands) == 1


def test_refuse_existing_target_and_editable_install(commands, tmp_path, monkeypatch):
    assert cli.main(["install", "--venv", str(tmp_path)]) == 2
    monkeypatch.setattr(update_cli, "_origin", lambda: {"dir_info": {"editable": True}})
    assert cli.main(["update"]) == 2
    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    assert cli.main(["update"]) == 2
    assert not commands


def test_lookup_failure_does_not_create_environment(commands, monkeypatch, tmp_path):
    def fail(args, **kwargs):
        raise subprocess.CalledProcessError(128, args)

    monkeypatch.setattr(update_cli.subprocess, "check_output", fail)
    assert cli.main(["install", "--venv", str(tmp_path / "new")]) == 128
    assert not commands
