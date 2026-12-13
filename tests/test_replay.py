"""Integrity, isolation and evidence checks for independent replay."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from praxic import Cache, check_replay, pack_replay, run_experiment, run_replay
from praxic import _replay_linux
from praxic.cli import main

SCRIPT = """from pathlib import Path
from praxic import experiment_main

def experiment(run):
    return {"value": int(Path("input/n.txt").read_text())}

if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
"""


@pytest.fixture
def project(tmp_path):
    original = tmp_path / "source"
    (original / "input").mkdir(parents=True)
    (original / "input/n.txt").write_text("42")
    (original / "other.txt").write_text("private")
    (original / "main.py").write_text(SCRIPT)
    (original / "checks.json").write_text(json.dumps({
        "format": "praxic-verification-protocol", "version": 1,
        "checks": [{"name": "positive", "output": "value", "op": ">", "value": 0}],
    }))
    run_experiment(lambda run: {"value": 42}, cache=Cache(tmp_path / "cache")).save(original / "baseline")
    return original


def pack(root, name="package", **options):
    kwargs = dict(root=root, inputs=["input/n.txt"], script="main.py", protocol=root / "checks.json")
    return pack_replay(root / "baseline", root.parent / name, **{**kwargs, **options})


@pytest.fixture(scope="module")
def bubblewrap():
    binary = shutil.which("bwrap")
    if binary:
        probe = subprocess.run(
            [binary, "--unshare-all", "--unshare-user", "--disable-userns", "--ro-bind", "/usr", "/usr",
             "--ro-bind", "/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64", "--", "/usr/bin/true"],
            capture_output=True, text=True,
        )
        if probe.returncode == 0:
            return
    reason = "Bubblewrap not installed" if not binary else probe.stderr.strip()
    if os.environ.get("PRAXIC_TEST_REPLAY") == "required":
        pytest.fail(reason)
    pytest.skip(reason)


def test_integrity_and_offline_check(project, tmp_path, monkeypatch):
    (project / "main.py").write_text("raise RuntimeError('must never be run at pack or check time')")
    (project / "main.py").chmod(0o755)
    info = pack(project)
    package = tmp_path / "package"
    assert {str(f.relative_to(package)) for f in package.rglob("*") if f.is_file()} == {
        "files/main.py", "files/input/n.txt", "manifest.json", "protocol.json", "baseline.json"
    }
    assert (package / "files/main.py").stat().st_mode & 0o100
    assert info["baseline_status"] == "pass"
    assert check_replay(package, expected_sha256=info["manifest_sha256"]) == info
    with pytest.raises(FileExistsError):
        pack(project)
    monkeypatch.setattr(_replay_linux, "execute", lambda *args: pytest.fail("unvalidated package ran"))
    with pytest.raises(ValueError, match="expected SHA"):
        run_replay(package, tmp_path / "out", expected_sha256="b" * 64)
    assert not (tmp_path / "out").exists()
    (package / "manifest.json").write_bytes((package / "manifest.json").read_bytes() + b"\n")
    with pytest.raises(ValueError, match="expected SHA"):
        check_replay(package, expected_sha256=info["manifest_sha256"])


@pytest.mark.parametrize("file", ["files/main.py", "files/input/n.txt", "baseline.json", "protocol.json"])
def test_digest_mismatch_prevents_execution(tmp_path, project, file, monkeypatch):
    pack(project)
    package = tmp_path / "package"
    (package / file).write_text("changed")
    monkeypatch.setattr(_replay_linux, "execute", lambda *args: pytest.fail("changed bytes ran"))
    for fn, args in [(check_replay, (package,)), (run_replay, (package, tmp_path / "out"))]:
        with pytest.raises(ValueError, match="SHA-256 mismatch"):
            fn(*args)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("value", ["../other", "input/../other", "", None, "/etc", "./main", "nested\\name"])
def test_bad_imported_paths(project, tmp_path, value):
    pack(project)
    path = tmp_path / "package/manifest.json"
    data = json.loads(path.read_bytes())
    data["files"][0]["path"] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        check_replay(path.parent)


def test_special_files_and_linked_directories(project, tmp_path):
    (project / "linked").symlink_to(project / "input", target_is_directory=True)
    (project / "shortcut").symlink_to(project / "main.py")
    os.mkfifo(project / "pipe")
    for inputs in (["linked/n.txt"], ["shortcut"], ["pipe"], ["../other"], ["main.py"], ["input"]):
        with pytest.raises((ValueError, OSError)):
            pack(project, inputs=inputs)
        assert not (tmp_path / "package").exists()
    pack(project)
    data = tmp_path / "package/files/input/n.txt"
    data.unlink()
    data.symlink_to(project / "input/n.txt")
    with pytest.raises(OSError):
        check_replay(tmp_path / "package")


def test_replay_does_not_overwrite(tmp_path, project):
    pack(project)
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep").write_text("original")
    with pytest.raises(FileExistsError):
        run_replay(tmp_path / "package", out)
    assert (out / "keep").read_text() == "original"


@pytest.mark.parametrize("bad", [
    {"timeout_s": float("inf")}, {"timeout_s": 0}, {"scratch_mb": -1}, {"cores": True},
    {"memory_mb": 0}, {"atol": -1}, {"rtol": float("nan")},
])
def test_bad_limits(tmp_path, bad):
    with pytest.raises(ValueError):
        run_replay(tmp_path / "missing", tmp_path / "out", **bad)
    assert not (tmp_path / "out").exists()


def test_no_fallback_to_host(project, tmp_path, monkeypatch):
    pack(project)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="Bubblewrap"):
        run_replay(tmp_path / "package", tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_refuse_child_link_to_host_file(project, tmp_path, monkeypatch):
    pack(project)

    def fake_child(work, *_):
        (work / "result/run").mkdir(parents=True)
        (work / "result/run/report.json").symlink_to(project / "baseline/report.json")
        for log in ("stdout.log", "stderr.log"):
            (work / log).touch()
        return {"timed_out": False, "returncode": 0}

    monkeypatch.setattr(_replay_linux, "execute", fake_child)
    evidence = run_replay(tmp_path / "package", tmp_path / "out")
    assert evidence["status"] == "incomplete" and evidence["issues"]
    assert not (tmp_path / "out/run/report.json").exists()


def test_offline_cli(project, tmp_path, capsys):
    package = str(tmp_path / "package")
    assert main(["replay", "pack", str(project / "baseline"), "--script", "main.py", "--input", "input/n.txt",
                 "--root", str(project), "--protocol", str(project / "checks.json"), "--out", package, "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert main(["replay", "check", package, "--expect-sha256", info["manifest_sha256"], "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == info
    assert main(["replay", "check", package, "--expect-sha256", "bad", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_replay_isolated_inputs_and_limits(bubblewrap, project, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SAMPLE_PRIVATE_SETTING", "private")
    prefix = f"""
import os
from pathlib import Path
import resource
assert not Path("other.txt").exists()
assert not Path("checks.json").exists()
assert not Path("baseline/report.json").exists()
assert not Path({str(project)!r}).exists()
assert not Path("/scratch/cache").exists()
assert "SAMPLE_PRIVATE_SETTING" not in os.environ
assert os.environ.get("LD_LIBRARY_PATH") in (None, "/opt/python/lib")
if Path("/opt/python/bin/python").exists():
    assert os.environ["LD_LIBRARY_PATH"] == "/opt/python/lib"
assert len(os.sched_getaffinity(0)) == 1
assert resource.getrlimit(resource.RLIMIT_AS)[0] <= 256 * 1024**2
try:
    Path("input/n.txt").write_text("wrong")
except OSError:
    pass
else:
    raise AssertionError("writable input")
"""
    (project / "main.py").write_text(prefix + SCRIPT)
    info = pack(project)
    (project / "input/n.txt").write_text("99")
    (tmp_path / "package/files/other.txt").write_text("undeclared")
    out = tmp_path / "out"
    assert main(["replay", "run", str(tmp_path / "package"), "--out", str(out), "--expect-sha256",
                 info["manifest_sha256"], "--json", "--memory-mb", "256"]) == 0, (out / "stderr.log").read_text()
    evidence = json.loads(capsys.readouterr().out)
    assert evidence == json.loads((out / "evidence.json").read_bytes())
    assert evidence["status"] == "pass"
    assert evidence["comparison"]["status"] == "match"
    assert evidence["execution"]["limits"]["memory_mb"] == 256
    assert (project / "input/n.txt").read_text() == "99"


def test_changed_replay_and_independent_checks(bubblewrap, tmp_path, project):
    (project / "input/n.txt").write_text("43")
    pack(project)
    result = run_replay(tmp_path / "package", tmp_path / "different")
    assert result["comparison"]["changes"] == [{"choices": {}, "path": ["value"], "kind": "value"}]
    assert result["status"] == "fail" and result["verification"]["status"] == "pass"
    assert run_replay(tmp_path / "package", tmp_path / "tolerant", atol=1)["status"] == "pass"
    (project / "input/n.txt").write_text("-1")
    pack(project, name="bad")
    failed = run_replay(tmp_path / "bad", tmp_path / "checks-fail", atol=100)
    assert failed["comparison"]["status"] == "match"
    assert failed["verification"]["status"] == "fail" and failed["status"] == "fail"


def test_timeout_and_process_failure(bubblewrap, tmp_path, project):
    (project / "main.py").write_text("import time\ntime.sleep(30)")
    pack(project)
    result = run_replay(tmp_path / "package", tmp_path / "timeout", timeout_s=0.25)
    assert result["status"] == "incomplete" and result["execution"]["timed_out"]
    (project / "main.py").write_text("raise RuntimeError('test failure')")
    pack(project, name="bad")
    result = run_replay(tmp_path / "bad", tmp_path / "error")
    assert result["status"] == "incomplete" and result["execution"]["returncode"] != 0
    assert "test failure" in (tmp_path / "error/stderr.log").read_text()


def test_replay_and_corrupted_artifact(bubblewrap, tmp_path, monkeypatch):
    examples = Path(__file__).resolve().parents[1] / "examples"
    original = tmp_path / "original"
    subprocess.run([sys.executable, examples / "optimize.py", "--out", original],
                   env={**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache")}, check=True, capture_output=True)
    package = tmp_path / "package"
    pack_replay(original, package, root=examples, script="optimize.py", protocol=examples / "tour-checks.json")
    out = tmp_path / "out"
    evidence = run_replay(package, out)
    assert evidence["status"] == "pass", (evidence["issues"], (out / "stderr.log").read_text())
    assert evidence["artifacts_checked"] == 5
    assert evidence["measurements"]["counts"]["fresh"] == 5
    assert evidence["measurements"]["counts"]["cached"] == 3
    assert main(["run", "status", str(out / "run"), "--stages", "--verify"]) == 0

    def fake_child(work, *_):
        shutil.copytree(out / "run", work / "result/run")
        for log in ("stdout.log", "stderr.log"):
            (work / log).touch()
        return {"timed_out": False, "returncode": 0}

    monkeypatch.setattr(_replay_linux, "execute", fake_child)
    # Copying the exact baseline report cannot establish new measurements.
    pack_replay(out / "run", tmp_path / "same", root=examples, script="optimize.py",
                protocol=examples / "tour-checks.json")
    stale = run_replay(tmp_path / "same", tmp_path / "stale")
    assert stale["status"] == "incomplete" and any("baseline" in msg for msg in stale["issues"])
    obj = next((out / "run/objects").iterdir())
    obj.chmod(0o600)
    obj.write_bytes(b"edited")
    damaged = run_replay(package, tmp_path / "damaged")
    assert damaged["status"] == "incomplete" and any("BLAKE3" in msg for msg in damaged["issues"])


def test_explicit_roots_can_be_links(tmp_path, project):
    alias = tmp_path / "alias"
    alias.symlink_to(project, target_is_directory=True)
    (project / "latest").symlink_to(project / "baseline", target_is_directory=True)
    info = pack_replay(alias / "latest", tmp_path / "package", root=alias,
                       script=alias / "main.py", inputs=[project / "input/n.txt"],
                       protocol=alias / "checks.json")
    latest = tmp_path / "latest"
    latest.symlink_to(tmp_path / "package", target_is_directory=True)
    assert check_replay(latest) == info


def test_replay_raw_file_result(bubblewrap, project, tmp_path):
    (project / "main.py").write_text(SCRIPT.replace(
        'return {"value":', 'return {"data": run.raw_file("input/n.txt"), "value":'
    ))
    run_experiment(lambda run: {"value": 42, "data": run.raw_file(project / "input/n.txt")},
                   cache=Cache(tmp_path / "cache")).save(project / "raw")
    pack_replay(project / "raw", tmp_path / "package", root=project, script="main.py",
                inputs=["input/n.txt"], protocol=project / "checks.json")
    alias = tmp_path / "latest"
    alias.symlink_to(tmp_path / "package", target_is_directory=True)
    (project / "input/n.txt").write_text("wrong")
    out = tmp_path / "results"
    result = run_replay(alias, out)
    assert result["status"] == "pass", (result["issues"], (out / "stderr.log").read_text())
    assert result["artifacts_checked"] == 1
    assert result["verification"]["status"] == "pass"
    assert len(result["execution"]["praxic_source_sha256"]) == 64
    assert "praxic" in result["execution"]


@pytest.mark.parametrize("path", ["/input/n.txt", "/project/../input/n.txt", "/project/unknown", "/project//etc"])
def test_raw_file_must_belong_to_snapshot(path, project):
    from praxic.replay import _artifacts
    desc = {"path": path, "stage": "input", "location": "external"}
    payload = {"branches": [{"outputs": {"data": {"$artifact": desc}}}]}
    with pytest.raises(ValueError):
        _artifacts(project, project, payload, project)


def test_validate_every_input_reference(project):
    from praxic.hashing import blake3_file
    from praxic.replay import _artifacts
    desc = {"path": "/project/input/n.txt", "stage": "input", "location": "external",
            "content_id": blake3_file(project / "input/n.txt"), "size_bytes": 2}
    for change in ({"size_bytes": 3}, {"content_id": "0"*64}):
        payload = {"branches": [{"outputs": [{"$artifact": desc}, {"$artifact": {**desc, **change}}]}]}
        with pytest.raises(ValueError, match="BLAKE3 or size"):
            _artifacts(project, project, payload, project)


def test_measurement_defaults_do_not_silently_change(bubblewrap, project, tmp_path):
    from praxic import new_config, save_config

    save_config(project / "praxic.json", new_config(profile="publication"))
    subprocess.run([sys.executable, project / "main.py", "--out", "original"], cwd=project,
                   env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                        "PRAXIC_CACHE_DIR": str(tmp_path / "published-cache"),
                        "XDG_CONFIG_HOME": str(tmp_path / "config")},
                   check=True, capture_output=True)
    for include in (False, True):
        inputs = ["input/n.txt"] + (["praxic.json"] if include else [])
        package = tmp_path / f"package-{include}"
        pack_replay(project / "original", package, script="main.py",
                    inputs=inputs, protocol=project / "checks.json", root=project)
        result = run_replay(package, tmp_path / f"result-{include}")
        assert result["comparison"]["status"] == "match"
        policy = result["measurements"]["policy"]
        if include:
            assert result["status"] == "pass" and policy["status"] == "consistent"
        else:
            assert result["status"] == "incomplete" and policy["status"] == "changed"
            assert {change["setting"] for change in policy["changes"]} == {
                "execution.repeats", "execution.warmup", "cache.mode"}
