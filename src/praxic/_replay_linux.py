"""Execute a declared experiment in a fresh Linux namespace with a private cache."""

from __future__ import annotations

import hashlib
import importlib.metadata
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import blake3

from ._replay_package import _copy_file

# Set limits after entering the namespace, before importing any experiment code.
# Using a fresh interpreter avoids preexec_fn in multithreaded callers.
_LAUNCH = """
import os, resource, sys
memory, size, cores = map(int, sys.argv[1:4])
for key, limit in ((resource.RLIMIT_AS, memory), (resource.RLIMIT_FSIZE, size), (resource.RLIMIT_CORE, 0)):
    current = resource.getrlimit(key)[1]
    if current != resource.RLIM_INFINITY:
        limit = min(current, limit)
    resource.setrlimit(key, (limit, limit))
os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[:cores])
os.execv(sys.executable, [sys.executable, *sys.argv[4:]])
"""


def limits(timeout_s: float, memory_mb: int, scratch_mb: int, cores: int) -> dict[str, Any]:
    if type(timeout_s) not in (int, float) or not 0 < timeout_s < math.inf:
        raise ValueError("timeout_s must be positive and finite")
    for name, value in (("memory_mb", memory_mb), ("scratch_mb", scratch_mb), ("cores", cores)):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    if not sys.platform.startswith("linux") or not hasattr(os, "sched_getaffinity"):
        raise RuntimeError("Isolated replay requires Linux with Bubblewrap and user namespaces")
    if cores > len(os.sched_getaffinity(0)):
        raise ValueError("Requested more cores than are available to this process")
    return {"timeout_s": timeout_s, "memory_mb": memory_mb, "scratch_mb": scratch_mb, "cores": cores}


def _command(work: Path, files: Path, script: str, bounds: dict[str, Any]) -> list[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("Install Bubblewrap (bwrap) on Linux to execute a replay")
    # Use the caller's base Python, with a private venv that contains only the two
    # packages needed here. Never expose the user's venv or the project checkout.
    python = Path(sys.executable).resolve()
    base = Path(sys.base_prefix).resolve()
    args = [
        str(Path(bwrap).absolute()), "--die-with-parent", "--new-session",
        "--unshare-all", "--unshare-user", "--disable-userns", "--cap-drop", "ALL",
        "--hostname", "praxic-replay", "--proc", "/proc", "--dev", "/dev",
        "--ro-bind", "/usr/bin", "/usr/bin", "--symlink", "usr/bin", "/bin",
        "--ro-bind", "/usr/lib", "/usr/lib", "--ro-bind-try", "/usr/lib64", "/usr/lib64",
        "--ro-bind", "/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64",
    ]
    if python.parent == Path("/usr/bin"):
        executable = str(python)
    else:
        executable = "/opt/python/bin/python"
        args += ["--ro-bind", str(python), executable, "--ro-bind", str(base / "lib"), "/opt/python/lib"]
    config = work / "pyvenv.cfg"
    config.write_text(f"home = {Path(executable).parent}\ninclude-system-site-packages = false\n")
    env = {
        "PATH": "/runtime/bin:/usr/bin:/bin", "PYTHONPATH": "/runtime/packages",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
        "HOME": "/scratch", "TMPDIR": "/scratch", "LANG": "C.UTF-8", "TZ": "UTC",
        "PRAXIC_CACHE_DIR": "/scratch/cache", "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "MALLOC_ARENA_MAX": "2",
    }
    if executable.startswith("/opt/python/"):
        # Some relocatable interpreters rely on an absolute loader path for
        # libpython. Only the read-only library directory exists in this namespace.
        env["LD_LIBRARY_PATH"] = "/opt/python/lib"
    scratch_size = str(bounds["scratch_mb"] * 1024**2)
    args += [
        "--ro-bind", str(config), "/runtime/pyvenv.cfg",
        "--dir", "/runtime/bin", "--symlink", executable, "/runtime/bin/python",
        "--symlink", "python", "/runtime/bin/python3",
        "--ro-bind", str(work / "praxic"), "/runtime/packages/praxic",
        "--ro-bind", str(Path(blake3.__file__).resolve().parent), "/runtime/packages/blake3",
        "--size", scratch_size, "--tmpfs", "/scratch", "--symlink", "scratch", "/tmp",
        "--ro-bind", str(files), "/project", "--chdir", "/project",
        "--bind", str(work / "result"), "/result", "--clearenv",
    ]
    for key, value in env.items():
        args += ["--setenv", key, value]
    return [
        *args, "--", "/runtime/bin/python", "-I", "-S", "-c", _LAUNCH,
        str(bounds["memory_mb"] * 1024**2), scratch_size, str(bounds["cores"]),
        "/project/" + script, "--out", "/result/run", "--bundle", "stages",
        "--cores", str(bounds["cores"]), "--json",
    ]


def _runtime(work: Path) -> dict[str, str | None]:
    """Fingerprint exactly the Praxic sources made available to this replay."""
    package = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for path in sorted(package.rglob("*.py")):
        name = path.relative_to(package).as_posix()
        hashed, _ = _copy_file(package, name, work / "praxic" / name, executable=False)
        digest.update(name.encode("utf-8") + b"\0" + bytes.fromhex(hashed))
    try:
        version = importlib.metadata.version("praxic")
    except importlib.metadata.PackageNotFoundError:
        version = None
    return {"praxic": version, "praxic_source_sha256": digest.hexdigest()}


def execute(work: Path, files: Path, script: str, bounds: dict[str, Any]) -> dict[str, Any]:
    """Only the disposable result directory is writable on the host."""
    (work / "result").mkdir()
    runtime = _runtime(work)
    command = _command(work, files, script, bounds)
    started = time.monotonic()
    timed_out = False
    with (work / "stdout.log").open("xb") as out, (work / "stderr.log").open("xb") as err:
        with subprocess.Popen(command, env={}, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                              start_new_session=True) as proc:
            try:
                proc.wait(timeout=bounds["timeout_s"])
            except BaseException as exc:
                # The namespace reaper also terminates descendants with their own process groups.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
                if not isinstance(exc, subprocess.TimeoutExpired):
                    raise
                timed_out = True
    return {
        "isolation": "bubblewrap", "limits": bounds, "returncode": proc.returncode,
        "timed_out": timed_out, "elapsed_s": time.monotonic() - started,
        "python": sys.version.split()[0], "blake3": blake3.__version__,
        **runtime,
    }
