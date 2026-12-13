"""One configuration contract across scripts, commands and desktop editing."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from praxic import (
    ResidentBudgetError, config_path, load_config, load_run, new_config, preset_catalog,
    read_config, resolve_config, save_config, validate_config,
)
from praxic.cli import main
from praxic.config import FIELDS, PROFILES, parse_setting, with_setting

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "examples/quadrature.py"
WORKFLOW = ROOT / "examples/modules/workflow.json"


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")) or name == "CUDA_VISIBLE_DEVICES":
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    # Source checkout or installed wheel under test.
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    return tmp_path


def cli(capsys, *args, code=0):
    assert main([*map(str, args), "--json"]) == code
    return json.loads(capsys.readouterr().out)


def test_absent_settings_are_passive(workspace, capsys):
    assert config_path() == workspace / "praxic.json"
    assert config_path("machine") == workspace / "xdg/praxic/config.json"
    assert load_config().experiment_options() == {}
    assert cli(capsys, "config", "show")["settings"]["profile"] == "quick"
    assert cli(capsys, "config", "profiles").keys() == PROFILES.keys()
    assert not list(workspace.iterdir())
    assert set(FIELDS["preset"].choices) == set(preset_catalog())


@pytest.mark.parametrize("name", PROFILES)
def test_profile_roundtrip(name):
    config = resolve_config(project=new_config(profile=name))
    assert config.get("profile") == name
    for key, value in PROFILES[name][2].items():
        assert config.get(key) == value
        assert config.sources[key] == f"profile:{name}"
    assert resolve_config(project=config.portable()) == config


@pytest.mark.parametrize("obj", [
    [], {"version": True}, {"project": "test"}, {"version": 2}, {"scope": []}, {"extra": False},
    {"machine": {}}, {"preset": "/tmp/preset"}, {"profile": "unknown"}, {"cache": None},
    {"execution.cores": 4}, {"execution": {"cores": True}}, {"execution": {"cores": 1.0}},
    {"cache": {"mode": False}}, {"execution": {"max_branches": 0}}, {"cache": {"verfiy": True}},
    {"slurm": {"time": "00:70:00"}}, {"slurm": {"mem": "1 GB"}},
    {"execution": {"lazy": 1}}, {"replay": {"timeout_s": float("inf")}},
])
def test_bad_files(obj):
    with pytest.raises(ValueError):
        validate_config({**new_config(), **obj} if isinstance(obj, dict) else obj)


@pytest.mark.parametrize("key, value", [
    ("cache_dir", "relative/path"), ("cache_dir", "/with\nnewline"), ("account", "$(hostname)"),
    ("gpu_ids", [0, "0"]), ("gpu_ids", "-1"), ("gpu_ids", [False]), ("gpu_ids", [-1]),
    ("lock_mode", "auto"), ("cache_max_gb", float("nan")), ("memory_mb", -1),
])
def test_bad_machine_values(key, value):
    with pytest.raises(ValueError):
        with_setting(new_config("machine"), "machine." + key, value)


def test_strict_reading_and_conflicting_updates(workspace):
    path = workspace / "config"
    path.write_text('{"name":1,"name":2}')
    with pytest.raises(ValueError, match="uplicate"):
        read_config(path)
    with pytest.raises(FileExistsError):
        save_config(path, new_config())
    assert path.read_text() == '{"name":1,"name":2}'
    path.unlink()
    first = save_config(path, new_config())
    doc, revision = read_config(path)
    assert revision == first
    saved = save_config(path, with_setting(doc, "profile", "research"), expected_sha256=first)
    with pytest.raises(ValueError, match="changed"):
        save_config(path, doc, expected_sha256=first)
    with pytest.raises(ValueError, match="scope|configuration"):
        save_config(path, new_config("machine"), expected_sha256=saved)
    assert path.stat().st_mode & 0o777 == 0o600
    alias = path.with_suffix(".link")
    alias.symlink_to(path)
    with pytest.raises(OSError):
        read_config(alias)
    with pytest.raises(OSError):
        save_config(alias, doc, expected_sha256=saved)
    assert read_config(path)[1] == saved
    assert set(workspace.iterdir()) == {path, alias}


def test_file_override_and_disable(workspace, monkeypatch):
    other = workspace / "other.json"
    save_config(other, new_config(profile="development"))
    monkeypatch.setenv("PRAXIC_CONFIG", str(other))
    assert load_config().get("execution.lazy") is True
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    assert load_config().get("execution.lazy") is None
    assert load_config(project=other).get("execution.lazy")
    with pytest.raises(FileNotFoundError):
        load_config(project=workspace / "missing")


def test_layering_and_share_without_local_paths(workspace, capsys, monkeypatch):
    cli(capsys, "config", "init", "--scope", "machine", "--profile", "development")
    for key, value in [("machine.max_cores", 3), ("machine.cache_dir", workspace / "local"),
                       ("machine.partition", "compute"), ("execution.repeats", 2)]:
        cli(capsys, "config", "set", key, value, "--scope", "machine")
    cli(capsys, "config", "init", "--profile", "research")
    cli(capsys, "config", "set", "execution.cores", 8)
    cli(capsys, "config", "set", "execution.repeats", 4)
    cli(capsys, "config", "set", "cache.verify_hashes", "false")
    assert cli(capsys, "config", "set", "machine.max_cores", 6, code=2)["status"] == "error"
    monkeypatch.setenv("PRAXIC_CACHE_DIR", "new")
    monkeypatch.setenv("PRAXIC_CORES", "5")
    monkeypatch.setenv("PRAXIC_CACHE_MAX_GB", "0.5")
    current = load_config()
    assert current.limits["execution.cores"]["requested"] == 5
    assert current.cores() == 3 and current.cores(2) == 2
    with pytest.raises(ValueError, match="max_cores"):
        current.cores(4)
    assert current.sources["machine.cache_dir"] == "environment"
    assert current.get("cache.verify_hashes") is False
    assert current.get("execution.repeats") == 4
    cache = current.open_cache()
    assert cache.root == workspace / "new" and cache.max_bytes == 2**29
    cli(capsys, "config", "unset", "cache.verify_hashes")
    assert load_config().get("cache.verify_hashes") is True
    cli(capsys, "config", "export", "portable.json")
    portable = cli(capsys, "config", "validate", "portable.json")
    assert portable == {**new_config(profile="research"), "execution": {"cores": 8, "repeats": 4}}
    cli(capsys, "config", "import", "portable.json", code=2)
    cli(capsys, "config", "import", "portable.json", "--replace")
    cli(capsys, "config", "import", config_path("machine"), "--replace", code=2)
    assert cli(capsys, "config", "show", "--scope", "project") == portable


def test_script_and_launch_respect_limits_and_explicit_flags(workspace, capsys):
    local = {**new_config("machine"), "machine": {"max_cores": 1, "cache_dir": str(workspace / "local")}}
    save_config(config_path("machine"), local)
    cfg = {**new_config(profile="research"), "execution": {"cores": 8, "repeats": 2, "max_branches": 1},
           "launch": {"max_new_stage_executions": 0}}
    save_config(config_path(), cfg)
    assert cli(capsys, "run", SCRIPT, "--out", "blocked", code=1)["status"] == "budget_exceeded"
    assert cli(capsys, "run", SCRIPT, "--out", "too-many", "--cores", "2", code=1)["status"] == "error"
    result = cli(capsys, "run", SCRIPT, "--out", "saved", "--max-new-stage-executions", 2)
    assert result["status"] == "partial" and result["executed"] == 1
    assert (workspace / "local/objects").is_dir()
    report = json.loads(Path("saved/report.json").read_bytes())
    record = report["configuration"]
    assert record["execution"]["cores"] == 1 and record["execution"]["repeats"] == 2
    assert record["cache"] == {"bundle": "outputs", "verify_hashes": True}
    assert "machine" not in record and str(workspace) not in json.dumps(record)
    assert load_run("saved").report.configuration == record
    assert cli(capsys, "run", SCRIPT, "--out", "warm")["cached"] == 1
    result = subprocess.run([sys.executable, SCRIPT, "--cores", "2", "--json"], capture_output=True)
    assert result.returncode == 2 and "max_cores" in json.loads(result.stdout)["error"]
    result = subprocess.run([sys.executable, SCRIPT, "--max-branches", "2", "--json"],
                            capture_output=True, check=True)
    assert json.loads(result.stdout)["branches"] == 2


def test_publication_keeps_fresh_stage_outputs(capsys):
    save_config(config_path(), {**new_config(profile="publication"), "execution": {"max_branches": 1}})
    for name in ("first", "second"):
        result = cli(capsys, "run", SCRIPT, "--out", name)
        assert result["executed"] == 1 and result["cached"] == 0
        data = json.loads(Path(result["report"]).read_bytes())
        assert data["configuration"]["execution"]["warmup"] == 1
        assert data["configuration"]["execution"]["repeats"] == 3
        assert list((Path(name) / "objects").iterdir())


def test_workflow_and_preset(workspace, capsys):
    cfg = {**new_config(profile="development"), "execution": {"max_branches": 2}, "preset": "optimization"}
    save_config(config_path(), cfg)
    result = cli(capsys, "workflow", "plan", WORKFLOW, "--probe-cache")
    assert result["branches"] == 6 and result["cache"]["branches"] == 2
    result = cli(capsys, "workflow", "run", WORKFLOW, "--out", "saved")
    assert result["status"] == "partial" and result["branches"] == 2
    assert load_run("saved").report.configuration["execution"]["lazy"]
    cli(capsys, "preset", "init", "demo")
    assert json.loads((workspace / "demo/preset.json").read_bytes()) == preset_catalog()["optimization"]


def test_resident_slurm_and_queue(workspace, capsys):
    cfg = {**new_config(profile="hpc"), "resident": {"cpu_mb": 10, "gpu_mb": 2000}}
    local = {**new_config("machine"), "machine": {
        "slurm_cache_dir": str(workspace / "shared"), "partition": "work", "account": "demo",
        "max_cores": 1, "memory_mb": 4, "gpu_ids": [2], "gpu_memory_mb": 1000}}
    save_config(config_path(), cfg)
    save_config(config_path("machine"), local)
    with load_config().resident_session(devices=("cpu", "cuda:0")) as session:
        assert session.budget("cpu") == 4 * 1024**2 and session.budget("cuda:0") == 1000 * 1024**2
        with pytest.raises(ResidentBudgetError):
            session.put(object(), nbytes=5 * 1024**2)
    assert main(["slurm", "render", str(SCRIPT), "--run-id", "demo", "--out", "scripts"]) == 0
    capsys.readouterr()
    shell = (workspace / "scripts/launch.sh").read_text()
    assert "--partition=work" in shell and "--account=demo" in shell and "--cpus-per-task=2" in shell
    assert not (workspace / "shared").exists()
    (workspace / "job.py").write_text("raise AssertionError()")
    (workspace / "queue.json").write_text(json.dumps({"version": 1, "jobs": [{"id": "test", "script": "job.py"}]}))
    limits = cli(capsys, "queue", "plan", "queue.json")["limits"]
    assert limits == {"cores": 1, "memory_mb": 4, "gpu_ids": ["2"]}


def test_bad_environment_and_strict_parsing(monkeypatch, capsys):
    monkeypatch.setenv("PRAXIC_CACHE_MAX_GB", "oops")
    assert "PRAXIC_CACHE_MAX_GB" in cli(capsys, "config", "show", code=2)["error"]
    with pytest.raises(ValueError):
        parse_setting("execution.cores", "true")
    with pytest.raises(ValueError):
        parse_setting("execution.lazy", "1")
    assert parse_setting("machine.gpu_ids", '["GPU-1",2]') == ["GPU-1", "2"]


@pytest.mark.parametrize("lock", ["none", "flock"])
def test_slurm_does_not_inherit_single_machine_locks(workspace, capsys, monkeypatch, lock):
    machine = {**new_config("machine"), "machine": {"lock_mode": lock}}
    save_config(config_path("machine"), machine)
    cache = load_config().open_cache()
    assert cache.lock_mode.value == lock
    monkeypatch.setenv("SLURM_JOB_ID", "123")
    settings = load_config()
    assert settings.get("machine.lock_mode") == "lockfile"
    with pytest.raises(ValueError, match="conflicts"):
        settings.open_cache(existing=True)
    assert settings.open_cache(workspace / "cluster").lock_mode.value == "lockfile"
