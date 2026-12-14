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
    ("review", ["--verify"], "praxic-review[verify]"),
])
def test_plan(component, flags, label, tmp_path, capsys):
    install.main(["install", "--dry-run", "--component", component, *flags,
                  "--venv", str(tmp_path / "new")])
    output = capsys.readouterr().out
    assert label in output and "pip check" in output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("component,flag", [("review", "--studio"), ("cache", "--agents"),
                                            ("review", "--dataframe"), ("resident", "--agents"),
                                            ("resident", "--dataframe"), ("resident", "--studio"),
                                            ("full", "--verify"), ("cache", "--verify"),
                                            ("resident", "--verify")])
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


def make_wheel(directory, module="praxic_review", version="2", metadata="", *,
               name=None, release=None, tag="py3-none-any", declared=None,
               payload="raise RuntimeError('must not import')\n"):
    path = directory / f"{module}-{version}-{tag}.whl"
    info = f"{module}-{version}.dist-info/"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{module}/__init__.py", payload)
        archive.writestr(info + "WHEEL",
                         f"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: {declared or tag}\n")
        archive.writestr(info + "METADATA",
                         f"Metadata-Version: 2.1\nName: {name or module}\nVersion: {release or version}\n{metadata}")
        archive.writestr(info + "RECORD", "".join(
            f"{item},,\n" for item in [*archive.namelist(), info + "RECORD"]
        ))
    return path


@pytest.fixture
def kit(tmp_path, monkeypatch, request):
    component = getattr(request, "param", "review")
    module = install.MODULES[component]
    folder = tmp_path / f"{component} kit"

    def fake_pip(python, command, *args, cwd=None):
        if command == "wheel":
            assert Path(args[-1]).name == ("source" if component == "full" else component)
            make_wheel(Path(args[args.index("--wheel-dir") + 1]), module, "1", payload="fixture = True\n")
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


def test_setup_review_verification_without_agents(window):
    app, wait = window
    app.root.geometry("818x600")
    app.mode.set("build-kit")
    app.edit()
    assert app.checks["verify"][0]["state"] == "disabled"
    app.rows["review"][1].invoke()
    app.checks["verify"][0].invoke()
    app.root.update()
    assert app.package.winfo_ismapped()
    assert app.package["text"] == "praxic-review[verify]"
    app.primary.invoke()
    wait()
    assert app.primary["text"] == "Build kit"
    assert "--verify" in app.command and "--agents" not in app.command
    assert "Evidence verification" in app.summary["text"]
    app.secondary.invoke()
    app.rows["full"][1].invoke()
    assert not app.extras["verify"].get()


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


def refresh_args(kit, wheel, output):
    return ["refresh", "--kit", str(kit), "--expect-manifest", install.digest(kit / "manifest.json"),
            "--wheel", str(wheel), "--output", str(output)]


def test_refresh_pinned_kit(kit, tmp_path, capsys, monkeypatch):
    manifest = kit / "manifest.json"
    data = install.verify(kit)
    data["extras"] = ["agents"]
    (kit / "install.py").write_text("raise AssertionError('old installer')\n")
    data["installer_sha256"] = install.digest(kit / "install.py")
    dep = make_wheel(kit / "wheelhouse", "helper", metadata=(
        'Provides-Extra: fast\nRequires-Dist: leaf>=1; extra == "fast"\n'))
    leaf = make_wheel(kit / "wheelhouse", "leaf")
    for path in (dep, leaf):
        data["wheels"][path.name] = install.digest(path)
    manifest.write_text(json.dumps(data))
    pin = install.digest(manifest)
    install.main(["verify", "--kit", str(kit)])
    assert pin in capsys.readouterr().out
    wheel = make_wheel(tmp_path, metadata=(
        'Provides-Extra: agents\nRequires-Dist: helper[fast]==2; extra == "agents"\n'
        'Requires-Dist: missing; python_version < "3"\n'))
    output = tmp_path / "new kit"
    args = refresh_args(kit, wheel, output)
    monkeypatch.setenv("PIP_REQUIREMENT", str(tmp_path / "missing"))
    install.main([*args, "--dry-run"])
    assert not output.exists()
    install.main(args)
    assert install.digest(output / "manifest.json") in capsys.readouterr().out
    result = install.verify(output)
    assert install.verify(kit, expected=pin) == data
    for key in ("component", "extras", "target"):
        assert result[key] == data[key]
    assert result["installer_sha256"] == install.digest(script)
    assert result["gui_sha256"] == install.digest(install.GUI)
    assert result["wheels"] == {p.name: install.digest(p) for p in (dep, leaf, wheel)}
    for path in (dep, leaf, wheel):
        assert not path.samefile(output / "wheelhouse" / path.name)
    with pytest.raises(SystemExit):
        install.main(args)
    assert install.verify(output) == result


@pytest.mark.parametrize("kwargs", [
    {"module": "praxic_cache"}, {"name": "other"}, {"release": "3"},
    {"tag": "py2-none-any"}, {"tag": "cp27-cp27-win32"}, {"declared": "py2-none-any"},
    {"metadata": "Name: praxic-review"}, {"metadata": "Requires-Dist: invalid<>2"},
    {"metadata": "Requires-Python: >=3\nRequires-Python: <3"},
    {"metadata": "Requires-Python: <3"}, {"metadata": "Requires-Dist: missing"},
])
def test_refresh_rejects_bad_wheels(kit, tmp_path, kwargs):
    output = tmp_path / "result"
    with pytest.raises(SystemExit, match="2"):
        install.main(refresh_args(kit, make_wheel(tmp_path, **kwargs), output))
    assert not output.exists()


@pytest.mark.parametrize("url", ["file:///missing", "https://example.invalid/helper.whl"])
def test_refresh_never_follows_direct_references(kit, tmp_path, url, capsys):
    wheel = make_wheel(tmp_path, metadata=f'Requires-Dist: helper @ {url} ; python_version < "3"\n')
    with pytest.raises(SystemExit, match="2"):
        install.main([*refresh_args(kit, wheel, tmp_path / "new"), "--dry-run"])
    assert "Direct references" in capsys.readouterr().err


@pytest.mark.parametrize("change", ["missing-extra", "conflict", "transitive", "unknown-extra", "swap"])
def test_refresh_dependency_checks(kit, tmp_path, change, monkeypatch):
    data = install.verify(kit)
    data["extras"] = ["agents"]
    dep = make_wheel(kit / "wheelhouse", "helper", metadata=(
        'Provides-Extra: fast\nRequires-Dist: missing; extra == "fast"\n'))
    data["wheels"][dep.name] = install.digest(dep)
    (kit / "manifest.json").write_text(json.dumps(data))
    requirement = {"conflict": "helper<2", "transitive": "helper[fast]",
                   "unknown-extra": "helper[other]"}.get(change, "helper")
    metadata = "" if change == "missing-extra" else "Provides-Extra: agents\n"
    wheel = make_wheel(tmp_path, metadata=metadata + f'Requires-Dist: {requirement}; extra == "agents"\n')
    output = tmp_path / "result"
    if change == "swap":
        verify = install.verify

        def swap(*args, **kwargs):
            result = verify(*args, **kwargs)
            make_wheel(dep.parent, "helper")
            return result

        monkeypatch.setattr(install, "verify", swap)
    with pytest.raises(SystemExit, match="2"):
        install.main(refresh_args(kit, wheel, output))
    assert not output.exists()


def test_refresh_requires_review_and_separate_destination(kit, tmp_path):
    output = tmp_path / "new"
    wheel = make_wheel(tmp_path)
    args = refresh_args(kit, wheel, output)
    for invalid in [args[:3] + args[5:], args[:-1] + [str(kit)], args[:-1] + [str(kit / "nested")]]:
        with pytest.raises(SystemExit):
            install.main(invalid)
    manifest = kit / "manifest.json"
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    with pytest.raises(SystemExit):
        install.main(args)
    assert not output.exists() and not (kit / "nested").exists()


@pytest.mark.parametrize("kit", ["full", "cache", "resident", "review"], indirect=True)
def test_refresh_same_filename_from_pre_gui_kit_without_installed_pip(kit, tmp_path):
    data = install.verify(kit)
    del data["gui_sha256"]
    (kit / install.GUI.name).unlink()
    (kit / "manifest.json").write_text(json.dumps(data))
    wheel = make_wheel(tmp_path, install.MODULES[data["component"]], "1")
    output = tmp_path / "new"
    args = refresh_args(kit, wheel, output)
    subprocess.run([sys.executable, "-I", "-S", str(script), *args], cwd=kit, check=True)
    assert install.verify(kit) == data
    assert install.verify(output)["wheels"] == {wheel.name: install.digest(wheel)}
    assert install.digest(wheel) != data["wheels"][wheel.name]


def test_refresh_can_pin_the_replacement_wheel_across_preview(kit, tmp_path):
    wheel = make_wheel(tmp_path)
    output = tmp_path / "new"
    args = [*refresh_args(kit, wheel, output), "--expect-wheel", install.digest(wheel)]
    install.main([*args, "--dry-run"])
    assert not output.exists()
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("added.txt", b"changed")
    with pytest.raises(SystemExit, match="2"):
        install.main(args)
    assert not output.exists()
    install.main([*args[:-1], install.digest(wheel)])
    assert install.verify(output)["wheels"][wheel.name] == install.digest(wheel)


def test_refresh_does_not_publish_a_partial_kit_on_rename_error(kit, tmp_path, monkeypatch):
    import os

    wheel = make_wheel(tmp_path)
    output = tmp_path / "new"

    def fail(source, destination):
        assert destination == output
        assert install.verify(source)["wheels"][wheel.name] == install.digest(wheel)
        raise OSError("interrupted publication")

    monkeypatch.setattr(Path, "rename" if os.name == "nt" else "replace", fail)
    with pytest.raises(OSError, match="interrupted publication"):
        install.refresh(kit, wheel, output, expected=install.digest(kit / "manifest.json"))
    assert not output.exists()


def test_refresh_rechecks_staged_wheel_before_publishing(kit, tmp_path, monkeypatch):
    wheel = make_wheel(tmp_path)
    output = tmp_path / "new"
    write = install.write_manifest

    def change(stage, *args):
        (stage / "wheelhouse" / wheel.name).write_bytes(b"changed")
        write(stage, *args)

    monkeypatch.setattr(install, "write_manifest", change)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        install.refresh(kit, wheel, output, expected=install.digest(kit / "manifest.json"))
    assert not output.exists()


@pytest.mark.parametrize("change", ["target", "duplicate", "bad-zip", "traversal", "symlink", "nested", "empty"])
def test_refresh_rejects_unsafe_inputs(kit, tmp_path, change):
    data = install.verify(kit)
    output = tmp_path / "result"
    wheel = make_wheel(tmp_path)
    if change == "target":
        data["target"]["abi"] = "other"
    elif change == "duplicate":
        other = make_wheel(kit / "wheelhouse", version="3")
        data["wheels"][other.name] = install.digest(other)
    elif change == "bad-zip":
        wheel.write_bytes(b"not a wheel")
    elif change == "traversal":
        with zipfile.ZipFile(wheel, "a") as archive:
            archive.writestr("../outside", "ignored")
    elif change == "symlink":
        real = wheel.rename(tmp_path / "target")
        wheel.symlink_to(real)
    elif change == "nested":
        alias = tmp_path / "alias"
        alias.symlink_to(kit, target_is_directory=True)
        output = alias / "new"
    elif change == "empty":
        output.mkdir()
    (kit / "manifest.json").write_text(json.dumps(data))
    with pytest.raises(SystemExit, match="2"):
        install.main(refresh_args(kit, wheel, output))
    if change == "empty":
        assert not list(output.iterdir())
    else:
        assert not output.exists()


def test_refresh_and_restore_review_verify_only(kit, tmp_path):
    data = install.verify(kit)
    data["extras"] = ["verify"]
    marker = tmp_path / "imported"
    dep = make_wheel(kit / "wheelhouse", "blake3", "1.1",
                     payload=f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
    data["wheels"][dep.name] = install.digest(dep)
    (kit / "manifest.json").write_text(json.dumps(data))
    wheel = make_wheel(tmp_path, payload="", metadata=(
        'Provides-Extra: verify\nRequires-Dist: blake3>=1,<2; extra == "verify"\n'
        'Provides-Extra: agents\nRequires-Dist: mcp; extra == "agents"\n'))
    output = tmp_path / "result"
    install.main(refresh_args(kit, wheel, output))
    assert not marker.exists()
    install.main(["restore", "--kit", str(output), "--venv", str(tmp_path / "venv")])
    assert marker.exists()


def test_user_install_links_once(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    install.main(["user", "--dry-run"])
    assert not list(tmp_path.iterdir())
    target = tmp_path / ".local/share/praxic/cli/bin"
    calls = []
    monkeypatch.setattr(install, "new_python", lambda path: path / "bin/python")
    monkeypatch.setattr(install, "pip", lambda *args: calls.append(args))
    install.main(["user"])
    assert (tmp_path / ".local/bin/praxic").readlink() == target / "praxic"
    assert calls == [(target / "python", "install", str(install.ROOT)), (target / "python", "check")]
    with pytest.raises(SystemExit):
        install.main(["user"])
