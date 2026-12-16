"""Boundary checks for the standalone Cache, Resident and Review distributions.

Each component's module list is read from its setup.py, so adding a module there
is enough for these checks to cover it.
"""

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "packages"
SRC = ROOT / "src" / "praxic"
COMPONENTS = ("cache", "resident", "review")

# Relative imports that leave a component, with the reason the component never reaches them.
OUTSIDE = {
    ("cache", "modules", "linked"): "linked project definitions require full Praxic; standalone packs run in Cache",
    ("cache", "config_cli", "studio"): "only register(desktop=True) imports it; praxic-cache passes desktop=False",
}
# Review reads recorded data. It must not start processes or open the desktop editor.
NO_PROCESS_MODULES = {"subprocess", "multiprocessing", "pty", "concurrent.futures.process"}
NO_PROCESS_CALLS = re.compile(r"system|popen|fork|forkpty|posix_spawnp?|startfile|exec\w*|spawn\w*")


def load_component_tool(monkeypatch):
    # Leave no __pycache__ next to the build scripts.
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location("_component", PACKAGES / "_component.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def component(name):
    """Return the import package, staged modules and parsed pyproject.toml of a component."""
    tree = ast.parse((PACKAGES / name / "setup.py").read_text(encoding="utf-8"))
    calls = [node for node in ast.walk(tree)
             if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "prepare"]
    assert len(calls) == 1, f"{name}/setup.py must call prepare(package, modules) once"
    package, modules = (ast.literal_eval(arg) for arg in calls[0].args)
    project = tomllib.loads((PACKAGES / name / "pyproject.toml").read_text(encoding="utf-8"))
    return package, tuple(modules), project


def files(name):
    _, modules, _ = component(name)
    return {"__init__": PACKAGES / name / "api.py", **{module: SRC / f"{module}.py" for module in modules}}


def is_type_checking(test):
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def imports(path):
    """Yield the import statements that can run, skipping `if TYPE_CHECKING:` bodies."""
    def visit(node):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.If) and is_type_checking(child.test):
                for statement in child.orelse:
                    yield from visit_one(statement)
                continue
            yield from visit_one(child)

    def visit_one(node):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            yield node
        yield from visit(node)

    yield from visit(ast.parse(path.read_bytes(), str(path)))


def absolute_names(node):
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    return [node.module] if node.level == 0 else []


def import_name(requirement):
    return re.match(r"[A-Za-z0-9._-]+", requirement).group().lower().replace("-", "_")


def requirements(project):
    required = {import_name(item) for item in project.get("dependencies", [])}
    optional = {import_name(item) for extra in project.get("optional-dependencies", {}).values() for item in extra}
    return required, optional - required


@pytest.mark.parametrize("name", COMPONENTS)
def test_relative_imports_stay_inside_the_component(name):
    package, modules, _ = component(name)
    others = {"praxic"} | {component(other)[0] for other in COMPONENTS}
    problems, used = [], set()
    for module, path in files(name).items():
        assert path.is_file(), f"{name} lists missing module {module}"
        for node in imports(path):
            for target in absolute_names(node):
                if target.partition(".")[0] in others:
                    problems.append(f"{module} imports {target}; use a relative import")
            if not isinstance(node, ast.ImportFrom) or node.level == 0:
                continue
            if node.level > 1:
                problems.append(f"{module} imports above the package with level {node.level}")
                continue
            targets = [node.module.partition(".")[0]] if node.module else [alias.name for alias in node.names]
            for target in targets:
                if target in modules:
                    continue
                if (name, module, target) in OUTSIDE:
                    used.add((name, module, target))
                else:
                    problems.append(f"{module} imports .{target}, which {package} does not include")
    assert not problems, problems
    assert used == {key for key in OUTSIDE if key[0] == name}, "remove stale OUTSIDE entries"


@pytest.mark.parametrize("name", COMPONENTS)
def test_third_party_imports_are_declared(name):
    _, _, project = component(name)
    required, optional = requirements(project["project"])
    problems = []
    for module, path in files(name).items():
        for node in imports(path):
            for target in absolute_names(node):
                top = target.partition(".")[0]
                if top not in sys.stdlib_module_names and top != "__future__" and top not in required | optional:
                    problems.append(f"{module} imports {target}, which {name} does not declare")
    assert not problems, problems


def test_resident_needs_only_the_standard_library():
    _, _, project = component("resident")
    assert not project["project"].get("dependencies")
    assert not project["project"].get("optional-dependencies")
    assert not project["project"].get("scripts")


def test_review_cannot_run_programs_or_open_studio():
    _, modules, project = component("review")
    assert not project["project"].get("dependencies"), "Review must install without third-party packages"
    assert not [module for module in modules if "studio" in module.lower()]
    problems = []
    for module, path in files("review").items():
        for node in imports(path):
            targets = absolute_names(node)
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                targets += [f"{node.module}.{alias.name}" for alias in node.names]
            for target in targets:
                if any(target == banned or target.startswith(banned + ".") for banned in NO_PROCESS_MODULES):
                    problems.append(f"{module} imports {target}")
        for node in ast.walk(ast.parse(path.read_bytes())):
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os"
                    and NO_PROCESS_CALLS.fullmatch(node.attr)):
                problems.append(f"{module} uses os.{node.attr}")
            if isinstance(node, ast.ImportFrom) and node.module == "os" and any(
                    NO_PROCESS_CALLS.fullmatch(alias.name) for alias in node.names):
                problems.append(f"{module} imports a process function from os")
            if isinstance(node, (ast.Name, ast.Attribute)) and "ProcessPoolExecutor" in (
                    getattr(node, "id", None), getattr(node, "attr", None)):
                problems.append(f"{module} uses ProcessPoolExecutor")
    assert not problems, problems


def test_distributions_can_be_installed_and_removed_independently():
    full = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names, packages, scripts = [full["name"]], ["praxic"], list(full.get("scripts", {}))
    for name in COMPONENTS:
        package, modules, project = component(name)
        assert project["tool"]["setuptools"]["packages"] == [package]
        assert project["tool"]["setuptools"]["package-dir"] == {"": "_src"}
        names.append(project["project"]["name"])
        packages.append(package)
        for script, target in project["project"].get("scripts", {}).items():
            scripts.append(script)
            module, _, function = target.partition(":")
            assert module.partition(".")[0] == package and module.partition(".")[2] in modules, target
            assert function.isidentifier(), target
    for group in (names, packages, scripts):
        assert len(set(group)) == len(group), group


PROBE = r"""
import contextlib, importlib, io, json, sys

src, package, required, optional, modules, scripts = sys.argv[1], sys.argv[2], *map(json.loads, sys.argv[3:])
before = set(sys.modules)
allowed = set(sys.stdlib_module_names) | {package, *required}


class Block:
    def find_spec(self, name, path=None, target=None):
        top = name.partition(".")[0]
        if top not in allowed:
            raise ModuleNotFoundError(f"No module named {name!r}", name=top)


sys.meta_path.insert(0, Block())
sys.path.insert(0, src)
component = importlib.import_module(package)
if package == "praxic_cache":
    try:
        component.load_module("modules/local.module.json")
    except component.ModuleError as exc:
        assert "full Praxic" in str(exc)
    else:
        raise AssertionError("Cache unexpectedly loaded a project link")
for script, target in scripts.items():
    module, _, function = target.partition(":")
    main = getattr(importlib.import_module(module), function)
    sys.argv = [script, "--help"]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            main()
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise
    command = {"praxic-review": "review", "praxic-cache": "exec"}.get(script)
    if command:
        sys.argv = [script, command, "--json"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                main()
            except SystemExit as exc:
                assert exc.code == 2
            else:
                raise AssertionError("missing argument accepted")
        error = json.loads(out.getvalue())
        assert error["status"] == "error" and error["error"] and not err.getvalue()
needs = {}
for module in modules:
    try:
        importlib.import_module(f"{package}.{module}")
    except ModuleNotFoundError as exc:
        if exc.name.partition(".")[0] not in optional:
            raise
        needs[module] = exc.name
loaded = sorted(name for name in set(sys.modules) - before if name.partition(".")[0] not in allowed)
print(json.dumps({"needs": needs, "loaded": loaded}))
"""


@pytest.mark.parametrize("name", COMPONENTS)
def test_staged_component_imports_without_optional_dependencies(name, tmp_path, monkeypatch):
    package, modules, project = component(name)
    required, optional = requirements(project["project"])
    for dependency in required:
        pytest.importorskip(dependency)
    here = tmp_path / name
    here.mkdir()
    shutil.copyfile(PACKAGES / name / "api.py", here / "api.py")
    load_component_tool(monkeypatch)._stage(ROOT, here, package, modules)
    assert sorted(path.name for path in (here / "_src" / package).glob("*.py")) == sorted(
        ["__init__.py", *(f"{module}.py" for module in modules)])
    args = [here / "_src", package, *(json.dumps(sorted(value)) for value in (required, optional)),
            json.dumps(list(modules)), json.dumps(project["project"].get("scripts", {}))]
    result = subprocess.run([sys.executable, "-I", "-c", PROBE, *map(str, args)],
                            check=False, capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert not report["loaded"], report
    # A module may need an extra only when the component declares one.
    assert set(report["needs"].values()) <= optional


def fake_root(tmp_path, sources):
    root = tmp_path / "root"
    (root / "src" / "praxic").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    (root / "LICENSE").write_text("license\n", encoding="utf-8")
    for name, text in sources.items():
        (root / "src" / "praxic" / f"{name}.py").write_text(text, encoding="utf-8")
    here = tmp_path / "component"
    here.mkdir()
    (here / "api.py").write_text("from .a import A\n", encoding="utf-8")
    return root, here


def build_lib(here):
    """Copy the staged package the way setuptools' build_py does."""
    shutil.copytree(here / "_src" / "pkg", here / "build" / "lib" / "pkg", dirs_exist_ok=True)


def test_shorter_module_list_removes_only_generated_copies(tmp_path, monkeypatch):
    stage = load_component_tool(monkeypatch)._stage
    root, here = fake_root(tmp_path, {"a": "A = 1\n", "b": "B = 2\n"})
    stage(root, here, "pkg", ("a", "b"))
    build_lib(here)
    keep = {
        here / "_src" / "notes.txt": b"mine",
        here / "_src" / "pkg" / "data.json": b"{}",
        here / "_src" / "other" / "b.py": b"B = 2\n",
        here / "build" / "lib" / "other" / "b.py": b"B = 2\n",
    }
    for path, data in keep.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    # An older built copy of b is also recognized after its source changed.
    (root / "src" / "praxic" / "b.py").write_text("B = 3\n", encoding="utf-8")
    stage(root, here, "pkg", ("a", "b"))
    stage(root, here, "pkg", ("a",))
    for folder in (here / "_src" / "pkg", here / "build" / "lib" / "pkg"):
        assert not (folder / "b.py").exists()
    assert sorted(path.name for path in (here / "_src" / "pkg").glob("*.py")) == ["__init__.py", "a.py"]
    assert all(path.read_bytes() == data for path, data in keep.items())
    assert (here / "VERSION").read_text() == "1.2.3\n" and (here / "LICENSE").read_text() == "license\n"
    record = json.loads((here / "_src" / ".generated.json").read_text())
    assert set(record["pkg"]) == {"__init__.py", "a.py"}


@pytest.mark.parametrize("place", ["_src", "build/lib"])
def test_unknown_module_stops_the_build_and_is_kept(tmp_path, place, monkeypatch):
    stage = load_component_tool(monkeypatch)._stage
    root, here = fake_root(tmp_path, {"a": "A = 1\n", "b": "B = 2\n"})
    stage(root, here, "pkg", ("a", "b"))
    build_lib(here)
    edited = here / place / "pkg" / "b.py"
    edited.write_bytes(b"B = 'edited'\n")
    mine = here / place / "pkg" / "mine.py"
    mine.write_bytes(b"MINE = 1\n")
    before = {path: path.read_bytes() for path in here.rglob("*.py")}
    with pytest.raises(RuntimeError, match="left in place") as error:
        stage(root, here, "pkg", ("a",))
    assert str(edited) in str(error.value) and str(mine) in str(error.value)
    assert {path: path.read_bytes() for path in here.rglob("*.py")} == before
    # Once the user moves their files away the build proceeds and removes the generated copy.
    edited.unlink()
    mine.unlink()
    stage(root, here, "pkg", ("a",))
    assert not list(here.rglob("b.py"))


def test_linked_module_is_not_written_through(tmp_path, monkeypatch):
    stage = load_component_tool(monkeypatch)._stage
    root, here = fake_root(tmp_path, {"a": "A = 1\n"})
    stage(root, here, "pkg", ("a",))
    outside = tmp_path / "mine.py"
    outside.write_bytes(b"MINE = 1\n")
    (here / "_src" / "pkg" / "a.py").unlink()
    (here / "_src" / "pkg" / "a.py").symlink_to(outside)
    with pytest.raises(RuntimeError, match="left in place"):
        stage(root, here, "pkg", ("a",))
    assert outside.read_bytes() == b"MINE = 1\n"


@pytest.mark.parametrize("relative", ["_src", "_src/pkg", "build", "build/lib", "build/lib/pkg"])
def test_staging_refuses_linked_parent_before_writing(relative, tmp_path, monkeypatch):
    stage = load_component_tool(monkeypatch)._stage
    root, here = fake_root(tmp_path, {"a": "A = 1\n", "b": "B = 2\n"})
    stage(root, here, "pkg", ("a", "b"))
    build_lib(here)
    destination = here / relative
    external = destination.rename(tmp_path / "external")
    destination.symlink_to(external, target_is_directory=True)
    (root / "src/praxic/a.py").write_text("A = 10\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(RuntimeError, match="left in place"):
        stage(root, here, "pkg", ("a",))
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("relative", [
    "_src/.generated.json", "_src/pkg/a.py", "build/lib/pkg/a.py", "LICENSE", "VERSION",
])
def test_staging_never_overwrites_a_hard_link(relative, tmp_path, monkeypatch):
    stage = load_component_tool(monkeypatch)._stage
    root, here = fake_root(tmp_path, {"a": "A = 1\n"})
    stage(root, here, "pkg", ("a",))
    build_lib(here)
    external = tmp_path / "keep"
    external.hardlink_to(here / relative)
    external.write_text("unchanged")
    with pytest.raises(RuntimeError, match="left in place"):
        stage(root, here, "pkg", ("a",))
    assert external.read_text() == "unchanged"


def test_staging_does_not_claim_a_preexisting_temporary_filename(tmp_path, monkeypatch):
    stage = load_component_tool(monkeypatch)._stage
    root, here = fake_root(tmp_path, {"a": "A = 1\n"})
    path = here / "_src/.generated.json.tmp"
    path.parent.mkdir()
    path.write_text("unrelated")
    stage(root, here, "pkg", ("a",))
    assert path.read_text() == "unrelated"


@pytest.mark.parametrize("record", [None, "not json", "[]", '{"pkg": {"b.py": 7}}'])
def test_checkout_without_a_usable_record_recognizes_current_sources(tmp_path, record, monkeypatch):
    stage = load_component_tool(monkeypatch)._stage
    root, here = fake_root(tmp_path, {"a": "A = 1\n", "b": "B = 2\n"})
    stage(root, here, "pkg", ("a", "b"))
    build_lib(here)
    path = here / "_src" / ".generated.json"
    if record is None:
        path.unlink()
    else:
        path.write_text(record, encoding="utf-8")
    stage(root, here, "pkg", ("a",))
    assert not list(here.rglob("b.py"))


def test_wheel_after_shorter_module_list_holds_only_listed_modules(tmp_path):
    pytest.importorskip("setuptools")
    package, modules, _ = component("resident")
    extra = min(set(component("review")[1]) - set(modules))
    source = tmp_path / "source"
    shutil.copytree(SRC, source / "src" / "praxic", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "LICENSE"):
        shutil.copyfile(ROOT / name, source / name)
    here = source / "packages" / "resident"
    here.mkdir(parents=True)
    shutil.copyfile(PACKAGES / "_component.py", here.parent / "_component.py")
    for name in ("pyproject.toml", "README.md", "api.py", "setup.py"):
        shutil.copyfile(PACKAGES / "resident" / name, here / name)
    real = (here / "setup.py").read_bytes()

    def wheel(out):
        result = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
                                 "--no-index", "--disable-pip-version-check", "-q", "-w", str(out), str(here)],
                                check=False, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr[-3000:]
        built, = out.glob("*.whl")
        with zipfile.ZipFile(built) as wheel_file:
            assert not any("scratch" in name for name in wheel_file.namelist())
            assert wheel_file.read(f"{package}/resident.py") == (source / "src/praxic/resident.py").read_bytes()
            return sorted(name for name in wheel_file.namelist() if name.endswith(".py"))

    # Build once with an additional module, then with the real list.
    (here / "setup.py").write_text(
        "import sys\nfrom pathlib import Path\nfrom setuptools import setup\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parents[1]))\n"
        f"from _component import prepare\nprepare({package!r}, {(*modules, extra)!r})\nsetup()\n",
        encoding="utf-8")
    assert f"{package}/{extra}.py" in wheel(tmp_path / "first")
    (here / "setup.py").write_bytes(real)
    # A wheel build normally trusts mtimes and copies other files from build/lib too.
    previous = here / "build" / "lib" / package
    old = previous / "resident.py"
    assert old.is_file()
    os.utime(old, (2147483640, 2147483640))
    scratch = previous / "scratch.txt"
    scratch.write_text("unrelated")
    with (source / "src/praxic/resident.py").open("a") as stream:
        stream.write("\n# Revised source\n")
    expected = sorted(f"{package}/{name}.py" for name in ("__init__", *modules))
    assert wheel(tmp_path / "second") == expected
    assert scratch.read_text() == "unrelated"
