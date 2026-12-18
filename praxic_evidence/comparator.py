"""Explicit Lean verification. Inspecting a saved comparator report runs nothing."""

import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from .store import Error, canonical, digest, parse

TIMEOUT = 90
TOOLCHAIN = "leanprover/lean4:v4.37.0"
_VERSION = (
    b"Lean (version 4.37.0, x86_64-unknown-linux-gnu, "
    b"commit 8ace68f13a4e75a6379035dc8cb6366221ca8c1d, Release)"
)
_LIMIT = 1 << 20
_CONFIG = {
    "challenge_module": "Challenge",
    "solution_module": "Solution",
    "theorem_names": ["calibrate"],
    "definition_names": [],
    "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"],
}
_PROJECT = {
    "lakefile.toml": b"""name = "praxic"
[[lean_lib]]
name = "Challenge"
[[lean_lib]]
name = "Solution"
""",
    "lake-manifest.json": canonical(
        {
            "version": "1.3.0",
            "packagesDir": ".lake/packages",
            "packages": [],
            "name": "praxic",
            "lakeDir": ".lake",
            "fixedToolchain": False,
        }
    ),
    "comparator.json": canonical(_CONFIG),
}
_STEPS = {
    "resolve_dependencies",
    "build_challenge",
    "build_solution",
    "export_challenge",
    "export_solution",
    "compare_statements",
    "check_axioms",
}
_KERNELS = {"Lean default", "Lean paranoid", "nanoda", "lean4lean", "con-leche", "con-ron"}
_ENV = {
    "PATH": "/lean/bin:/usr/bin",
    "HOME": "/tmp/home",
    "COMPARATOR_BWRAP": "/usr/bin/bwrap",
    "LEAN_NUM_THREADS": "2",
}


def _sandbox(toolchain, project, files):
    # Lake's own sandbox exposes the host root read-only and allows networking
    # during dependency resolution. Give it a minimal root and no network at all.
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


def _run(command, cwd, deadline):
    # prlimit bounds the two unlinked files even if the child never exits.
    with tempfile.TemporaryFile(dir=cwd) as out, tempfile.TemporaryFile(dir=cwd) as err:
        proc = subprocess.run(
            command,
            check=False,
            cwd=cwd,
            env=_ENV,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            timeout=max(0, deadline - time.monotonic()),
        )
        out.seek(0)
        err.seek(0)
        data, diagnostic = out.read(_LIMIT + 1), err.read(_LIMIT + 1)
    if len(data) + len(diagnostic) > _LIMIT:
        raise Error("lean_output_limit", "Lean output exceeded 1 MiB")
    if proc.returncode not in (0, 1) or not data:
        detail = diagnostic.decode(errors="replace").strip()[:1024]
        raise Error("lean_unavailable", f"Lean sandbox exited with {proc.returncode}. {detail}")
    return proc.returncode, data


def _checks(report):
    """Validate the pinned comparator contract and expose individual checks."""
    if (
        not isinstance(report, dict)
        or report.get("version") != "0.1.0"
        or report.get("sandboxed") is not True
        or not isinstance(body := report.get("report"), dict)
        or body.get("config") != _CONFIG
        or set(body) != _STEPS | {"kernel_reports", "config"}
        or not isinstance(kernels := body["kernel_reports"], dict)
        or set(kernels) != _KERNELS
    ):
        raise Error("lean_report", "Unexpected comparator configuration, sandbox or checks")
    checks = {name: body[name] for name in sorted(_STEPS)} | kernels
    for step in checks.values():
        if not isinstance(step, dict) or step.get("judgement") not in (
            "success",
            "failure",
            "skipped",
        ):
            raise Error("lean_report", "Invalid comparator judgement")
    return checks


def _config_hashes():
    return {name: digest(data) for name, data in _PROJECT.items()}


def outcome(result):
    """Compare the reproducible part of two runs, excluding output and timings.

    The sandbox, version, configuration and set of steps in the nested
    report are pinned by _checks. A matching outcome alone cannot establish
    that either report actually came from executing Lean.
    """
    if not isinstance(result, dict):
        raise Error("lean_report", "Missing comparator result")
    report = result.get("report")
    checks = _checks(report)
    return {
        **{
            key: result.get(key)
            for key in (
                "accepted",
                "exit_code",
                "toolchain",
                "sandboxed",
                "comparator_version",
                "config_sha256",
                "challenge_sha256",
                "solution_sha256",
            )
        },
        "judgement": report.get("judgement"),
        "checks": {name: step["judgement"] for name, step in checks.items()},
    }


def valid_result(result):
    """Check a recorded acceptance. The caller must bind both source hashes to its evidence."""
    if not isinstance(result, dict):
        return False
    try:
        checks = _checks(result.get("report"))
    except Error:
        return False
    return (
        result.get("accepted") is True
        and result.get("sandboxed") is True
        and result.get("toolchain") == TOOLCHAIN
        and result.get("comparator_version") == "0.1.0"
        and result.get("config_sha256") == _config_hashes()
        and all(
            isinstance(result.get(k), str) and re.fullmatch("[0-9a-f]{64}", result[k])
            for k in ("challenge_sha256", "solution_sha256")
        )
        and type(result.get("exit_code")) is int
        and result["exit_code"] == 0
        and result["report"].get("judgement") == "accepted"
        and all(step["judgement"] == "success" for step in checks.values())
    )


def verify(toolchain: Path, challenge: str, solution: str, *, timeout=TIMEOUT) -> dict:
    """Run the explicitly trusted Linux release in a fresh, dependency-free project."""
    if os.getuid() == 0 or os.geteuid() == 0:
        raise Error("lean_unavailable", "Lean verification requires an unprivileged user")
    if type(timeout) is not int or not 1 <= timeout <= TIMEOUT:
        raise Error("invalid_argument", f"Lean timeout must be between 1 and {TIMEOUT} seconds")
    files = _PROJECT | {"Challenge.lean": challenge.encode(), "Solution.lean": solution.encode()}
    deadline = time.monotonic() + timeout
    try:
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="praxic-lean-") as directory:
            cwd = Path(directory)
            sandbox = _sandbox(toolchain.resolve(strict=True), cwd, files)
            code, version = _run(sandbox + ["/lean/bin/lean", "--version"], cwd, deadline)
            if code or version.strip() != _VERSION:
                raise Error(
                    "lean_version", f"Expected the official Linux x86_64 {TOOLCHAIN} release"
                )
            code, data = _run(
                sandbox + ["/lean/bin/lake", "comparator", "--json", "--paranoid"], cwd, deadline
            )
    except subprocess.TimeoutExpired as exc:
        raise Error("lean_timeout", f"Lean exceeded {timeout} seconds") from exc
    except OSError as exc:
        raise Error("lean_unavailable", f"Cannot start isolated Lean verification. {exc}") from exc

    report = parse(data)
    checks = _checks(report)
    failures = [name for name, step in checks.items() if step["judgement"] == "failure"]
    result = {
        "accepted": code == 0,
        "sandboxed": True,
        "toolchain": TOOLCHAIN,
        "comparator_version": report["version"],
        "config_sha256": _config_hashes(),
        "challenge_sha256": digest(files["Challenge.lean"]),
        "solution_sha256": digest(files["Solution.lean"]),
        "report": report,
        "exit_code": code,
        "diagnostic": ", ".join(failures),
    }
    if valid_result(result) or (code == 1 and report.get("judgement") == "failure" and failures):
        return result
    raise Error("lean_report", "Comparator exit status and reported checks disagree")
