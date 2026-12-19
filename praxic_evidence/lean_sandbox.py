"""The pinned Lean release and the sandbox every Lean run in Praxic uses."""

import os

from .store import Error

TIMEOUT = 90
TOOLCHAIN = "leanprover/lean4:v4.37.0"
VERSION = (
    b"Lean (version 4.37.0, x86_64-unknown-linux-gnu, "
    b"commit 8ace68f13a4e75a6379035dc8cb6366221ca8c1d, Release)"
)
ENV = {
    "PATH": "/lean/bin:/usr/bin",
    "HOME": "/tmp/home",
    "LEAN_NUM_THREADS": "2",
}


def command(toolchain, project, files):
    """A bwrap prefix that runs the release in ``toolchain`` over ``files`` written to ``project``."""
    # Lake's own sandbox exposes the host root read-only and allows networking
    # during dependency resolution. Give it a minimal root and no network at all.
    if os.getuid() == 0 or os.geteuid() == 0:
        raise Error("lean_unavailable", "Lean runs require an unprivileged user")
    command = [
        "/usr/bin/prlimit",
        "--core=0",
        "--fsize=67108864",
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
    for name, data in files.items():
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if not name.startswith(".lake/"):
            command.extend(["--ro-bind", str(path), f"/tmp/project/{name}"])
    if (project / ".lake").is_dir():
        command.extend(["--ro-bind", str(project / ".lake"), "/tmp/project/.lake"])
    return command + ["--chdir", "/tmp/project", "--"]
