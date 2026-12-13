"""Install Praxic in a new virtual environment or prepare a portable wheel kit."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
import venv

SCRIPT = Path(__file__).resolve()
GUI = SCRIPT.with_name("_install_gui.py")
ROOT = SCRIPT.parent.parent
MODULES = {"full": "praxic", "cache": "praxic_cache", "review": "praxic_review", "resident": "praxic_resident"}
EXTRAS = {"agents": "mcp", "dataframe": "pandas", "studio": "PySide6.QtWidgets"}
SUPPORTED = {"full": set(EXTRAS), "cache": set(), "review": {"agents"}, "resident": set()}
WHEEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+!-]*\.whl")


def compatibility():
    return {
        "python": list(sys.version_info[:2]),
        "implementation": sys.implementation.name,
        "abi": sysconfig.get_config_var("SOABI"),
        "platform": sysconfig.get_platform(),
        "libc": list(platform.libc_ver()) if sys.platform == "linux" else None,
    }


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_destination(path):
    if path.is_symlink() or (path.exists() and (not path.is_dir() or any(path.iterdir()))):
        raise ValueError(f"Destination must be absent or an empty directory: {path}")


def new_python(path):
    check_destination(path)
    venv.EnvBuilder(with_pip=True).create(path)
    return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def pip(python, *args, cwd=None):
    # Ignore inherited install targets, indexes, requirements and pip configuration.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIP_")}
    env["PIP_CONFIG_FILE"] = os.devnull
    subprocess.run(
        [str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
         "--no-cache-dir", "--no-input", *args],
        cwd=cwd, env=env, check=True,
    )


def project(component):
    return ROOT if component == "full" else ROOT / "packages" / component


def selection(component, extras):
    if component not in SUPPORTED or not isinstance(extras, list):
        raise ValueError("Invalid component or extras")
    for name in extras:
        if name not in SUPPORTED[component]:
            raise ValueError(f"{component} does not support {name}")
    return MODULES[component].replace("_", "-") + extra_suffix(extras)


def extra_suffix(extras):
    return "[" + ",".join(extras) + "]" if extras else ""


def stage_project(work, component):
    # Keep setuptools output and generated component sources out of the checkout.
    root = work / "source"
    shutil.copytree(ROOT / "src" / "praxic", root / "src" / "praxic",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copyfile(ROOT / name, root / name)
    if component == "full":
        return root
    package = root / "packages" / component
    package.mkdir(parents=True)
    shutil.copyfile(ROOT / "packages/_component.py", package.parent / "_component.py")
    for name in ("pyproject.toml", "README.md", "api.py", "setup.py"):
        shutil.copyfile(project(component) / name, package / name)
    return package


def build(kit, component, extras):
    check_destination(kit)
    wheels = kit / "wheelhouse"
    wheels.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        python = new_python(work / "builder")
        pip(python, "wheel", "--no-deps", "--wheel-dir", str(work), str(stage_project(work, component)))
        wheel, = work.glob("*.whl")
        pip(python, "download", "--only-binary=:all:", "--dest", str(wheels),
            wheel.name + extra_suffix(extras), cwd=work)
    shutil.copyfile(SCRIPT, kit / "install.py")
    shutil.copyfile(GUI, kit / GUI.name)
    manifest = {
        "format": 1,
        "target": compatibility(),
        "component": component,
        "extras": extras,
        "installer_sha256": digest(kit / "install.py"),
        "gui_sha256": digest(kit / GUI.name),
        "wheels": {p.name: digest(p) for p in sorted(wheels.iterdir())},
    }
    (kit / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def verify(kit, *, expected=None):
    content = (kit / "manifest.json").read_bytes()
    if expected is not None and hashlib.sha256(content).hexdigest() != expected:
        raise ValueError("Offline kit manifest changed. Review the kit again.")
    data = json.loads(content.decode("utf-8"))
    if data["format"] != 1 or data["target"] != compatibility():
        raise ValueError("Incompatible kit format, Python ABI, platform or libc")
    selection(data["component"], data["extras"])
    if (kit / "install.py").is_symlink() or digest(kit / "install.py") != data["installer_sha256"]:
        raise ValueError("Installer SHA-256 mismatch")
    if "gui_sha256" in data and ((kit / GUI.name).is_symlink() or digest(kit / GUI.name) != data["gui_sha256"]):
        raise ValueError("Setup window SHA-256 mismatch")
    wheels = kit / "wheelhouse"
    hashes = data["wheels"]
    if (not isinstance(hashes, dict) or not hashes or wheels.is_symlink() or
            set(hashes) != {p.name for p in wheels.iterdir()}):
        raise ValueError("Empty, missing or unexpected wheelhouse contents")
    for name, expected in hashes.items():
        path = wheels / name
        if not WHEEL.fullmatch(name) or path.is_symlink() or not path.is_file():
            raise ValueError(f"Invalid wheel: {name}")
        if digest(path) != expected:
            raise ValueError(f"Wheel SHA-256 mismatch: {name}")
    if not any(name.startswith(MODULES[data["component"]] + "-") for name in hashes):
        raise ValueError("Missing selected Praxic wheel")
    return data


def restore(kit, data, destination):
    python = new_python(destination)
    with tempfile.TemporaryDirectory() as tmp:
        requirements = Path(tmp) / "wheels.txt"
        requirements.write_text("".join(
            f"./{name} --hash=sha256:{value}\n" for name, value in data["wheels"].items()
        ), encoding="ascii")
        pip(python, "install", "--no-index", "--no-deps", "--require-hashes",
            "-r", str(requirements), cwd=kit / "wheelhouse")
    pip(python, "check")
    modules = [MODULES[data["component"]], *(EXTRAS[name] for name in data["extras"])]
    subprocess.run([str(python), "-I", "-c", "import " + ", ".join(modules)], check=True)
    if data["component"] == "resident":
        print(f"Smoke test passed. Import praxic_resident with {python}")
    else:
        print(f"Smoke test passed. Commands are in {python.parent}")


def open_setup(kit):
    bundled = (SCRIPT.parent / "manifest.json").is_file()
    if bundled:
        manifest = json.loads((SCRIPT.parent / "manifest.json").read_text(encoding="utf-8"))
        if GUI.is_symlink() or manifest.get("gui_sha256") != digest(GUI):
            raise ValueError("Setup window SHA-256 mismatch")
        kit = kit or SCRIPT.parent
    try:
        ui = runpy.run_path(str(GUI))
    except ImportError as exc:
        raise ValueError("The setup window needs Python with Tk. Use install.py --help for terminal setup.") from exc
    ui["run"](SCRIPT, SUPPORTED, kit=kit, bundled=bundled)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    window = commands.add_parser("gui", help="open the graphical installer (requires Python with Tk)")
    window.add_argument("--kit", type=Path, help="start with an offline kit")
    for action, help_text in [
        ("install", "build online and install into a new venv"),
        ("build-kit", "prepare a kit online from this source tree"),
        ("verify", "check an offline kit"),
        ("restore", "verify and install a kit offline"),
    ]:
        cmd = commands.add_parser(action, help=help_text)
        cmd.add_argument("--dry-run", action="store_true", help="plan without writing or downloading")
        if action in ("install", "build-kit"):
            cmd.add_argument("--component", choices=MODULES, default="full")
            for name in EXTRAS:
                cmd.add_argument("--" + name, action="store_true")
        else:
            cmd.add_argument("--kit", type=Path, default=SCRIPT.parent)
            cmd.add_argument("--expect-manifest", help="require this SHA-256 of manifest.json")
        if action in ("install", "restore"):
            cmd.add_argument("--venv", type=Path, required=True)
        if action == "build-kit":
            cmd.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "gui":
            return open_setup(args.kit)
        if hasattr(args, "venv"):
            args.venv = args.venv.absolute()
            check_destination(args.venv)
        if args.action in ("install", "build-kit"):
            extras = [name for name in EXTRAS if getattr(args, name)]
            label = selection(args.component, extras)
            config = project(args.component) / "pyproject.toml"
            metadata = tomllib.loads(config.read_text(encoding="utf-8"))["project"]
            for name in extras:
                if name not in metadata.get("optional-dependencies", {}):
                    raise ValueError(f"This source does not provide {name}")
            print(f"Build {label} from {config.parent} in a temporary venv. "
                  "Download binary dependencies from PyPI and hash the kit.", flush=True)
            if args.action == "build-kit":
                output = args.output.absolute()
                check_destination(output)
                print(f"Write installer, wheelhouse and manifest to {output}")
                if not args.dry_run:
                    build(output, args.component, extras)
                    verify(output)
                return
        else:
            kit = args.kit.absolute()
            data = verify(kit, expected=args.expect_manifest)
            print(f"Verified {selection(data['component'], data['extras'])} in {kit}")
            if args.action == "verify":
                return
        print(f"Create {args.venv}, install verified wheels offline, run pip check "
              "and import the selected modules.", flush=True)
        if args.dry_run:
            return
        if args.action == "restore":
            restore(kit, data, args.venv)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                kit = Path(tmp)
                build(kit, args.component, extras)
                restore(kit, verify(kit), args.venv)
    except (OSError, ValueError, TypeError, KeyError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
