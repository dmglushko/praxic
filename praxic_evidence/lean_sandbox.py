"""The pinned Lean release and the sandbox every Lean run in Praxic uses."""

import os
import resource
import subprocess
import time
from pathlib import Path

from .store import Error

TIMEOUT = 90
FILE_LIMIT = 64 << 20
# Lean 4.37 maps about 10 GiB even for a small import of Lean.
ADDRESS_SPACE = 16 << 30
TOOLCHAIN = "leanprover/lean4:v4.37.0"
VERSION = (
    b"Lean (version 4.37.0, x86_64-unknown-linux-gnu, "
    b"commit 8ace68f13a4e75a6379035dc8cb6366221ca8c1d, Release)"
)
ENV = {
    "PATH": "/lean/bin:/usr/bin",
    "HOME": "/tmp/home",
    "LEAN_NUM_THREADS": "2",
    "LEAN_SYSROOT": "/lean",
}


def _base(toolchain):
    # Lake's own sandbox exposes the host root read-only and allows networking
    # during dependency resolution. Give it a minimal root and no network at all.
    if os.getuid() == 0 or os.geteuid() == 0:
        raise Error("lean_unavailable", "Lean runs require an unprivileged user")
    soft, _ = resource.getrlimit(resource.RLIMIT_AS)
    limit = ADDRESS_SPACE if soft == resource.RLIM_INFINITY else min(soft, ADDRESS_SPACE)
    command = [
        "/usr/bin/prlimit",
        "--core=0",
        f"--fsize={FILE_LIMIT}",
        f"--as={limit}",
        "--",
        "/usr/bin/bwrap",
        "--unshare-all",
        "--unshare-user",
        "--die-with-parent",
        "--new-session",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--size",
        str(512 << 20),
        "--tmpfs",
        "/tmp",
    ]
    for path in ("/home", "/root", "/run/user", "/var/tmp", "/tmp/home", "/tmp/project"):
        command.extend(["--dir", path])
    for path in (
        "/lib/x86_64-linux-gnu",
        "/lib64/ld-linux-x86-64.so.2",
        "/bin/sh",
        "/usr/bin/bwrap",
        "/usr/bin/which",
        "/usr/bin/git",
        "/usr/bin/env",
    ):
        command.extend(["--ro-bind", path, path])
    for name in ("bin", "lib"):
        command.extend(["--ro-bind", str(toolchain / name), f"/lean/{name}"])
    return command + ["--chdir", "/tmp/project"]


def command(toolchain, project, files):
    """Prepare a fresh project. Append any extra mounts, then -- and the command."""
    command = _base(toolchain)
    for name, data in files.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if not name.startswith(".lake/"):
            command.extend(["--ro-bind", str(path), f"/tmp/project/{name}"])
    if (project / ".lake").is_dir():
        command.extend(["--ro-bind", str(project / ".lake"), "/tmp/project/.lake"])
    return command


# Only the installed source and trusted release enter this build. Keep the last
# executable in this process, never in the evidence store or a shared disk cache.
_INSPECTOR = Path(__file__).with_name("Inspect.lean")
_COMPILE = """
lean -c Inspect.c Inspect.lean >&2
leanc -o inspect -leanshared Inspect.c -lleanshared -Wl,-rpath,/lean/lib/lean >&2
exec /usr/bin/cat inspect
"""
_compiled = None


def inspector(toolchain, deadline):
    """Build the verifier in isolation, with only the executable on stdout."""
    global _compiled
    source = _INSPECTOR.read_bytes()
    key = (toolchain, source)
    cached = _compiled
    if cached is not None and cached[0] == key:
        return cached[1]
    command = _base(toolchain)
    command.extend(["--ro-bind", str(toolchain / "include"), "/lean/include"])
    command.extend(["--ro-bind", "/usr/bin/cat", "/usr/bin/cat"])
    command.extend(["--perms", "0444", "--ro-bind-data", "0", "/tmp/project/Inspect.lean"])
    try:
        proc = subprocess.run(
            [*command, "--", "/bin/sh", "-ec", _COMPILE],
            check=False,
            input=source,
            env=ENV,
            capture_output=True,
            timeout=max(0, deadline - time.monotonic()),
        )
    except subprocess.TimeoutExpired as exc:
        # A partial executable is not diagnostic text.
        exc.output = None
        raise
    if proc.returncode or not proc.stdout.startswith(b"\x7fELF"):
        detail = proc.stderr.decode(errors="replace").strip()[-2048:]
        raise Error("lean_unavailable", f"Cannot build Praxic's Lean inspector. {detail}")
    _compiled = (key, proc.stdout)
    return proc.stdout
