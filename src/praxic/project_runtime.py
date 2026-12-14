"""User-local bindings between trusted project roots and execution interpreters."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import venv
from importlib.metadata import distribution
from urllib.parse import unquote, urlparse

# Commands that execute project code and therefore belong in the project's runtime.
_PROJECT_COMMANDS = {"run", "plan", "workflow", "cluster", "slurm", "exec", "queue", "doctor"}


def register(sub):
    p = sub.add_parser("init", help="Bind a trusted project to an isolated runtime")
    p.add_argument("--python", type=Path, help="Reuse an existing interpreter with Praxic installed")
    p.add_argument("--replace", action="store_true", help="Replace the user-local binding only")


def _config_home():
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg and os.path.isabs(xdg):
        return Path(xdg)
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"])
    return Path.home() / ".config"


def _key(root):
    return os.path.normcase(str(Path(root).resolve()))


def binding(root):
    digest = hashlib.sha256(os.fsencode(_key(root))).hexdigest()
    return _config_home() / "praxic" / "runtimes" / f"{digest}.json"


def interpreter(root):
    """Return the interpreter bound to exactly this project root, or None."""
    path = binding(root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        python = Path(data["python"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Unreadable runtime binding {path}. Run praxic init --replace.") from exc
    if data.get("root", _key(root)) != _key(root):
        raise ValueError(f"Runtime binding {path} belongs to {data['root']}. Run praxic init --replace.")
    if not python.is_absolute() or not python.is_file():
        raise ValueError(f"Missing runtime {python}. Run praxic init --replace --python PATH.")
    return python


def _venv_python(target):
    return target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _source():
    dist = distribution("praxic")
    origin = json.loads(dist.read_text("direct_url.json") or "{}")
    if "vcs_info" in origin:
        return f"git+{origin['url']}@{origin['vcs_info']['commit_id']}"
    if "dir_info" in origin:
        source = Path(unquote(urlparse(origin["url"]).path))
        if (source / "pyproject.toml").is_file():
            return str(source)
        raise ValueError("Source checkout unavailable. Use init --python PATH.")
    return f"praxic=={dist.version}"


def _create(target):
    """Create a fresh .venv with Praxic installed; remove it again if anything fails."""
    python = _venv_python(target)
    source = _source()
    target.mkdir()
    try:
        venv.create(target, with_pip=True)
        subprocess.run([str(python), "-I", "-m", "pip", "install", source], check=True)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return python


def _write_binding(path, root, python):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"root": _key(root), "python": str(python)}, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def dispatch(args):
    from .config import new_config, save_config
    root = Path.cwd().resolve()
    path = binding(root)
    if path.exists() and not args.replace:
        raise ValueError("Project already initialized. Use --replace to change the binding.")
    # An explicit interpreter is trusted by the user; keep venv symlinks unresolved.
    python = args.python.absolute() if args.python else _venv_python(root / ".venv")
    try:
        if args.python:
            if not python.is_file():
                raise ValueError(f"No interpreter at {python}.")
        else:
            target = root / ".venv"
            if target.exists() or target.is_symlink():
                # Never execute an environment that arrived with the project files.
                raise ValueError(f"{target} already exists and was not created here. "
                                 f"Trust it explicitly with --python {_venv_python(target)}.")
            _create(target)
        subprocess.run([str(python), "-I", "-m", "praxic", "--version"], check=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        raise ValueError(f"Cannot initialize {python}. Check that it has Praxic installed.") from exc
    if not (root / "praxic.json").exists():
        save_config(root / "praxic.json", new_config("project"))
    _write_binding(path, root, python)
    print(f"{root} uses {python}")
    return 0


def _bound_root(start):
    """Find the nearest ancestor of start that has a runtime binding."""
    start = start.resolve()
    for root in (start, *start.parents):
        if binding(root).exists():
            return root
    return None


def launch():
    from .cli import main
    args = sys.argv[1:]
    if args and args[0] in _PROJECT_COMMANDS:
        try:
            root = _bound_root(Path.cwd())
            python = interpreter(root) if root else None
        except (ValueError, OSError) as exc:
            print(exc, file=sys.stderr)
            return 2
        if python and python != Path(sys.executable).absolute():
            command = [str(python), "-I", "-m", "praxic", *args]
            if os.name == "nt":
                # execv on Windows detaches the console and loses the exit status.
                return subprocess.call(command)
            os.execv(python, command)
    return main()
