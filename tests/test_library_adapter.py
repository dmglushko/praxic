"""One real Eigen integration and compile boundary checks for Studio."""

import json
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from praxic import Cache, web_library
from praxic.modules import load_module, run_module
from praxic.web_library import request

HEADER = Path(__file__).resolve().parents[1] / "examples/imports/eigen_solve.hpp"
SPEC = {"header": "solver.hpp", "function": "solve", "name": "eigen-solve"}
toolchain = pytest.mark.skipif(
    not shutil.which("g++") or not all(p.is_file() for p in web_library._HEADERS),
    reason="Optional g++, Eigen and nlohmann/json required",
)


@pytest.fixture
def project(tmp_path):
    shutil.copyfile(HEADER, tmp_path / SPEC["header"])
    return SimpleNamespace(root=tmp_path, lock=threading.Lock())


def approved(project):
    review = request(project, "library-review", SPEC)
    return {**SPEC, "sha": review["sha"], "trusted": True}


@toolchain
def test_eigen_snapshot(project):
    created = request(project, "library-compile", approved(project))
    root = project.root / created["path"]
    (project.root / SPEC["header"]).unlink()
    module = load_module(root)
    assert (root / "library.hpp").read_bytes() == HEADER.read_bytes()
    assert set(module.files) == {"module.json", "solver", "library.hpp", "adapter.cpp"}
    assert json.loads((root / "module.json").read_text())["x-operation"] == "solve"
    assert module.inputs["system"].type == module.outputs["solution"].type == "json"
    system = project.root / "system.json"
    system.write_text('{"A":[[3,1],[1,2]],"b":[9,8]}')
    cache = Cache(project.root / "cache")
    result = run_module(module, {"system": system}, cache=cache)["solution"]
    assert json.loads(result.path.read_text()) == pytest.approx([2, 3])
    assert run_module(module, {"system": system}, cache=cache)["solution"].cached
    output = project.root / "result.json"
    for bad in ["{}", '{"A":[[1,2]],"b":[1]}', '{"A":[[true]],"b":[1]}',
                '{"A":[[0]],"b":[1]}', '{"A":[[1]],"b":[]}']:
        system.write_text(bad)
        proc = subprocess.run([root / "solver", "--solution", output, "--system", system],
                              capture_output=True, timeout=5)
        assert proc.returncode == 1 and proc.stderr and not output.exists()


@toolchain
def test_reject_wrong_signature(project):
    (project.root / SPEC["header"]).write_text(
        "#include <Eigen/Dense>\nEigen::VectorXd solve(Eigen::MatrixXd, Eigen::VectorXd b) { return b; }")
    with pytest.raises(ValueError, match="Unsupported solver signature"):
        request(project, "library-compile", approved(project))
    assert not list((project.root / "modules").iterdir())
    assert not project.lock.locked()


@pytest.fixture
def no_build(project, monkeypatch):
    monkeypatch.setattr(web_library, "_HEADERS", ())
    monkeypatch.setattr(shutil, "which", lambda _: "/usr/bin/g++")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("Unexpected build or run"))
    return project


def test_reject_stale_or_untrusted(no_build):
    project = no_build
    body = approved(project)
    assert not (project.root / "modules").exists()
    for changes in [{"trusted": 1}, {"sha": None}, {"function": "other"}, {"name": "other"}]:
        with pytest.raises(ValueError):
            request(project, "library-compile", {**body, **changes})
    with project.lock, pytest.raises(ValueError, match="in progress"):
        request(project, "library-compile", body)
    (project.root / SPEC["header"]).write_text("// changed")
    with pytest.raises(ValueError, match="changed"):
        request(project, "library-compile", body)
    assert not (project.root / "modules").exists()


def test_reject_invalid_paths_and_toolchain(no_build, monkeypatch):
    project = no_build
    (project.root / "linked.hpp").symlink_to(HEADER)
    for changes in [{"header": "../solver.hpp"}, {"header": str(HEADER)}, {"header": "linked.hpp"},
                    {"function": "solve()"}, {"name": "../other"}]:
        with pytest.raises(ValueError):
            request(project, "library-review", {**SPEC, **changes})
    monkeypatch.setattr(shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="Eigen"):
        request(project, "library-review", SPEC)


def test_no_clobber_even_during_build(no_build, monkeypatch):
    project = no_build
    target = project.root / "modules" / SPEC["name"]

    def race(folder, command):
        (folder / "solver").touch(mode=0o755)
        target.mkdir()

    monkeypatch.setattr(web_library, "_compile", race)
    with pytest.raises(FileExistsError):
        request(project, "library-compile", approved(project))
    assert list(target.iterdir()) == []
    with pytest.raises(ValueError, match="already exists"):
        approved(project)


def test_timeout_cleanup(project, monkeypatch):
    monkeypatch.setattr(web_library, "_HEADERS", ())
    monkeypatch.setattr(web_library, "_TIMEOUT", 0.05)
    compiler = project.root / "g++"
    compiler.write_text("#!/bin/sh\nsleep 10\n")
    compiler.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda _: str(compiler))
    with pytest.raises(ValueError, match="stopped"):
        request(project, "library-compile", approved(project))
    assert not project.lock.locked()
    assert not list((project.root / "modules").iterdir())
