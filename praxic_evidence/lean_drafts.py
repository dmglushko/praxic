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
from .store import Error

# The parent chooses all paths. Only lengths and bytes cross the sandbox boundary.
# Keep diagnostics (including #eval output) off the binary stream.
_SAVE = (
    lean_project._COMPILE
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


def _run(command, env, deadline, *, stage):
    # Anonymous files make the sandbox's file-size limit apply before buffering.
    with (
        os.fdopen(os.memfd_create("draft-output"), "w+b", buffering=0) as out,
        os.fdopen(os.memfd_create("draft-messages"), "w+b", buffering=0) as err,
    ):
        result = subprocess.run(
            command,
            check=False,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            timeout=max(0, deadline - time.monotonic()),
        )
        for stream in (out, err):
            if os.fstat(stream.fileno()).st_size >= lean_sandbox.FILE_LIMIT:
                raise Error("lean_output_limit", "Lean draft output reached the sandbox limit")
            stream.seek(0)
        if result.returncode:
            err.seek(max(0, os.fstat(err.fileno()).st_size - 8192))
            detail = err.read()
            if stage != "build":
                detail += out.read(8192)
            text = detail.decode(errors="replace")
            failure = Error(
                "lean_import",
                lean_project._plain(text).strip() or f"Draft sandbox exited {result.returncode}",
            )
            failure.diagnostics = lean_project.diagnostics(text, stage=stage)
            raise failure
        return out.read(), err.read(lean_project._TEXT * 4 + 1).decode(errors="replace")


def _build(release, files, deadline):
    names = lean_project.modules(files)
    env = lean_project.environment(files)
    with tempfile.TemporaryDirectory(prefix="praxic-base-") as work:
        sandbox = lean_sandbox.command(release, Path(work), files)

        def run(*args, stage):
            return _run([*sandbox, "--", *args], env, deadline, stage=stage)[0]

        ordered = lean_project.build_order(names, run)
        paths = [
            name[:-5] + suffix
            for name in ordered.values()
            for suffix in (*lean_project._LIBRARY, ".ilean")
        ]
        for exe in ("/usr/bin/stat", "/usr/bin/cat"):
            sandbox.extend(["--ro-bind", exe, exe])
        output, _ = _run(
            [*sandbox, "--", "/bin/sh", "-ec", _SAVE, "build", *ordered.values(), "--", *paths],
            env,
            deadline,
            stage="build",
        )
        return _products(paths, output)


def _check(release, files, products, text, deadline):
    with tempfile.TemporaryDirectory(prefix="praxic-draft-") as work:
        sandbox = lean_sandbox.command(
            release, Path(work), {**files, **products, "Draft.lean": text.encode()}
        )
        status, output = _run(
            [*sandbox, "--", "/bin/sh", "-ec", _CHECK],
            lean_project.environment(files),
            deadline,
            stage="draft",
        )
        require(
            status in (b"0", b"1"),
            f"Lean draft compiler failed. {lean_project._clip(output)}",
            "lean_import",
        )
        return Report(compiled=status == b"0", output=lean_project._clip(output))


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
            if self._base != (release, files):
                self.reset()
                self._products = _build(release, files, deadline)
                self._base = (release, files)
            return [_check(release, files, self._products, text, deadline) for text in candidates]
        except subprocess.TimeoutExpired as exc:
            self.reset()
            raise Error(
                "lean_timeout", f"Lean drafts exceeded {lean_sandbox.TIMEOUT} seconds"
            ) from exc
        except OSError as exc:
            self.reset()
            raise Error("lean_unavailable", f"Cannot run Lean draft check. {exc}") from exc
        except Error:
            self.reset()
            raise
