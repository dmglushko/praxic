"""Build standalone distributions from the same modules as the full wheel.

Setuptools must see a project-local source tree to make a portable sdist.
Only stage the explicit module list. The resulting sdist is self-contained.

Each run records the SHA-256 of every module it writes in ``_src/.generated.json``.
A module dropped from the list is removed from ``_src`` and from setuptools'
``build/lib`` only while its bytes still match a recorded copy, so a shorter
list neither blocks the next build nor leaves the old module in the wheel.
Any other unexpected module stops the build and is left in place.
"""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tomllib

RECORD = ".generated.json"


def prepare(package: str, modules: tuple[str, ...]) -> None:
    root = Path(__file__).resolve().parents[1]
    _stage(root, Path.cwd(), package, modules)


def _digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def _stage(root: Path, here: Path, package: str, modules: tuple[str, ...]) -> None:
    src = root / "src" / "praxic"
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if not package.isidentifier() or len(set(modules)) != len(modules) or "__init__" in modules:
        raise ValueError(f"Invalid component module list for {package}")
    sources = {"__init__.py": (here / "api.py").read_bytes()}
    for name in modules:
        if not name.isidentifier():
            raise ValueError(f"Invalid module name: {name!r}")
        sources[f"{name}.py"] = (src / f"{name}.py").read_bytes()

    target = here / "_src" / package
    built = here / "build" / "lib" / package
    record_path = here / "_src" / RECORD
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
        known = {name: set(hashes) for name, hashes in record.get(package, {}).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        # A missing or unreadable record falls back to comparing with the current sources.
        record, known = {}, {}

    def generated(path: Path) -> bool:
        if path.is_symlink() or not path.is_file():
            return False
        digest = _digest(path.read_bytes())
        # Checkouts staged before the record existed hold verbatim copies of src.
        current = src / path.name
        return digest in known.get(path.name, ()) or (
            path.name != "__init__.py" and current.is_file() and digest == _digest(current.read_bytes())
        )

    # Decide everything before changing anything, so an unknown file stops the build cleanly.
    stale, foreign = [], [target] if target.is_symlink() else []
    for folder in (target, built):
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in sorted(folder.glob("*.py")):
            if path.name not in sources:
                (stale if generated(path) else foreign).append(path)
            elif folder == target and (path.is_symlink() or not path.is_file()):
                # Writing the module would go through the link or fail on a directory.
                foreign.append(path)
    if foreign:
        listed = ", ".join(str(path) for path in foreign)
        raise RuntimeError(
            f"Unexpected files in the staged {package} package: {listed}. "
            "They are not copies this script generated, so they were left in place. "
            "Move them elsewhere and build again."
        )

    # Record new hashes before writing, so every file this script wrote is recognizable later.
    for name, data in sources.items():
        known.setdefault(name, set()).add(_digest(data))
    _save(record_path, record, package, known)
    target.mkdir(parents=True, exist_ok=True)
    for name, data in sources.items():
        (target / name).write_bytes(data)
    for path in stale:
        path.unlink()
    # Keep only the generated copies still on disk: the new module and any older one in build/lib.
    present: dict[str, set[str]] = {}
    for folder in (target, built):
        for path in folder.glob("*.py") if folder.is_dir() else ():
            if path.is_file() and not path.is_symlink():
                digest = _digest(path.read_bytes())
                if digest in known.get(path.name, ()):
                    present.setdefault(path.name, set()).add(digest)
    _save(record_path, record, package, present)

    shutil.copyfile(root / "LICENSE", here / "LICENSE")
    (here / "VERSION").write_text(version + "\n", encoding="utf-8")


def _save(path: Path, record: dict, package: str, known: dict[str, set[str]]) -> None:
    record[package] = {name: sorted(hashes) for name, hashes in sorted(known.items())}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)
