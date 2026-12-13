"""Portable config previews and guarded imports."""

import json
import os

import pytest

from praxic.cli import main
from praxic.config import config_path, new_config, read_config, save_config
from praxic.config_compare import compare_settings


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return tmp_path


def cli(capsys, action, *options, code=0):
    assert main(["config", action, "proposal.json", *options, "--json"]) == code
    return json.loads(capsys.readouterr().out)


def test_profile_and_removed_override():
    current = {**new_config(profile="quick"), "execution": {"warmup": 0}}
    result = compare_settings(current, new_config(profile="publication"), env={})
    assert result["declared"] == {
        "profile": {"before": "quick", "after": "publication"},
        "execution.warmup": {"before": 0, "after": None},
    }
    assert result["effective"]["cache.mode"] == {"before": None, "after": "off"}
    assert result["effective"]["execution.warmup"] == {"before": 0, "after": 1}
    assert result["sources"]["execution.repeats"] == {
        "before": "default", "after": "profile:publication"}
    assert current["execution"]["warmup"] == 0
    assert json.loads(json.dumps(result)) == result


def test_identical_and_masked_changes():
    proposal = {**new_config(), "execution": {"cores": 8}}
    assert not any(compare_settings(proposal, proposal, env={}).values())
    result = compare_settings(None, proposal, env={"PRAXIC_CORES": "2"})
    assert result["effective"] == {}
    assert result["unchanged"] == {"execution.cores": 2}
    assert result["sources"]["execution.cores"]["after"] == "environment"
    machine = {**new_config("machine"), "machine": {"max_cores": 1}}
    current = {**new_config(), "execution": {"cores": 4}}
    result = compare_settings(current, proposal, machine=machine, env={})
    assert result["effective"] == {}
    assert result["unchanged"] == {"execution.cores": 1}
    assert result["limits"]["execution.cores"]["before"]["requested"] == 4
    assert result["limits"]["execution.cores"]["after"] == {
        "requested": 8, "source": "project", "limit": "machine.max_cores"}


def test_missing_project_preview_private_read_only(workspace, capsys, monkeypatch):
    monkeypatch.setenv("PRAXIC_CACHE_DIR", "private-env")
    machine = {**new_config("machine"), "machine": {
        "max_cores": 1, "cache_dir": "/private-local", "account": "private-account"}}
    save_config(config_path("machine"), machine)
    proposal = {**new_config(), "execution": {"cores": 8}}
    save_config("proposal.json", proposal)

    def snapshot():
        return {p: p.read_bytes() if p.is_file() else None for p in workspace.rglob("*")}

    original = snapshot()
    result = cli(capsys, "diff")
    assert result["effective"]["execution.cores"] == {"before": None, "after": 1}
    assert "private" not in json.dumps(result)
    assert main(["config", "diff", "proposal.json"]) == 0
    output = capsys.readouterr().out
    assert "machine.max_cores" in output and "private" not in output
    assert result["diff_sha256"] in output
    assert original == snapshot()
    monkeypatch.setenv("UNRELATED", "changed")
    cli(capsys, "import", "--replace", "--expect-diff", result["diff_sha256"])
    assert read_config(config_path())[0] == proposal


@pytest.mark.parametrize("change", ["current", "machine", "proposal", "environment", "created"])
def test_stale_preview(change, capsys, monkeypatch):
    paths = {"current": config_path(), "machine": config_path("machine"),
             "proposal": config_path().with_name("proposal.json")}
    if change != "created":
        save_config(paths["current"], new_config())
    save_config(paths["machine"], new_config("machine"))
    save_config(paths["proposal"], new_config(profile="publication"))
    token = cli(capsys, "diff")["diff_sha256"]
    if change == "environment":
        monkeypatch.setenv("PRAXIC_CORES", "5")
    elif change == "created":
        save_config(paths["current"], new_config())
    else:
        path = paths[change]
        path.write_bytes(path.read_bytes() + b" ")
    original = config_path().read_bytes()
    error = cli(capsys, "import", "--replace", "--expect-diff", token, code=2)
    assert "config diff" in error["error"]
    assert config_path().read_bytes() == original
    fresh = cli(capsys, "diff")["diff_sha256"]
    cli(capsys, "import", "--replace", "--expect-diff", fresh)
    assert read_config(config_path())[0] == new_config(profile="publication")


def test_project_only_and_replace_required(capsys):
    with pytest.raises(ValueError):
        compare_settings(new_config("machine"), new_config())
    with pytest.raises(ValueError):
        compare_settings(None, new_config("machine"))
    save_config("proposal.json", new_config("machine"))
    cli(capsys, "diff", code=2)
    cli(capsys, "import", "--replace", "--expect-diff", "invalid", code=2)
    assert "--replace" in cli(capsys, "import", "--expect-diff", "invalid", code=2)["error"]
    assert not config_path().exists()


def test_invalid_machine_is_private_and_plain_import_still_works(capsys, monkeypatch):
    save_config("proposal.json", new_config())
    monkeypatch.setenv("PRAXIC_MACHINE_CONFIG", "/private/missing/machine.json")
    error = cli(capsys, "diff", code=2)
    assert "machine" in error["error"] and "private" not in json.dumps(error)
    cli(capsys, "import")
    assert read_config(config_path())[0] == new_config()


def test_project_changed_between_confirmation_and_save(capsys, monkeypatch):
    from praxic import config_cli

    revision = save_config(config_path(), new_config())
    save_config("proposal.json", new_config(profile="publication"))
    token = cli(capsys, "diff")["diff_sha256"]
    concurrent = new_config(profile="research")

    def concurrent_save(path, data, *, expected_sha256):
        save_config(path, concurrent, expected_sha256=revision)
        return save_config(path, data, expected_sha256=expected_sha256)

    monkeypatch.setattr(config_cli, "save_config", concurrent_save)
    cli(capsys, "import", "--replace", "--expect-diff", token, code=2)
    assert read_config(config_path())[0] == concurrent


def test_same_file_import_preserves_exact_bytes(workspace, capsys):
    active = config_path()
    raw = json.dumps(new_config(profile="research"), separators=(",", ":")).encode()
    active.write_bytes(raw)
    assert main(["config", "diff", str(active), "--json"]) == 0
    token = json.loads(capsys.readouterr().out)["diff_sha256"]
    assert main(["config", "import", str(active), "--replace", "--expect-diff", token, "--json"]) == 2
    assert "separate" in json.loads(capsys.readouterr().out)["error"]
    assert active.read_bytes() == raw
