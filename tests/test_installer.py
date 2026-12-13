"""Offline installer tests. Only the online wheel production step is simulated."""

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

script = Path(__file__).resolve().parents[1] / "tools" / "install.py"
spec = importlib.util.spec_from_file_location("install", script)
install = importlib.util.module_from_spec(spec)
spec.loader.exec_module(install)


@pytest.mark.parametrize(("component", "flags", "label"), [
    ("full", ["--agents", "--dataframe"], "praxic[agents,dataframe]"),
    ("cache", [], "praxic-cache"),
    ("resident", [], "praxic-resident"),
    ("review", ["--agents"], "praxic-review[agents]"),
])
def test_plan(component, flags, label, tmp_path, capsys):
    install.main(["install", "--dry-run", "--component", component, *flags,
                  "--venv", str(tmp_path / "new")])
    output = capsys.readouterr().out
    assert label in output and "pip check" in output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("component,flag", [("review", "--studio"), ("cache", "--agents"),
                                            ("review", "--dataframe"), ("resident", "--agents"),
                                            ("resident", "--dataframe"), ("resident", "--studio")])
def test_invalid_extra(component, flag, tmp_path):
    with pytest.raises(SystemExit, match="2"):
        install.main(["build-kit", "--component", component, flag, "--output", str(tmp_path)])
    assert not list(tmp_path.iterdir())


def test_existing_destination(tmp_path):
    marker = tmp_path / "keep"
    marker.write_text("unchanged")
    for command in (["install", "--venv"], ["build-kit", "--output"]):
        with pytest.raises(SystemExit, match="2"):
            install.main([*command, str(tmp_path)])
    assert marker.read_text() == "unchanged"


@pytest.fixture
def kit(tmp_path, monkeypatch, request):
    component = getattr(request, "param", "review")
    module = f"praxic_{component}"
    folder = tmp_path / f"{component} kit"

    def fake_pip(python, command, *args, cwd=None):
        if command == "wheel":
            assert Path(args[-1]).name == component
            wheel = Path(args[args.index("--wheel-dir") + 1]) / f"{module}-1-py3-none-any.whl"
            info = f"{module}-1.dist-info/"
            with zipfile.ZipFile(wheel, "w") as archive:
                archive.writestr(f"{module}/__init__.py", "fixture = True\n")
                archive.writestr(info + "WHEEL",
                                 "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
                archive.writestr(info + "METADATA",
                                 f"Metadata-Version: 2.1\nName: praxic-{component}\nVersion: 1\n")
                archive.writestr(info + "RECORD", "".join(
                    f"{name},,\n" for name in [*archive.namelist(), info + "RECORD"]
                ))
        else:
            assert command == "download" and "--only-binary=:all:" in args
            shutil.copyfile(cwd / args[-1], folder / "wheelhouse" / args[-1])

    with monkeypatch.context() as patch:
        patch.setattr(install, "pip", fake_pip)
        patch.setattr(install, "new_python", lambda path: path)
        install.main(["build-kit", "--component", component, "--output", str(folder)])
    return folder


@pytest.mark.parametrize("kit", ["review", "resident"], indirect=True)
def test_portable_restore(kit, tmp_path, monkeypatch):
    manifest = (kit / "manifest.json").read_text()
    assert str(install.ROOT) not in manifest and str(tmp_path) not in manifest
    target = tmp_path / "new env"
    monkeypatch.setenv("PIP_TARGET", str(tmp_path / "wrong"))
    command = [sys.executable, "-I", str(kit / "install.py"), "restore", "--venv", str(target)]
    subprocess.run([*command, "--dry-run"], cwd=tmp_path, check=True)
    assert not target.exists()
    result = subprocess.run(command, cwd=tmp_path, check=True, text=True, capture_output=True)
    assert "Smoke test passed" in result.stdout
    assert not (tmp_path / "wrong").exists()


@pytest.mark.parametrize("change", ["installer", "wheel", "missing", "extra", "python", "platform"])
def test_verify_before_creation(kit, tmp_path, change):
    wheel, = (kit / "wheelhouse").iterdir()
    if change == "installer":
        (kit / "install.py").write_text("changed")
    elif change == "wheel":
        wheel.write_bytes(b"changed")
    elif change == "missing":
        wheel.unlink()
    elif change == "extra":
        (wheel.parent / "other.whl").touch()
    else:
        path = kit / "manifest.json"
        data = json.loads(path.read_text())
        data["target"][change] = "incompatible"
        path.write_text(json.dumps(data))
    target = tmp_path / "new"
    with pytest.raises(SystemExit, match="2"):
        install.main(["restore", "--kit", str(kit), "--venv", str(target)])
    assert not target.exists()
