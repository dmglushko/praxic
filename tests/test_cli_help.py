"""Public command discovery, routing and usage errors."""

import json
from importlib import metadata
from pathlib import Path

import pytest

from praxic import cli, launch_cli
from praxic.cache import Cache


def output(capsys, argv, code=0, **kwargs):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv, **kwargs)
    assert exc.value.code == code
    return capsys.readouterr()


def test_command_guide(capsys):
    help_text = output(capsys, ["--help"]).out
    names = [name for group in cli._GROUPS.values() for name in group]
    assert sorted(names) == sorted(cli.build_parser().commands)
    for name in names:
        assert f"  {name} " in help_text
        assert "usage:" in output(capsys, [name, "-h"]).out
    assert "praxic run experiment.py --out runs/first" in help_text
    assert "\x1b" not in help_text
    assert help_text.isascii()


def test_custom_program_and_cache(capsys):
    class CustomCache(Cache):
        env_prefix = "EXAMPLE_"

    def help_for(*args):
        return output(capsys, [*args, "--help"], cache_type=CustomCache, prog="demo").out

    assert "demo plan experiment.py" in help_for()
    assert "EXAMPLE_DIR" in help_for("cache")
    assert "demo plan" in help_for("plan")
    text = help_for("run")
    for form in ("SCRIPT --out NEW_DIR", "status DIR", "bundle DIR"):
        assert f"demo run {form}" in text
    assert "--max-new-stage-executions" in text
    assert "without sandboxing" in text
    assert "--verify" in help_for("run", "status")
    assert "--link-only" in help_for("run", "bundle")


def test_distribution_version(capsys, monkeypatch):
    def version(name):
        assert name == "praxic"
        return "1.2.3"

    monkeypatch.setattr(metadata, "version", version)
    assert output(capsys, ["--version"], prog="demo").out == "demo 1.2.3\n"

    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    assert output(capsys, ["--version"]).out == "praxic unknown\n"


@pytest.mark.parametrize("argv", [
    [], ["inspec"], ["plan"], ["run"], ["run", "example.py"],
    ["run", "example.py", "--out", "new", "--cores", "many"],
    ["run", "status"], ["run", "bundle"], ["cache", "clean", "--max-gb", "bad"],
    ["config", "set"], ["plan", "example.py", "--max-b", "1"],
])
def test_usage_errors(capsys, argv):
    result = output(capsys, [*argv, "--json"], 2)
    assert not result.err
    error = json.loads(result.out)
    assert error == {"status": "error", "error": error["error"]}
    assert error["error"] and "usage:" not in error["error"]
    result = output(capsys, argv, 2)
    assert not result.out
    assert "usage:" in result.err
    if argv == ["inspec"]:
        assert "Did you mean 'inspect'?" in result.err


def test_script_and_saved_run(tmp_path, capsys, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root / "src"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    args = [str(root / "examples/quadrature.py"), "--cache", "cache", "--max-branches", "1", "--json"]
    assert cli.main(["plan", *args]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert cli.main(["run", "--out", "result", *args]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert cli.main(["run", "bundle", "result", "--stages", "--cache-dir", "cache"]) == 0
    assert "Bundled result" in capsys.readouterr().out
    assert cli.main(["run", "status", "result", "--stages", "--verify"]) == 0
    status = capsys.readouterr().out.split()
    assert status[status.index("Bundled:") + 1] == "1/1"
    assert status[status.index("Corrupted:") + 1] == "0"


def test_direct_launch_usage(capsys):
    with pytest.raises(SystemExit) as exc:
        launch_cli.main(["run", "experiment.py", "--json"])
    assert exc.value.code == 2
    assert "--out" in json.loads(capsys.readouterr().out)["error"]


def test_new_project_public_api(tmp_path, capsys):
    from praxic import WorkflowDraft, create_project

    project = tmp_path / "demo"
    assert cli.main(["new", str(project), "--preset", "optimization", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["preset"] == "optimization"
    assert WorkflowDraft.open(project).validate().branches == 4
    assert cli.main(["new", str(project), "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    assert create_project(tmp_path / "from-python")["status"] == "created"
