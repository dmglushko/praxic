"""Disposable compiler feedback. Import and replay never consume these products."""

import io
import os
import subprocess
import tempfile
import time
from pathlib import Path

from . import lean_project, lean_sandbox
from .assessment import Report
from .records import nonempty, require
from .store import Error, digest

# The parent chooses all paths. Only lengths and bytes cross the sandbox boundary.
# Keep diagnostics (including #eval output) off the binary stream.
_SAVE = (
    lean_project.COMPILE_MODULES
    + r"""
for file in "$@"; do
    if [ -L "$file" ]; then exit 1
    elif [ -f "$file" ]; then
        /usr/bin/stat -c %s -- "$file"
        /usr/bin/cat -- "$file"
    elif [ -e "$file" ]; then exit 1
    else printf '%s\n' -
    fi
done
"""
)
# A nonzero sandbox exit is operational. Only Lean's ordinary exit 1 is a bad draft.
_CHECK = """
status=0
lean Draft.lean >&2 || status=$?
printf '%s' "$status"
"""


def _products(paths, data):
    stream = io.BytesIO(data)
    products = {}
    for path in paths:
        size = stream.readline(12)
        if size == b"-\n" and not path.endswith((".olean", ".ilean")):
            continue
        require(
            size.endswith(b"\n")
            and size[:-1].isdigit()
            and 0 < int(size) < lean_sandbox.FILE_LIMIT,
            f"Missing or invalid draft build product {path}",
            "lean_import",
        )
        blob = stream.read(int(size))
        require(len(blob) == int(size), f"Truncated {path}", "lean_import")
        products[path] = blob
    require(not stream.read(1), "Unexpected draft build output", "lean_import")
    return products


def _run(command, files, deadline, *, stage):
    # Anonymous files make the sandbox's file-size limit apply before buffering.
    with (
        os.fdopen(os.memfd_create("draft-output"), "w+b", buffering=0) as out,
        os.fdopen(os.memfd_create("draft-messages"), "w+b", buffering=0) as err,
    ):
        try:
            result = subprocess.run(
                command,
                check=False,
                env=lean_project.environment(files),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                timeout=max(0, deadline - time.monotonic()),
            )
        except subprocess.TimeoutExpired as exc:
            # stdout can contain a partial binary build. Only stderr carries diagnostics.
            err.seek(0)
            raise lean_project.timeout_failure(
                f"Lean drafts exceeded {lean_sandbox.TIMEOUT} seconds",
                err.read(lean_sandbox.FILE_LIMIT),
                files,
                stage,
            ) from exc
        for stream, name in ((out, "stdout"), (err, "stderr")):
            if os.fstat(stream.fileno()).st_size >= lean_sandbox.FILE_LIMIT:
                raise Error("lean_output_limit", f"Lean {stage} {name} reached the sandbox limit")
            stream.seek(0)
        if result.returncode:
            detail = err.read()
            if stage in ("toolchain", "imports"):
                detail += out.read()
            raise lean_project.compiler_failure(
                detail.decode(errors="replace"), files, stage, result.returncode
            )
        return out.read(), err.read(lean_project.MESSAGE_LIMIT * 4 + 1).decode(errors="replace")


def _build(release, files, deadline):
    names = lean_project.modules(files)
    with tempfile.TemporaryDirectory(prefix="praxic-base-") as work:
        sandbox = lean_sandbox.command(release, Path(work), files)

        def run(*args, stage):
            return _run([*sandbox, "--", *args], files, deadline, stage=stage)[0]

        ordered = lean_project.build_order(names, run)
        paths = [
            name[:-5] + suffix
            for name in ordered.values()
            for suffix in (*lean_project.LIBRARY_SUFFIXES, ".ilean")
        ]
        for exe in ("/usr/bin/stat", "/usr/bin/cat"):
            sandbox.extend(["--ro-bind", exe, exe])
        output, _ = _run(
            [*sandbox, "--", "/bin/sh", "-ec", _SAVE, "build", *ordered.values(), "--", *paths],
            files,
            deadline,
            stage="build",
        )
        return _products(paths, output)


def _check(release, files, products, text, deadline):
    with tempfile.TemporaryDirectory(prefix="praxic-draft-") as work:
        sources = {**files, "Draft.lean": text.encode()}
        sandbox = lean_sandbox.command(release, Path(work), {**sources, **products})
        status, output = _run(
            [*sandbox, "--", "/bin/sh", "-ec", _CHECK], sources, deadline, stage="draft"
        )
        if status not in (b"0", b"1"):
            code = int(status) if len(status) <= 3 and status.isdigit() else "unknown"
            raise Error(
                "lean_import",
                f"Lean draft compiler exited {code}. {lean_project.clip(output)}".rstrip(),
            )
        return Report(compiled=status == b"0", output=lean_project.clip(output))


class DraftSession:
    """Single-owner, process-local scratch build for a fixed trusted release."""

    def __init__(self, directory, *, toolchain):
        self._directory = Path(directory).absolute()
        self._toolchain = Path(toolchain).absolute()
        self._closed = False
        self.reset()

    def __enter__(self):
        require(not self._closed, "Draft session is closed")
        return self

    def __exit__(self, *exc):
        self.close()

    def reset(self):
        """Forget compiled modules. The next check rebuilds from disk."""
        self._base = self._products = None

    def close(self):
        self.reset()
        self._closed = True

    def check(self, candidate):
        """Check one complete Draft.lean source. Feedback is never proof acceptance."""
        return self.check_drafts([candidate])[0]

    def check_drafts(self, candidates):
        """Check alternatives against one snapshot within one timeout."""
        require(not self._closed, "Draft session is closed")
        require(
            isinstance(candidates, (list, tuple)) and candidates and all(map(nonempty, candidates)),
            "Supply a nonempty list of Lean module texts",
        )
        deadline = time.monotonic() + lean_sandbox.TIMEOUT
        try:
            release = self._toolchain.resolve(strict=True)
            files = lean_project.sources(self._directory)
            require("Draft.lean" not in files, "Draft.lean already exists in the base project")
            # Keep only content digests between turns, especially for large Lake libraries.
            key = (release, {name: digest(data) for name, data in files.items()})
            if self._base != key:
                self.reset()
                self._products = _build(release, files, deadline)
                self._base = key
            return [_check(release, files, self._products, text, deadline) for text in candidates]
        except OSError as exc:
            self.reset()
            raise lean_project.unavailable(f"Cannot run Lean draft check. {exc}") from exc
        except Error:
            self.reset()
            raise
