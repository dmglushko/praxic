"""Project runtime bindings: init safety, lookup and launcher dispatch."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from praxic import project_runtime as rt


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def _fake_python(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def _args(python=None, replace=False):
    return SimpleNamespace(python=python, replace=replace)


def test_init_refuses_existing_venv_without_running_it(project, monkeypatch):
    planted = _fake_python(project / ".venv/bin/python")
    calls = []
    monkeypatch.setattr(rt.subprocess, "run", lambda *a, **k: calls.append(a))
    with pytest.raises(ValueError, match="--python"):
        rt.dispatch(_args())
    assert calls == []
    assert not rt.binding(project).exists()
    assert planted.exists()


def test_fresh_init_creates_venv_and_binding(project, monkeypatch):
    calls = []
    monkeypatch.setattr(rt, "_source", lambda: "praxic==0")
    monkeypatch.setattr(rt.venv, "create", lambda target, **k: _fake_python(rt._venv_python(target)))
    monkeypatch.setattr(rt.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    assert rt.dispatch(_args()) == 0
    python = rt._venv_python(project / ".venv")
    assert [c[1:4] for c in calls] == [["-I", "-m", "pip"], ["-I", "-m", "praxic"]]
    assert rt.interpreter(project) == python
    data = json.loads(rt.binding(project).read_text())
    assert data["root"] == os.path.normcase(str(project.resolve()))
    assert (project / "praxic.json").is_file()


def test_failed_fresh_init_removes_partial_venv(project, monkeypatch):
    monkeypatch.setattr(rt, "_source", lambda: "praxic==0")
    monkeypatch.setattr(rt.venv, "create", lambda target, **k: _fake_python(rt._venv_python(target)))

    def fail(cmd, **k):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(rt.subprocess, "run", fail)
    with pytest.raises(ValueError, match="Cannot initialize"):
        rt.dispatch(_args())
    assert not (project / ".venv").exists()
    assert not rt.binding(project).exists()
    assert not (project / "praxic.json").exists()


def test_explicit_python_is_verified_and_bound(project):
    python = Path("/tmp/pxgui/bin/python")
    if not python.is_file():
        pytest.skip("no test interpreter with Praxic")
    assert rt.dispatch(_args(python)) == 0
    assert rt.interpreter(project) == python
    with pytest.raises(ValueError, match="already initialized"):
        rt.dispatch(_args(python))
    assert rt.dispatch(_args(python, replace=True)) == 0


def test_explicit_python_must_exist(project):
    with pytest.raises(ValueError, match="No interpreter"):
        rt.dispatch(_args(project / "missing/python"))
    assert not rt.binding(project).exists()


def test_explicit_python_without_praxic_is_rejected(project):
    with pytest.raises(ValueError, match="Cannot initialize"):
        rt.dispatch(_args(_fake_failing(project)))
    assert not rt.binding(project).exists()


def _fake_failing(root):
    path = root.parent / "bad/python"
    path.parent.mkdir()
    path.write_text("#!/bin/sh\nexit 3\n")
    path.chmod(0o755)
    return path


def test_interpreter_rejects_corrupt_or_foreign_bindings(project, tmp_path):
    path = rt.binding(project)
    path.parent.mkdir(parents=True)
    path.write_text("not json")
    with pytest.raises(ValueError, match="Unreadable"):
        rt.interpreter(project)
    python = _fake_python(tmp_path / "env/bin/python")
    path.write_text(json.dumps({"root": "/elsewhere", "python": str(python)}))
    with pytest.raises(ValueError, match="belongs to"):
        rt.interpreter(project)
    path.write_text(json.dumps({"python": "relative/python"}))
    with pytest.raises(ValueError, match="Missing runtime"):
        rt.interpreter(project)
    path.write_text(json.dumps({"python": str(python)}))
    assert rt.interpreter(project) == python


def test_relative_xdg_config_home_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert rt.binding(tmp_path).is_relative_to(tmp_path / ".config")


def _bind(root, python):
    rt._write_binding(rt.binding(root), root, python)


def test_launch_uses_binding_from_subdirectory(project, monkeypatch, tmp_path):
    python = _fake_python(tmp_path / "env/bin/python")
    _bind(project, python)
    sub = project / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    seen = []
    monkeypatch.setattr(rt.os, "execv", lambda exe, argv: seen.append(argv))
    monkeypatch.setattr(sys, "argv", ["praxic", "run", "x.py"])
    monkeypatch.setattr("praxic.cli.main", lambda: 0)
    rt.launch()
    assert seen == [[str(python), "-I", "-m", "praxic", "run", "x.py"]]


def test_launch_keeps_other_commands_and_unbound_projects_local(project, monkeypatch, tmp_path):
    monkeypatch.setattr(rt.os, "execv", lambda *a: pytest.fail("unexpected exec"))
    monkeypatch.setattr("praxic.cli.main", lambda: 7)
    monkeypatch.setattr(sys, "argv", ["praxic", "run"])
    assert rt.launch() == 7
    _bind(project, _fake_python(tmp_path / "env/bin/python"))
    monkeypatch.setattr(sys, "argv", ["praxic", "init", "--replace"])
    assert rt.launch() == 7


def test_launch_reports_broken_binding(project, monkeypatch, capsys):
    _bind(project, project / "gone/python")
    monkeypatch.setattr(sys, "argv", ["praxic", "plan"])
    assert rt.launch() == 2
    assert "Missing runtime" in capsys.readouterr().err
