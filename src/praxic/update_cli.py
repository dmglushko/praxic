"""Install the current main branch in a project environment."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import venv
from importlib.metadata import distribution
from pathlib import Path

_REPOSITORY = "https://github.com/dmglushko/praxic.git"


def register(subparsers):
    for name, help_text in (
        ("install", "Create a project environment with Praxic from GitHub main"),
        ("update", "Update this environment's Praxic from GitHub main"),
    ):
        parser = subparsers.add_parser(name, help=help_text, description=help_text)
        if name == "install":
            parser.add_argument("--venv", type=Path, default=Path(".venv"),
                                help="New environment directory (default: .venv)")
        for extra in ("studio", "agents", "dataframe", "all"):
            parser.add_argument("--" + extra, action="store_true", help=f"Include the {extra} extra")


def _origin():
    source = distribution("praxic").read_text("direct_url.json")
    return json.loads(source) if source else {}


def _update_python():
    if sys.prefix == sys.base_prefix:
        raise ValueError("Activate a virtual environment or use 'praxic install' to create one.")
    if _origin().get("dir_info", {}).get("editable"):
        raise ValueError("Praxic is editable. Update its source checkout with Git, "
                         "or use 'praxic install' for a separate environment.")
    return Path(sys.executable)


def dispatch(args):
    create = args.command == "install"
    if create:
        target = args.venv.absolute()
        if target.exists() or target.is_symlink():
            raise ValueError(f"{target} already exists. Activate it and run 'praxic update' "
                             "or choose a new directory with --venv.")
        python = target / "bin" / "python"
    else:
        python = _update_python()

    extras = [name for name in ("studio", "agents", "dataframe", "all") if getattr(args, name)]
    suffix = f"[{','.join(extras)}]" if extras else ""
    try:
        refs = subprocess.check_output(
            ["git", "ls-remote", "--exit-code", _REPOSITORY, "refs/heads/main"], text=True)
        revision = refs.split()[0]
        if not create and not extras and _origin().get("vcs_info", {}).get("commit_id") == revision:
            print(f"Praxic is already up to date at {revision}")
            return 0
        if create:
            venv.create(target, with_pip=True)
        pip = [str(python), "-m", "pip", "install"]
        requirement = f"praxic{suffix} @ git+{_REPOSITORY}@{revision}"
        subprocess.run([*pip, "--upgrade", requirement], check=True)
        # pip resolves dependencies but may skip a new commit with the same version.
        # Only force Praxic itself, leaving satisfied dependencies alone.
        if not create and _origin().get("vcs_info", {}).get("commit_id") != revision:
            subprocess.run([*pip, "--force-reinstall", "--no-deps", requirement], check=True)
    except subprocess.CalledProcessError as exc:
        return exc.returncode
    print(f"Installed Praxic main at {revision} in {python.parent.parent}")
    if create:
        print(f"Activate with: source {shlex.quote(str(target / 'bin/activate'))}")
    return 0
