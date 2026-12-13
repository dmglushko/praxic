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


def test_gui_file_integrity_and_old_kits(kit):
    helper = kit / "_install_gui.py"
    assert helper.read_bytes() == install.GUI.read_bytes()
    helper.write_text("raise AssertionError('unexpected import')\n")
    with pytest.raises(ValueError, match="Setup window"):
        install.verify(kit)
    attempted = subprocess.run([sys.executable, "-I", str(kit / "install.py"), "gui"],
                               capture_output=True, text=True, timeout=5)
    assert attempted.returncode == 2 and "Setup window" in attempted.stderr
    helper.unlink()
    manifest = kit / "manifest.json"
    old = json.loads(manifest.read_text())
    del old["gui_sha256"]
    manifest.write_text(json.dumps(old))
    assert install.verify(kit) == old


def test_manifest_pin_detects_valid_replacement(kit, tmp_path):
    path = kit / "manifest.json"
    pin = install.digest(path)
    path.write_bytes(path.read_bytes() + b"\n")
    target = tmp_path / "after-preview"
    with pytest.raises(SystemExit, match="2"):
        install.main(["restore", "--kit", str(kit), "--venv", str(target), "--expect-manifest", pin])
    assert not target.exists()


@pytest.fixture
def window(tmp_path, monkeypatch):
    import os
    import runpy
    import time

    if os.environ.get("PRAXIC_TEST_INSTALLER_GUI") != "1":
        pytest.skip("run under a private display with PRAXIC_TEST_INSTALLER_GUI=1")
    import tkinter as tk

    monkeypatch.chdir(tmp_path)
    root = tk.Tk()
    ui = runpy.run_path(str(install.GUI))
    app = ui["Setup"](root, script, install.SUPPORTED)
    app.destination.set(str(tmp_path / "clean target"))

    def wait():
        end = time.monotonic() + 40
        while app.busy and time.monotonic() < end:
            root.update()
            time.sleep(0.01)
        assert not app.busy and app.primary["state"] == "normal"

    try:
        yield app, wait
    finally:
        if app.busy:
            wait()
        root.destroy()


def test_setup_selects_only_allowed_features(window, tmp_path):
    app, wait = window
    app.root.geometry("818x600")
    app.root.update()
    assert app.checks["studio"][0]["state"] == "normal"
    assert app.package["text"] == "praxic[studio]"
    assert all(widget.winfo_ismapped() for widget in (app.primary, app.secondary, app.package))
    app.rows["review"][1].invoke()
    app.checks["agents"][0].invoke()
    assert app.package["text"] == "praxic-review[agents]"
    assert app.checks["studio"][0]["state"] == "disabled"
    assert not app.extras["studio"].get()
    app.primary.invoke()
    wait()
    assert app.primary["text"] == "Install"
    assert "--agents" in app.command and "--studio" not in app.command
    assert not Path(app.destination.get()).exists()
    app.secondary.invoke()
    app.mode.set("build-kit")
    app.edit()
    app.rows["resident"][1].invoke()
    assert not any(v.get() for v in app.extras.values())
    app.primary.invoke()
    wait()
    assert app.primary["text"] == "Build kit" and "--output" in app.command
    assert not Path(app.destination.get()).exists()
    app.secondary.invoke()
    app.destination.set(str(tmp_path))
    (tmp_path / "sentinel").write_text("held")
    app.primary.invoke()
    wait()
    assert app.primary["text"] == "Close"
    assert (tmp_path / "sentinel").read_text() == "held"


@pytest.mark.parametrize("changed", [True, False])
def test_setup_restores_only_previewed_selection(kit, window, changed):
    app, wait = window
    app.mode.set("restore")
    app.kit.set(str(kit))
    app.edit()
    app.primary.invoke()
    assert app.busy
    app.close()
    wait()
    assert app.primary["text"] == "Install offline"
    assert app.selected == "review"
    target = Path(app.destination.get())
    assert not target.exists()
    if changed:
        manifest = kit / "manifest.json"
        manifest.write_bytes(manifest.read_bytes() + b"\n")
    app.primary.invoke()
    wait()
    log = app.log.get("1.0", "end")
    if changed:
        assert app.title["text"] == "Setup stopped"
        assert "manifest changed" in log
        assert not target.exists()
    else:
        assert app.title["text"] == "Praxic is installed", log
        assert "Smoke test passed" in log and "praxic-review" in log
        assert (target / "pyvenv.cfg").is_file()
