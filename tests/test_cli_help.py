"""Public command discovery, routing and usage errors."""

import json
from importlib import metadata
from pathlib import Path

import pytest

from praxic import cache_cli, cli, launch_cli, review_cli
from praxic.experiment_cli import experiment_main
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

    monkeypatch.setattr(cli, "build_parser", lambda **kwargs: pytest.fail("registered commands for --version"))
    monkeypatch.setattr(metadata, "version", version)
    assert output(capsys, ["--version"], prog="demo").out == "demo 1.2.3\n"

    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    assert output(capsys, ["--version"]).out == "praxic unknown\n"


@pytest.mark.parametrize("argv", [
    [], ["inspec"], ["review"], ["plan"], ["run"], ["run", "example.py"],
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


@pytest.mark.parametrize("entry, argv", [
    (review_cli, ["review"]),
    (review_cli, ["review", "data.csv", "--target", "bad"]),
    (review_cli, ["table", "export", "run", "dir"]),
    (cache_cli, ["exec"]),
    (cache_cli, ["module", "run", "mod", "--refresh", "--require-cached"]),
    (cache_cli, ["exec", "program", "--unknown"]),
])
def test_component_usage(capsys, entry, argv):
    with pytest.raises(SystemExit) as exc:
        entry.main([*argv, "--json"])
    assert exc.value.code == 2
    result = capsys.readouterr()
    error = json.loads(result.out)
    assert error == {"status": "error", "error": error["error"]}
    assert error["error"] and not result.err

    with pytest.raises(SystemExit) as exc:
        entry.main(argv)
    assert exc.value.code == 2
    result = capsys.readouterr()
    assert "usage:" in result.err and not result.out

    with pytest.raises(SystemExit) as exc:
        entry.main([argv[0], "--help", "--json"])
    assert exc.value.code == 0
    result = capsys.readouterr()
    assert "usage:" in result.out and not result.err


@pytest.mark.parametrize("entry, prog", [(cache_cli, "praxic-cache"), (review_cli, "praxic-review")])
def test_component_version(monkeypatch, capsys, entry, prog):
    monkeypatch.setattr(metadata, "version", lambda name: "1.2.3" if name == prog else "wrong")
    monkeypatch.setattr(entry, "register", lambda *args: pytest.fail("registered commands for --version"))
    with pytest.raises(SystemExit) as exc:
        entry.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"{prog} 1.2.3\n"


def test_json_after_separator_is_positional(capsys):
    result = output(capsys, ["compare", "--", "--json"], 2)
    assert not result.out and "candidate" in result.err


@pytest.mark.parametrize("argv", [
    ["plan", "script.py"], ["run", "script.py", "--out", "result"],
    ["run", "status", "result"], ["run", "bundle", "result"],
    ["workflow", "plan", "flow", "--probe-cache"],
    ["workflow", "run", "flow", "--out", "result", "--require-cached"],
    ["module", "run", "mod", "--require-cached"], ["exec", "tool", "--refresh"],
    ["cache", "status"],
])
def test_cache_aliases(capsys, argv):
    parser = cli.build_parser()
    original = parser.parse_args([*argv, "--cache-dir", "data"])
    assert original == parser.parse_args([*argv, "--cache", "data"])
    assert str(getattr(original, "cache_dir", None) or original.cache) == "data"
    help_text = output(capsys, [*argv, "--help"]).out
    assert {"--cache-dir", "--cache"} <= set(help_text.replace(",", " ").split())


@pytest.mark.parametrize("flag", ["--cache", "--cache-dir"])
def test_direct_script_cache(flag, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    monkeypatch.delenv("PRAXIC_PLAN_JSON", raising=False)
    assert experiment_main(lambda run: {}, argv=["--count", flag, "custom"]) == 0
    assert (tmp_path / "custom").is_dir()
    assert "branches: 1" in capsys.readouterr().out
    assert experiment_main(lambda run: {}, argv=[flag, "saved/cache", "--out", "saved", "--json"]) == 2
    assert "--out" in json.loads(capsys.readouterr().out)["error"]
    assert not (tmp_path / "saved").exists()
    assert experiment_main(lambda run: {}, cache=Cache(tmp_path / "fixed"),
                           argv=[flag, "other", "--json"]) == 2
    assert not (tmp_path / "other").exists()
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_direct_script_json_usage(capsys):
    with pytest.raises(SystemExit) as exc:
        experiment_main(lambda run: {}, argv=["--cores", "bad", "--json"])
    assert exc.value.code == 2
    result = capsys.readouterr()
    assert "--cores" in json.loads(result.out)["error"] and not result.err
    assert experiment_main(lambda run: {}, argv=["--json", "--max-branches", "0"]) == 2
    result = capsys.readouterr()
    assert "--max-branches" in json.loads(result.out)["error"] and not result.err
