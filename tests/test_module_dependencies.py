"""Exact Python distribution pins follow the interpreter and the stage request."""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from praxic import Cache, module_cli, run_experiment
from praxic.modules import (
    ModuleError,
    check_module_env,
    init_module,
    inspect_module,
    install_module,
    load_module,
    pack_module,
    run_module,
    validate_module,
)
from praxic.project import pack_project, restore_project
from praxic.workflow import load_workflow, plan_workflow, run_workflow


def edit(root, **fields):
    path = root / "module.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


@pytest.fixture
def root(tmp_path):
    return init_module(tmp_path / "starter").root


@pytest.fixture
def install(tmp_path, monkeypatch):
    site = tmp_path / "packages"
    site.mkdir()
    # Only the launched interpreter sees this path. Never import the distribution.
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(site), os.environ.get("PYTHONPATH", "")]))
    (site / "sample_dist.py").write_text("raise RuntimeError('imported a dependency')")

    def write(version, name="sample-dist"):
        folder = site / f"{name.replace('-', '_')}-{version}.dist-info"
        folder.mkdir()
        (folder / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        return folder

    return write


@pytest.mark.parametrize("lock", [
    None, [], ["pkg==1"], "pkg==1", {"pkg": 1}, {"pkg": None}, {"pkg": ""},
    {"foo.Bar": "1", "FOO__bar": "1"}, {"pkg[extra]": "1"}, {"-pkg": "1"},
    {"pkg ": "1"}, {"pkg": "==1"}, {"pkg": ">=1"}, {"pkg": "1.*"},
    {"pkg": "1; sys_platform"}, {"pkg": "1+"}, {"pkg": "1\n"}, {"pkg": "latest"},
])
def test_bad_lock(root, lock):
    edit(root, python_lock=lock)
    assert "python_lock" in " ".join(validate_module(root))


def test_executable_lock(root):
    edit(root, runtime="executable", python_lock={"pkg": "1"})
    assert "python_lock requires the python runtime" in validate_module(root)


def test_informational_requires_preserve_identity(root, tmp_path):
    cache = Cache(tmp_path / "cache")
    original = load_module(root).stage().code_identity(cache)
    assert "python_lock" not in original
    for requires in ([], ["missing>=3", "anything==1", "external library"]):
        edit(root, requires=requires, python_lock={})
        assert load_module(root).stage().code_identity(cache) == original
        assert check_module_env(root)["installed"] == {}


def test_pack_check_and_install_are_passive(root, tmp_path, install, capsys):
    marker = tmp_path / "executed"
    (root / "main.py").write_text(f"open({str(marker)!r}, 'w').close()")
    edit(root, python_lock={"Sample.Dist": "1.0+cpu", "other-demo": "2"})
    archive = tmp_path / "example.zip"
    pack_module(root, archive)
    assert validate_module(archive) == []
    restored = install_module(archive, tmp_path / "copy")
    assert restored.python_lock == inspect_module(archive)["python_lock"]
    install("1.0")
    assert module_cli.main(["module", "check-env", str(archive), "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["python"] == sys.executable
    assert report["status"] == "mismatch"
    assert report["installed"] == {"sample-dist": "1.0", "other-demo": None}
    assert len(report["problems"]) == 2
    assert module_cli.main(["module", "check-env", str(restored.root)]) == 1
    assert "missing" in capsys.readouterr().out
    with pytest.raises(ModuleError, match="other-demo"):
        run_module(restored, {"values": root / "example.csv"}, cache=Cache(tmp_path / "cache"))
    assert not marker.exists()


def test_upgrade_rechecks_reused_stage_and_changes_key(root, tmp_path, install, capsys):
    cache = Cache(tmp_path / "cache")
    old = install("1.0+cpu")
    install("2.0rc1", "other-demo")
    edit(root, python_lock={"Sample_Dist": "1.0+cpu", "other-demo": "2.0rc1"})
    module = load_module(root)
    stage = module.stage()
    inputs = {"values": root / "example.csv"}
    settings = module.resolve_settings()
    assert not run_module(module, inputs, cache=cache)["scaled"].cached
    copy = shutil.copytree(root, tmp_path / "copy")
    edit(copy, python_lock={"Other.Demo": "2.0rc1", "sample-dist": "1.0+cpu"})
    assert run_module(copy, inputs, cache=cache, require_cached=True)["scaled"].cached
    assert module_cli.main(["module", "check-env", str(copy / "module.json"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["installed"] == module.python_lock
    shutil.rmtree(old)
    with pytest.raises(ModuleError, match="missing"):
        cache.run(stage, inputs=inputs, settings=settings, require_cached=True)
    install("1.0+gpu")
    with pytest.raises(ModuleError, match="installed 1.0"):
        run_module(module, inputs, cache=cache)
    edit(copy, python_lock={"sample-dist": "1.0+gpu", "other-demo": "2.0rc1"})
    assert not run_module(copy, inputs, cache=cache)["scaled"].cached
    edit(copy, python_lock={"sample-dist": "1.0+gpu"})
    assert not run_module(copy, inputs, cache=cache)["scaled"].cached


def test_project_workflow_plan_and_lazy(tmp_path, install):
    source = shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "source")
    edit(source / "smooth", python_lock={"sample-dist": "1"})
    path = source / "workflow.json"
    graph = json.loads(path.read_text())
    graph["sweeps"] = {"window": [1], "method": ["mean"]}
    path.write_text(json.dumps(graph))
    archive, dest = tmp_path / "project", tmp_path / "restored"
    pack_project(source, archive, include_inputs=True)
    restore_project(archive, dest)
    workflow = load_workflow(dest)
    assert workflow.modules["smooth"].python_lock == {"sample-dist": "1"}
    assert plan_workflow(workflow)["branches"] == 1
    cache = Cache(tmp_path / "cache")
    old = install("1")
    assert run_workflow(source, cache=cache).cache_misses == 2
    assert plan_workflow(workflow, cache=cache, probe_cache=True)["cache"]["cached"] == 2
    assert run_experiment(workflow, cache=cache, cores=2, lazy=True).cache_hits == 2
    shutil.rmtree(old)
    install("2")
    with pytest.raises(ModuleError, match="installed 2"):
        plan_workflow(workflow, cache=cache, probe_cache=True)
    with pytest.raises(ModuleError, match="installed 2"):
        run_experiment(workflow, cache=cache, cores=2, lazy=True)
    edit(dest / "smooth", python_lock={"sample-dist": "2"})
    assert run_workflow(dest, cache=cache).cache_misses >= 1


def test_upgrade_between_lookup_and_launch(root, tmp_path, install, monkeypatch):
    old = install("1")
    marker = tmp_path / "executed"
    (root / "main.py").write_text(f"open({str(marker)!r}, 'w').close()")
    edit(root, python_lock={"sample-dist": "1"})
    cache = Cache(tmp_path / "cache")

    def miss(*args, **kwargs):
        shutil.rmtree(old)
        install("2")

    monkeypatch.setattr(cache, "lookup", miss)
    with pytest.raises(ModuleError, match="installed 2"):
        run_module(root, {"values": root / "example.csv"}, cache=cache)
    assert not marker.exists()


def test_locked_module_rejects_per_call_search_path(root, tmp_path, install):
    install("1")
    edit(root, python_lock={"sample-dist": "1"})
    module = load_module(root)

    def pipeline(run):
        return module.run(run, inputs={"values": root / "example.csv"}, env={"PYTHONPATH": ""})

    with pytest.raises(ModuleError, match="search paths"):
        run_experiment(pipeline, cache=Cache(tmp_path / "cache"))
