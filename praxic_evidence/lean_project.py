"""Build an ordinary Lean source tree and inspect its checked declarations.

Import and replay always start from the captured bytes in a fresh sandbox.
Drafts use a separate sandbox for compiler feedback only.
"""

import os
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from . import lean_sandbox
from .records import nonempty, require
from .store import Error, canonical, parse

PROTOCOL = "lean-project/v1"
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
        if entry["errors"]:
            failure = Error("lean_import", "\n".join(entry["errors"]))
            failure.diagnostics = _summary(
                "imports",
                [
                    {
                        "file": names[module],
                        "severity": "error",
                        "kind": "import_error",
                        "message": _clip(text),
                    }
                    for text in entry["errors"]
                ],
            )
            raise failure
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
_COMPILE = """
while [ "$1" != -- ]; do
    printf '%s%s\\n' "praxic-stage: lean " "$1" >&2
    lean -o "${1%.lean}.olean" -i "${1%.lean}.ilean" "$1" >&2
    shift
done
shift
"""
_BUILD = (
    _COMPILE
    + """
printf '%s\\n' "praxic-stage: kernel" >&2
/inspect --check "$@" >&2
printf '%s\\n' "praxic-stage: inspect" >&2
exec /inspect "$@"
"""
)

# Diagnostics describe what Lean reported. A failed tactic, an unsolved goal or
# a timeout never refutes a proposition, so every summary says so explicitly.
_STAGE = "praxic-stage: "
_LIMIT = 200
_TEXT = 4096
_MESSAGE = re.compile(
    r"(?P<file>[^\n:]+\.lean):(?P<line>\d+):(?P<column>\d+): "
    r"(?P<severity>error|warning|info)(?:\((?P<name>[^)\n]*)\))?: ?(?P<text>.*)"
)
_DECIDE = re.compile(
    r"Tactic `decide` proved that the proposition\s*\n(?P<goal>.*)\nis false", re.DOTALL
)
_TACTIC = re.compile(
    r"(?:Tactic `[^`]+` failed|tactic '[^']+' failed|omega could not prove|"
    r"linarith failed|simp made no progress|The rfl tactic failed)"
)
_HEADER = re.compile(
    r"\s*(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|noncomputable|partial|unsafe|public)\s+)*"
    r"(?:theorem|lemma|def|abbrev|axiom|instance|example|opaque|structure|inductive|class)"
    r"(?:\s+(?P<name>[^\s:(\[{]+))?"
)


def _clip(text):
    return text if len(text) <= _TEXT else text[:_TEXT] + " …"


def _kind(severity, name, text):
    if severity != "error":
        return "sorry" if "declaration uses `sorry`" in text else severity
    if _DECIDE.search(text):
        return "decide_reported_false"
    if text.startswith("unsolved goals"):
        return "unsolved_goals"
    if _TACTIC.match(text):
        return "tactic_failed"
    if text.startswith(("unexpected ", "unknown tactic")):
        return "syntax_error"
    return "elaboration_error"


def _goal(kind, text):
    if kind == "decide_reported_false":
        return _DECIDE.search(text)["goal"].strip()
    if kind == "unsolved_goals":
        return text.split("\n", 1)[1].strip() if "\n" in text else None
    if "⊢" in text:
        blocks = [b for b in text.split("\n\n") if "⊢" in b]
        return blocks[-1].strip()
    return None


def _near(files, name, line):
    """The nearest declaration header above a message, read from the source text only."""
    data = files.get(name) if files else None
    if data is None:
        return None
    lines = data.decode(errors="replace").splitlines()[:line]
    for text in reversed(lines):
        match = _HEADER.match(text)
        if match:
            return match["name"] or "example"
    return None


def _summary(stage, messages, output=()):
    errors = [m for m in messages if m["severity"] == "error"]
    if errors:
        outcome = errors[0]["kind"]
    else:
        outcome = {"kernel": "kernel_rejected", "inspect": "inspection_failed"}.get(
            stage, "lean_failed"
        )
    result = {
        "stage": stage,
        "outcome": outcome,
        "verdict_on_target": "none",
        "messages": messages[:_LIMIT],
    }
    if len(messages) > _LIMIT:
        result["omitted_messages"] = len(messages) - _LIMIT
    output = [line for line in output if line.strip()]
    if output:
        result["output"] = _clip("\n".join(output[-40:]))
    return result


def diagnostics(text, files=None, stage=None):
    """Structure Lean's text messages. Keep unparsed lines from other tools separately."""
    file, messages, output, current = None, [], [], None
    for line in text.splitlines():
        if line.startswith(_STAGE):
            stage, _, file = line[len(_STAGE) :].partition(" ")
            current = None
            continue
        match = _MESSAGE.fullmatch(line)
        if match and stage not in ("kernel", "inspect"):
            current = match.groupdict()
            current["text"] = [current["text"]]
            messages.append(current)
        elif current is not None:
            current["text"].append(line)
        else:
            output.append(line)
    rows = []
    for m in messages:
        body = "\n".join(m["text"]).rstrip()
        kind = _kind(m["severity"], m["name"], body)
        row = {
            "file": m["file"],
            "line": int(m["line"]),
            "column": int(m["column"]),
            "severity": m["severity"],
            "kind": kind,
            "message": _clip(body),
        }
        if m["name"]:
            row["name"] = m["name"]
        goal = _goal(kind, body)
        if goal:
            row["goal"] = _clip(goal)
        near = _near(files, m["file"], row["line"])
        if near:
            row["near_declaration"] = near
        rows.append(row)
    result = _summary(stage or "lean", rows, output)
    if stage == "lean" and file:
        result["file"] = file
    return result


def _plain(text):
    return "\n".join(line for line in text.splitlines() if not line.startswith(_STAGE))


def require_toolchain(toolchain):
    """Check the release and build the helper before prove records an export."""
    deadline = time.monotonic() + lean_sandbox.TIMEOUT
    with tempfile.TemporaryDirectory(prefix="praxic-lean-") as directory:
        try:
            toolchain = Path(toolchain).resolve(strict=True)
            sandbox = lean_sandbox.command(toolchain, Path(directory), {})
            proc = subprocess.run(
                [*sandbox, "--", "lean", "--version"],
                check=False,
                cwd=directory,
                stdin=subprocess.DEVNULL,
                env=lean_sandbox.ENV,
                capture_output=True,
                timeout=max(0, deadline - time.monotonic()),
            )
            if proc.returncode:
                detail = proc.stderr.decode(errors="replace").strip()[:1024]
                message = f"Lean sandbox exited with {proc.returncode}. {detail}"
                raise Error("lean_unavailable", message)
            if proc.stdout.strip() != lean_sandbox.VERSION:
                raise Error("lean_version", f"Expected {lean_sandbox.TOOLCHAIN}")
            lean_sandbox.inspector(toolchain, deadline)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Error("lean_unavailable", f"Cannot start Lean. {exc}") from exc


@contextmanager
def _workspace(files, toolchain, timeout, extra):
    """Prepare a fresh sandbox and ask the pinned compiler for local build order."""
    names = modules(files)
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix="praxic-import-") as directory:
        project = Path(directory)
        try:
            roots = {_library_root(Path(p)) for p in files if p.startswith(".lake/")}
            toolchain = Path(toolchain).resolve(strict=True)
            sandbox = lean_sandbox.command(toolchain, project, {**files, **extra})

            def run(*args, stage=None, inspector=b""):
                mount = ["--perms", "0555", "--ro-bind-data", "0", "/inspect"] if inspector else []
                proc = subprocess.run(
                    [*sandbox, *mount, "--", *args],
                    check=False,
                    cwd=project,
                    input=inspector,
                    env={
                        **lean_sandbox.ENV,
                        "LEAN_PATH": ":".join(["/lean/lib/lean", ".", *sorted(roots)]),
                    },
                    capture_output=True,
                    timeout=max(0, deadline - time.monotonic()),
                )
                if proc.returncode:
                    text = (proc.stderr + proc.stdout).decode(errors="replace")
                    message = _plain(text).strip()
                    failure = Error(
                        "lean_import", message[-8192:] or f"Lean exited {proc.returncode}"
                    )
                    failure.diagnostics = diagnostics(text, files, stage)
                    raise failure
                return proc.stdout

            if run("lean", "--version", stage="toolchain").strip() != lean_sandbox.VERSION:
                failure = Error("lean_version", f"Expected {lean_sandbox.TOOLCHAIN}")
                failure.diagnostics = {**_summary("toolchain", []), "outcome": "toolchain"}
                raise failure
            headers = run("lean", "--deps-json", *names.values(), stage="imports")
            order = _order(names, parse(headers))
            yield run, {m: names[m] for m in order}, toolchain, deadline
        except subprocess.TimeoutExpired as exc:
            failure = Error("lean_timeout", f"Lean project exceeded {timeout} seconds")
            partial = (exc.stderr or b"") + (exc.stdout or b"")
            failure.diagnostics = {
                **diagnostics(partial.decode(errors="replace"), files),
                "outcome": "timeout",
            }
            raise failure from exc
        except OSError as exc:
            failure = Error("lean_unavailable", f"Cannot start Lean project check. {exc}")
            failure.diagnostics = {**_summary("toolchain", []), "outcome": "toolchain"}
            raise failure from exc


def inspect(files, toolchain, *, goals=(), timeout=lean_sandbox.TIMEOUT):
    extra = {".inspector/goals.json": canonical(sorted(goals))}
    with _workspace(files, toolchain, timeout, extra) as (run, names, release, deadline):
        try:
            inspector = lean_sandbox.inspector(release, deadline)
        except Error as failure:
            failure.diagnostics = {**_summary("toolchain", []), "outcome": "toolchain"}
            raise
        output = run(
            "/bin/sh", "-ec", _BUILD, "build", *names.values(), "--", *names, inspector=inspector
        )
        return _report(parse(output), names)


# Each candidate is a new Lean process. Only the base modules produce build
# artifacts. NUL separates compiler output from exit codes, even for #eval
# output without a trailing newline. Reject ambiguous output for the whole batch.
_DRAFTS = (
    _COMPILE
    + r"""
for draft in "$@"; do
    status=0
    lean --stdin Draft.lean < "$draft" 2>&1 || status=$?
    printf '\000%s\000' "$status"
done
"""
)


def check_drafts(directory, candidates, *, toolchain):
    """Compile alternatives for a new Draft.lean against one disposable build.

    Supply a sequence of complete module texts. Results are compiler feedback
    only, in input order. Import the chosen source separately for verification.
    """
    require(
        isinstance(candidates, (list, tuple)) and candidates and all(map(nonempty, candidates)),
        "Supply a nonempty list of Lean module texts",
    )
    files = sources(directory)
    require("Draft.lean" not in files, "Draft.lean already exists in the base project")
    extra = {f".drafts/{i}": text.encode() for i, text in enumerate(candidates)}
    with _workspace(files, toolchain, lean_sandbox.TIMEOUT, extra) as (run, names, _, _):
        output = run("/bin/sh", "-ec", _DRAFTS, "drafts", *names.values(), "--", *extra)
    parts = output.split(b"\0")
    require(
        len(parts) == 2 * len(candidates) + 1
        and not parts[-1]
        and all(code in (b"0", b"1") for code in parts[1::2]),
        "Unexpected Lean draft output",
        "lean_import",
    )
    return [
        {"compiled": code == b"0", "output": _clip(text.decode(errors="replace"))}
        for text, code in zip(parts[:-1:2], parts[1::2], strict=True)
    ]
