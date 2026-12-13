"""Build standalone distributions from the same modules as the full wheel.

Setuptools must see a project-local source tree to make a portable sdist.
Only stage the explicit module list. The resulting sdist is self-contained.
"""

from pathlib import Path
import shutil
import tomllib


def prepare(package: str, modules: tuple[str, ...]) -> None:
    root = Path(__file__).resolve().parents[1]
    src = root / "src" / "praxic"
    version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    target = Path("_src") / package
    target.mkdir(parents=True, exist_ok=True)
    expected = {"__init__.py", *(f"{name}.py" for name in modules)}
    unexpected = [file for file in target.glob("*.py") if file.name not in expected]
    if unexpected:
        raise RuntimeError(f"Unexpected modules in the generated distribution: {unexpected}")
    for name in modules:
        shutil.copyfile(src / f"{name}.py", target / f"{name}.py")
    shutil.copyfile("api.py", target / "__init__.py")
    shutil.copyfile(root / "LICENSE", "LICENSE")
    Path("VERSION").write_text(version + "\n", encoding="utf-8")
