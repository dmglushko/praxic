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
EXTRAS = {"agents": "mcp", "dataframe": "pandas", "studio": "PySide6.QtWidgets", "verify": "blake3"}
SUPPORTED = {"full": {"agents", "dataframe", "studio"}, "cache": set(),
             "review": {"agents", "verify"}, "resident": set()}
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
    write_manifest(kit, component, extras, {p.name: digest(p) for p in sorted(wheels.iterdir())})


def write_manifest(kit, component, extras, hashes):
    shutil.copyfile(SCRIPT, kit / "install.py")
    shutil.copyfile(GUI, kit / GUI.name)
    manifest = {
        "format": 1,
        "target": compatibility(),
        "component": component,
        "extras": extras,
        "installer_sha256": digest(SCRIPT),
        "gui_sha256": digest(GUI),
        "wheels": hashes,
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


def wheel_metadata(path, supported, module):
    """Read the archive without extracting it or adding it to the import path."""
    from email.parser import Parser
    from zipfile import ZipFile
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.specifiers import SpecifierSet
    from pip._vendor.packaging.tags import parse_tag
    from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename
    from pip._vendor.packaging.version import Version

    name, version, _, tags = parse_wheel_filename(path.name)
    with ZipFile(path) as wheel:
        files = wheel.namelist()
        roots = {item.partition("/")[0] for item in files}
        infos = [root for root in roots if root.endswith(".dist-info")]
        if len(infos) != 1 or len(files) != len(set(files)):
            raise ValueError(f"Ambiguous wheel contents: {path.name}")
        if any(item.startswith("/") or "\\" in item or ".." in item.split("/") for item in files):
            raise ValueError(f"Invalid archive path: {path.name}")
        info = infos[0]
        dist, release = info.removesuffix(".dist-info").rsplit("-", 1)
        if canonicalize_name(dist) != name or Version(release) != version:
            raise ValueError(f"Unexpected dist-info directory: {info}")
        metadata = Parser().parsestr(wheel.read(info + "/METADATA").decode("utf-8"), headersonly=True)
        headers = Parser().parsestr(wheel.read(info + "/WHEEL").decode("utf-8"), headersonly=True)
        wheel.getinfo(info + "/RECORD")
        if (metadata.defects or headers.defects or
                any(len(metadata.get_all(key, [])) != 1 for key in ("Name", "Version", "Metadata-Version")) or
                canonicalize_name(metadata["Name"]) != name or Version(metadata["Version"]) != version or
                len(headers.get_all("Wheel-Version", [])) != 1 or
                not re.fullmatch(r"1\.[0-9]+", headers["Wheel-Version"])):
            raise ValueError(f"Invalid or mismatched wheel metadata: {path.name}")
        python = metadata.get_all("Requires-Python", [])
        if len(python) > 1 or (python and not SpecifierSet(python[0]).contains(
                platform.python_version(), prereleases=True)):
            raise ValueError(f"Incompatible Requires-Python: {path.name}")
        declared = {tag for value in headers.get_all("Tag", []) for tag in parse_tag(value)}
        if not supported.intersection(tags, declared) or (module and declared != tags):
            raise ValueError(f"Incompatible wheel tags: {path.name}")
        if module and (module + "/__init__.py" not in files or wheel.testzip()):
            raise ValueError(f"Invalid Praxic payload: {path.name}")

    provides = {canonicalize_name(e) for e in metadata.get_all("Provides-Extra", [])}
    requires = [Requirement(r) for r in metadata.get_all("Requires-Dist", [])]
    if any(r.url for r in requires):
        raise ValueError(f"Direct references are unsupported offline: {path.name}")
    return name, version, provides, requires


def check_wheels(replacement, component, *extras):
    # This process runs with -I -S. Only Python's own pip wheel supplies
    # packaging, even when pip is absent or the kit contains packaging itself.
    import ensurepip
    from importlib.resources import files

    filename = f"pip-{ensurepip.version()}-py3-none-any.whl"
    directory = sysconfig.get_config_var("WHEEL_PKG_DIR")
    archive = Path(directory) / filename if directory else None
    if not archive or not archive.is_file():
        archive = files("ensurepip") / "_bundled" / filename
    if not archive.is_file():
        raise ValueError("Refresh requires Python with a bundled pip wheel")
    sys.path.insert(0, str(archive))
    from pip._vendor.packaging.tags import sys_tags
    from pip._vendor.packaging.utils import canonicalize_name

    supported = set(sys_tags())
    packages = {}
    root = selection(component, [])
    for path in Path("wheelhouse").iterdir():
        module = MODULES[component] if path.name == replacement else None
        name, version, provides, requires = wheel_metadata(path, supported, module)
        if name in packages:
            raise ValueError(f"Multiple wheels for {name}")
        if (name == root) != (path.name == replacement):
            raise ValueError(f"Expected a single {root} replacement: {path.name}")
        packages[name] = version, provides, requires

    # Restore installs every wheel. With exactly one candidate per project,
    # resolution reduces to checking every edge, including transitive extras.
    pending = [(name, "") for name in packages] + [(root, e) for e in extras]
    seen = set()
    while pending:
        name, extra = pending.pop()
        if (name, extra) in seen:
            continue
        seen.add((name, extra))
        _, provides, requires = packages[name]
        if extra and extra not in provides:
            raise ValueError(f"{name} does not provide {extra}")
        for req in requires:
            if req.marker and not req.marker.evaluate({"extra": extra}):
                continue
            dependency = canonicalize_name(req.name)
            if dependency not in packages or not req.specifier.contains(packages[dependency][0], prereleases=True):
                raise ValueError(f"Unsatisfied offline requirement for {name}: {req}")
            pending.extend((dependency, canonicalize_name(e)) for e in req.extras)


def refresh(kit, wheel, output, *, expected, expected_wheel=None, dry_run=False):
    if not expected:
        raise ValueError("A reviewed manifest SHA-256 is required")
    data = verify(kit, expected=expected)
    component, extras = data["component"], data["extras"]
    previous = [name for name in data["wheels"] if name.startswith(MODULES[component] + "-")]
    if len(previous) != 1:
        raise ValueError(f"Expected exactly one {component} wheel in the source kit")
    old = previous[0]
    if not WHEEL.fullmatch(wheel.name) or wheel.is_symlink() or not wheel.is_file():
        raise ValueError(f"Expected a local wheel file: {wheel}")
    if not output.name or output.name == ".." or output.exists() or output.is_symlink():
        raise ValueError(f"Refresh requires a new directory: {output}")
    output = output.parent.resolve(strict=True) / output.name
    if output.is_relative_to(kit.resolve()):
        raise ValueError("Refresh output must be outside the source kit")
    hashes = dict(data["wheels"])
    del hashes[old]
    if wheel.name in hashes:
        raise ValueError("Replacement conflicts with a dependency")
    hashes[wheel.name] = digest(wheel)
    if expected_wheel is not None and hashes[wheel.name] != expected_wheel:
        raise ValueError("Replacement wheel changed. Review the new wheel before refreshing.")
    print(f"Verified {selection(component, extras)} manifest SHA-256 {expected}")
    print(f"Replace {old} with {wheel.name} SHA-256 {hashes[wheel.name]} in {output}")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp)
        wheels = stage / "wheelhouse"
        wheels.mkdir()
        for name, pin in hashes.items():
            source = wheel if name == wheel.name else kit / "wheelhouse" / name
            target = wheels / name
            with source.open("rb") as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            if digest(target) != pin:
                raise ValueError(f"Wheel changed during refresh: {name}")
        validation = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c",
             "import runpy, sys; sys.tracebacklimit = 0; runpy.run_path(sys.argv[1])['check_wheels'](*sys.argv[2:])",
             str(SCRIPT), wheel.name, component, *extras],
            cwd=stage, stderr=subprocess.PIPE, text=True, errors="replace",
        )
        if validation.returncode:
            raise ValueError(f"Offline wheel check failed: {validation.stderr.strip() or validation.returncode}")
        write_manifest(stage, component, extras, hashes)
        verify(stage)
        if dry_run:
            return
        # Publish one verified tree. On Windows rename already refuses an existing
        # directory. POSIX needs an exclusive reservation for an empty name.
        if os.name == "nt":
            stage.rename(output)
        else:
            output.mkdir(mode=0o700)
            try:
                stage.replace(output)
            except OSError:
                output.rmdir()
                raise
        print(f"New manifest SHA-256 {digest(output / 'manifest.json')}")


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


def install_user(dry_run):
    """Expose just the launcher on PATH. The tool environment remains private."""
    target = Path.home() / ".local/share/praxic/cli"
    command = Path.home() / ".local/bin/praxic"
    if command.exists() or command.is_symlink():
        raise ValueError(f"{command} already exists. Use praxic update for an installed CLI.")
    check_destination(target)
    print(f"Install {ROOT} into {target} and link {command}")
    if dry_run:
        return
    python = new_python(target)
    pip(python, "install", str(ROOT))
    pip(python, "check")
    command.parent.mkdir(parents=True, exist_ok=True)
    command.symlink_to(python.parent / "praxic")
    if str(command.parent) not in os.get_exec_path():
        print(f"Add {command.parent} to PATH to use praxic from any directory.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    user = commands.add_parser("user", help="install the CLI and web Studio once for this Linux or WSL user")
    user.add_argument("--dry-run", action="store_true", help="show the destination without writing")
    window = commands.add_parser("gui", help="open the graphical installer (requires Python with Tk)")
    window.add_argument("--kit", type=Path, help="start with an offline kit")
    for action, help_text in [
        ("install", "build online and install into a new venv"),
        ("build-kit", "prepare a kit online from this source tree"),
        ("refresh", "replace the Praxic wheel in a new offline kit"),
        ("verify", "check an offline kit"),
        ("restore", "verify and install a kit offline"),
    ]:
        cmd = commands.add_parser(action, help=help_text)
        preview = "validate in private scratch space only" if action == "refresh" else "plan without writing or downloading"
        cmd.add_argument("--dry-run", action="store_true", help=preview)
        if action in ("install", "build-kit"):
            cmd.add_argument("--component", choices=MODULES, default="full")
            for name in EXTRAS:
                description = "verify BLAKE3 evidence (Review only)" if name == "verify" else None
                cmd.add_argument("--" + name, action="store_true", help=description)
        else:
            cmd.add_argument("--kit", type=Path, default=SCRIPT.parent, required=action == "refresh")
            cmd.add_argument("--expect-manifest", required=action == "refresh", help="require this SHA-256 of manifest.json")
        if action in ("install", "restore"):
            cmd.add_argument("--venv", type=Path, required=True)
        if action == "refresh":
            cmd.add_argument("--wheel", type=Path, required=True)
            cmd.add_argument("--expect-wheel", metavar="SHA256", help="Require the reviewed replacement wheel digest")
        if action in ("build-kit", "refresh"):
            cmd.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "user":
            return install_user(args.dry_run)
        if args.action == "gui":
            return open_setup(args.kit)
        if args.action == "refresh":
            return refresh(args.kit, args.wheel, args.output, expected=args.expect_manifest,
                           expected_wheel=args.expect_wheel, dry_run=args.dry_run)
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
            pin = args.expect_manifest if args.expect_manifest is not None else digest(kit / "manifest.json")
            data = verify(kit, expected=pin)
            print(f"Verified {selection(data['component'], data['extras'])} in {kit}")
            if args.action == "verify":
                print(f"Manifest SHA-256 {pin}")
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
