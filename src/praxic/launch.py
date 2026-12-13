"""Launch trusted experiment_main scripts in a fresh interpreter. This is not a sandbox."""

from __future__ import annotations

import contextlib
import json
import math
import os
import runpy
import signal
import subprocess
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, BinaryIO

from . import _launch_control
from .driver import _normalize_select
from .plan_preview import PLAN_ENV
from .python_stages import CHILD_ENV

__all__ = ["plan_script", "run_script"]

_Path = str | os.PathLike[str]
_Select = Mapping[str, str | Sequence[str]] | Sequence[str]
_BUDGET_NOTE = "Counts new stage requests. Warmups and repeats can start multiple processes per request."


def plan_script(
    script: _Path, *, cache: _Path | None = None, select: _Select | None = None,
    max_branches: int | None = None, timeout: float | None = None, use_config: bool = True,
) -> dict[str, Any]:
    """Run a trusted script's --count. The discovered work is an estimate, possibly partial."""
    return _launch(script, None, cache, select, max_branches, timeout, None, None, use_config)


def run_script(
    script: _Path, *, out: _Path, cache: _Path | None = None, select: _Select | None = None,
    max_branches: int | None = None, timeout: float | None = None, cores: int | None = None,
    max_new_stage_executions: int | None = None, use_config: bool = True,
) -> dict[str, Any]:
    """Run a trusted local experiment once. The request budget includes failed starts."""
    if out is None or os.path.lexists(out):
        raise ValueError(f"--out must be a new directory: {out}")
    return _launch(script, Path(out).resolve(), cache, select, max_branches, timeout,
                   cores, max_new_stage_executions, use_config)


def _selectors(select: _Select | None) -> list[str]:
    if isinstance(select, Mapping):
        choices = _normalize_select(select)
        if any("=" in name for name in choices):
            raise ValueError("selection names cannot contain '='")
        pairs = [f"{name}={label}" for name, labels in choices.items() for label in labels]
    else:
        pairs = [select] if isinstance(select, str) else list(select or ())
    if any(not isinstance(p, str) or "=" not in p or not p.partition("=")[0].strip() for p in pairs):
        raise ValueError("--select expects NAME=LABEL")
    return [f"--select={p}" for p in pairs]


def _child() -> None:
    # Load this runner before the script, including when another Praxic is installed.
    _, directory, limit, cache, *args = sys.argv
    sys.argv = args
    sys.path[0] = str(Path(args[0]).parent)
    control = _launch_control.Control(Path(directory), int(limit) if limit else None,
                                      Path(cache) if cache else None, "--count" in args[1:])
    _launch_control.active = control
    try:
        runpy.run_path(args[0], run_name="__main__")
    finally:
        (control.directory / "used").write_text(str(control.used), encoding="ascii")


def _stop(proc: subprocess.Popen[bytes], directory: Path) -> None:
    # Some parallel stages run in dedicated sessions. Also kill the original
    # group after its leader exits, since a grandchild may ignore SIGTERM.
    groups = {proc.pid}
    groups.update(int(p.name[6:]) for p in directory.glob("group-*"))
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=0.5)
    groups.update(int(p.name[6:]) for p in directory.glob("group-*"))
    for group in groups:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(group, signal.SIGKILL)
    proc.wait()


def _summary(stdout: BinaryIO) -> dict[str, Any]:
    # experiment_main prints an unindented opening brace. Ignore module-level
    # diagnostics before it and trailing prints from cleanup handlers.
    stdout.seek(0)
    candidate = bytearray()
    last: dict[str, Any] = {}
    for line in stdout:
        if line.startswith(b"{"):
            candidate.clear()
        elif not candidate:
            continue
        candidate.extend(line)
        if line.startswith(b"}") or (line.startswith(b"{") and line.rstrip().endswith(b"}")):
            try:
                obj = json.loads(candidate)
            except (ValueError, UnicodeError):
                continue
            if isinstance(obj, dict) and (
                obj.get("format") == "praxic-execution-summary"
                or {"partial", "new", "cached", "shared", "branches"} <= obj.keys()
                or obj.get("status") == "error"
            ):
                last = obj
            candidate.clear()
    return last


def _launch(
    script: _Path, out: Path | None, cache: _Path | None, select: _Select | None,
    max_branches: int | None, timeout: float | None, cores: int | None, limit: int | None, use_config: bool,
) -> dict[str, Any]:
    path = Path(script).absolute()
    if not path.is_file():
        raise ValueError(f"expected a script file: {path}")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (float, int))
                                or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("--timeout must be a finite positive number of seconds")
    for flag, value, minimum in (("--cores", cores, 1), ("--max-branches", max_branches, 1),
                                 ("--max-new-stage-executions", limit, 0)):
        if value is not None and (type(value) is not int or value < minimum):
            raise ValueError(f"{flag} must be an integer >= {minimum}")
    args = [str(path), "--json", *_selectors(select)]
    args.extend(["--count"] if out is None else ["--out", str(out)])
    if max_branches is not None:
        args.extend(["--max-branches", str(max_branches)])
    if cores is not None:
        args.extend(["--cores", str(cores)])
    env = os.environ.copy()
    if not use_config:
        env["PRAXIC_NO_CONFIG"] = "1"
        for key in ("PRAXIC_PROFILE", "PRAXIC_CORES", "PRAXIC_MACHINE_CONFIG", "PRAXIC_CONFIG",
                    "PRAXIC_CACHE_LOCK_MODE", "PRAXIC_CACHE_DIR", "PRAXIC_CACHE_MAX_GB"):
            env.pop(key, None)
    env.pop(PLAN_ENV, None)
    env.pop(CHILD_ENV, None)
    root = str(Path(cache).resolve()) if cache is not None else ""
    if root:
        if out is not None and Path(root).is_relative_to(out.resolve()):
            raise ValueError("--cache must be outside --out")
        env["PRAXIC_CACHE_DIR"] = root
    result: dict[str, Any] = {"ok": False, "status": "error", "script": str(path)}
    if out is not None:
        result["out"] = str(out)
    if limit is not None:
        result.update(max_new_stage_executions=limit, budget_note=_BUDGET_NOTE)
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        directory = Path(tmp)
        bootstrap = "import sys; sys.path.insert(0, sys.argv.pop(1)); from praxic.launch import _child; _child()"
        command = [sys.executable, "-c", bootstrap, str(Path(__file__).resolve().parents[1]),
                   tmp, "" if limit is None else str(limit), root, *args]
        proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                start_new_session=True)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _stop(proc, directory)
            return dict(result, status="timeout", error=f"Script timed out after {timeout:g} seconds")
        except BaseException:
            _stop(proc, directory)
            raise
        data = _summary(stdout)
        result["returncode"] = proc.returncode
        if limit is not None and (directory / "used").exists():
            result["new_stage_executions"] = int((directory / "used").read_text())
        if (directory / "refused").exists():
            return dict(result, status="budget_exceeded", error=(directory / "refused").read_text())
        if out is None and proc.returncode == 0 and {"partial", "new", "cached", "shared", "branches"} <= data.keys():
            return dict(result, ok=True, status="partial" if data["partial"] else "planned",
                        **{k: data[k] for k in ("branches", "partial", "requests", "distinct", "new",
                                                "cached", "shared", "warnings") if k in data})
        if out is not None and data.get("format") == "praxic-execution-summary":
            if data.get("report") == str(out / "report.json") and (out / "report.json").is_file():
                result.update(data)
                result["ok"] = proc.returncode == 0 and data.get("status") in ("complete", "partial")
                if result["ok"]:
                    return result
                result["status"] = "failed"
                if data.get("failed"):
                    result["error"] = f"Failed branches {data['failed'][:10]}. See {data['report']}"
                    return result
        stderr.seek(max(0, stderr.seek(0, os.SEEK_END) - 2048))
        detail = data.get("error") or stderr.read().decode("utf-8", "replace").strip()
        result["error"] = str(detail or f"Expected an experiment_main JSON result (exit {proc.returncode})")[-2048:]
        return result
