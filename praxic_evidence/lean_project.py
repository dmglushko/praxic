"""Build an ordinary Lean source tree and inspect its checked declarations.

Only explicit import and replay call Lean. Both start from the captured bytes
in a fresh copy of the same offline sandbox used by the term comparator.
"""

import os
import subprocess
import tempfile
import time
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from . import comparator
from .records import require
from .store import Error, canonical, parse

PROTOCOL = "lean-project/v1"
_INSPECTOR = Path(__file__).with_name("Inspect.lean")
_CONFIG = {"lean-toolchain", "lakefile.toml", "lakefile.lean", "lake-manifest.json"}
_LIBRARY = (".olean", ".olean.server", ".olean.private", ".ir")


def sources(path):
    """Rebuild the project's own modules. Freeze already-built Lake dependencies separately."""
    path = Path(path)
    if path.is_file():
        require(path.suffix == ".lean", "Select a .lean file or a Lean module root")
        return {path.name: path.read_bytes()}
    require(path.is_dir(), f"Missing Lean source directory {path}")
    files = {}
    for folder, dirs, names in os.walk(path):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            file = Path(folder) / name
            relative = str(file.relative_to(path))
            if file.suffix == ".lean" or relative in _CONFIG:
                require(file.is_file() and not file.is_symlink(), f"Expected a source file: {file}")
                files[relative] = file.read_bytes()
    for lib in path.glob(".lake/packages/*/.lake/build/lib/lean"):
        for file in lib.rglob("*"):
            if file.name.endswith(_LIBRARY) and file.is_file():
                require(file.resolve() == file.absolute(), f"Unexpected library symlink: {file}")
                files[str(file.relative_to(path))] = file.read_bytes()
    return files


def _library_root(path):
    parts = path.parts
    require(
        len(parts) >= 8
        and parts[:2] == (".lake", "packages")
        and parts[3:7] == (".lake", "build", "lib", "lean")
        and ".." not in parts
        and ":" not in str(path)
        and path.name.endswith(_LIBRARY),
        f"Invalid Lean library path {path}",
    )
    return str(Path(*parts[:7]))


def modules(files):
    """Validate paths again on replay before writing anything from a transferred study."""
    result = {}
    for name in sorted(files):
        if name in _CONFIG:
            continue
        path = Path(name)
        if name.startswith(".lake/"):
            _library_root(path)
            continue
        require(
            str(path) == name
            and not path.is_absolute()
            and path.suffix == ".lean"
            and all(
                not part.startswith((".", "-")) and "." not in part
                for part in path.with_suffix("").parts
            ),
            f"Invalid Lean module path {name!r}",
        )
        result[".".join(path.with_suffix("").parts)] = name
    require(result, "No Lean modules found")
    return result


def _order(names, headers):
    """Ask Lean's import parser which files to build first."""
    graph = TopologicalSorter()
    for module, entry in zip(names, headers["imports"], strict=True):
        require(not entry["errors"], "\n".join(entry["errors"]), "lean_import")
        deps = [i["module"] for i in entry["result"]["imports"]]
        graph.add(module, *(d for d in deps if d in names))
    try:
        return list(graph.static_order())
    except CycleError as exc:
        raise Error("lean_import", f"Cyclic module imports: {exc.args[1]}") from exc


def _report(output, names):
    """Keep editor references apart from what the kernel actually used."""
    declarations = output["declarations"]
    for row in declarations.values():
        if row["module"] in names:
            row["file"] = names[row["module"]]
            row["source_uses"] = []
    for index in output["index"].values():
        refs = index["references"]
        for symbol, locations in zip(refs[::2], refs[1::2], strict=True):
            if symbol[0] != 0:  # local variable
                continue
            for use in locations["usages"]:
                if len(use) == 5 and "source_uses" in declarations.get(use[4], {}):
                    declarations[use[4]]["source_uses"].append(symbol[2])
    for row in declarations.values():
        if "source_uses" in row:
            row["source_uses"] = sorted(set(row["source_uses"]))
    return declarations


# File and module names are positional arguments, never shell source. Keep
# project diagnostics (including #eval output) off the inspector's JSON stream.
_BUILD = """
while [ "$1" != -- ]; do
    lean -o "${1%.lean}.olean" -i "${1%.lean}.ilean" "$1" >&2
    shift
done
shift
leanchecker --silent "$@" >&2
exec lean --run .inspector/Inspect.lean "$@"
"""


def inspect(files, toolchain, *, goals=(), timeout=comparator.TIMEOUT):
    names = modules(files)
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="praxic-import-") as directory:
        project = Path(directory)
        try:
            roots = {_library_root(Path(p)) for p in files if p.startswith(".lake/")}
            sandbox = comparator._sandbox(
                Path(toolchain).resolve(strict=True),
                project,
                {
                    **files,
                    ".inspector/Inspect.lean": _INSPECTOR.read_bytes(),
                    ".inspector/goals.json": canonical(sorted(goals)),
                },
            )

            def run(*args):
                proc = subprocess.run(
                    [*sandbox, *args],
                    check=False,
                    cwd=project,
                    stdin=subprocess.DEVNULL,
                    env={
                        **comparator._ENV,
                        "LEAN_PATH": ":".join(["/lean/lib/lean", ".", *sorted(roots)]),
                    },
                    capture_output=True,
                    timeout=max(0, deadline - time.monotonic()),
                )
                if proc.returncode:
                    message = (proc.stderr + proc.stdout).decode(errors="replace").strip()
                    raise Error("lean_import", message[-8192:] or f"Lean exited {proc.returncode}")
                return proc.stdout

            require(
                run("lean", "--version").strip() == comparator._VERSION,
                f"Expected {comparator.TOOLCHAIN}",
                "lean_version",
            )
            order = _order(names, parse(run("lean", "--deps-json", *names.values())))
            output = run(
                "/bin/sh", "-ec", _BUILD, "build", *(names[m] for m in order), "--", *order
            )
            return _report(parse(output), names)
        except subprocess.TimeoutExpired as exc:
            raise Error("lean_timeout", f"Lean project exceeded {timeout} seconds") from exc
        except OSError as exc:
            raise Error("lean_unavailable", f"Cannot start Lean project check. {exc}") from exc
