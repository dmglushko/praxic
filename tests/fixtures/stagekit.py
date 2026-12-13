"""Shared helpers for the Praxic regression tests (imported by the `tests/test_*.py` modules).

`StageKit` writes executable copies of `stage_program.py`, wraps them as `praxic.Stage`s and
reads their execution log. `setup_kit` gives each test its own kit, cache directory and a clean
environment: no inherited `PRAXIC_*` cache settings, Slurm variables or thread counts.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import praxic
import pytest
from praxic import Cache, Stage
from stage_defs import cli_stage

FIXTURES = Path(__file__).resolve().parent
STAGE_PROGRAM = FIXTURES / "stage_program.py"
NATIVE_DIR = FIXTURES / "native"
RUN_PIPELINE = FIXTURES / "run_pipeline.py"
HOLD_LOCK = FIXTURES / "hold_cache_lock.py"

# Inherited variables that would change cache placement, locking or scheduling in a test.
_SCRUBBED_ENV = (
    "PRAXIC_CACHE_DIR",
    "PRAXIC_CACHE_MAX_GB",
    "PRAXIC_CACHE_LOCK_MODE",
    "SLURM_JOB_ID",
    "SLURM_ARRAY_TASK_ID",
    "SLURM_CPUS_PER_TASK",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
)


def praxic_src_dir() -> Path:
    """Directory that holds the imported `praxic` package (for a child's PYTHONPATH)."""
    return Path(praxic.__file__).resolve().parent.parent


def write_executable(path: Path, text: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{text}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def wait_until(pred: Callable[[], bool], timeout: float = 20.0, interval: float = 0.02) -> bool:
    """Poll `pred()` until it holds (a condition check, not a timing assumption)."""
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            return False
        time.sleep(interval)
    return True


def pid_is_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:  # killed but not yet reaped counts as gone
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[-1].startswith("Z")
    except OSError:
        return True


def statuses(report: Any) -> list[list[str]]:
    """Per branch, the status of every stage call (`MISS`, `HIT`, `REUSED`, `WOULD_RUN`)."""
    return [[s.status for s in b.stages] for b in report.branches]


def make_writable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IWUSR)


def child_env(**extra: str) -> dict[str, str]:
    """Environment for a child Python that must import the same `praxic`."""
    env = dict(os.environ)
    for key in _SCRUBBED_ENV:
        env.pop(key, None)
    src = str(praxic_src_dir())
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PRAXIC_ENGINE_SLOW_START"] = "0"
    env.update(extra)
    return env


class StageKit:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin_dir = root / "bin"
        self.bin_dir.mkdir()
        self.log = root / "stage.log"

    # ------------------------------------------------------------------ stages

    def program(self, name: str, *, extra: str = "") -> Path:
        """(Re)write the executable for stage `name`; `extra` changes its bytes, not what it does."""
        text = STAGE_PROGRAM.read_text(encoding="utf-8")
        if extra:
            text += f"\n# {extra}\n"
        return write_executable(self.bin_dir / f"{name}_bin", text)

    def stage(self, name: str, **options: Any) -> Stage:
        """A `Stage.from_cli` stage running the stage program, with a `.txt` output `out`."""
        if not (self.bin_dir / f"{name}_bin").exists():
            self.program(name)
        return cli_stage(self.bin_dir, name, **options)

    # ------------------------------------------------------------------ log

    def runs(self, stage: str | None = None) -> list[dict[str, Any]]:
        """Completed executions (in order), optionally of one stage."""
        return self._read(self.log, stage)

    def starts(self, stage: str | None = None) -> list[dict[str, Any]]:
        return self._read(Path(str(self.log) + ".start"), stage)

    def tags(self, stage: str | None = None) -> list[str]:
        return [r["tag"] for r in self.runs(stage)]

    @staticmethod
    def _read(path: Path, stage: str | None) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [r for r in rows if stage is None or r["stage"] == stage]

    # ------------------------------------------------------------------ cache checks

    @staticmethod
    def assert_no_leftovers(cache: Cache, *, ephemeral: bool = True) -> None:
        assert list(cache.tmp_dir.iterdir()) == [], "staging files left behind"
        if ephemeral:
            assert list(cache.ephemeral_dir.iterdir()) == [], "ephemeral files left behind"
        assert list(cache.leases_dir.iterdir()) == [], "leases left behind"
        assert list(cache.requests_dir.glob(".*.tmp")) == [], "request temp files left behind"

    @staticmethod
    def request_records(cache: Cache) -> dict[str, dict[str, Any]]:
        return {
            p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(cache.requests_dir.glob("*.json"))
        }

    @staticmethod
    def object_names(cache: Cache) -> list[str]:
        return sorted(p.name for p in cache.objects_dir.iterdir())


def setup_kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    """A kit in `tmp_path` with a clean environment; each test module wraps it as its `kit` fixture."""
    for key in _SCRUBBED_ENV:
        monkeypatch.delenv(key, raising=False)
    # Under a cgroup memory limit the engine would start stages without a memory estimate one at a
    # time first; these tests are about caching and dataflow, not admission.
    monkeypatch.setenv("PRAXIC_ENGINE_SLOW_START", "0")
    monkeypatch.chdir(tmp_path)
    k = StageKit(tmp_path)
    monkeypatch.setenv("PRAXIC_TEST_STAGE_LOG", str(k.log))
    return k


# ---------------------------------------------------------------------------- native fixtures


def native_toolchain() -> str | None:
    """Why native (C) tests can't run here, or None when they can."""
    if not sys.platform.startswith("linux"):
        return "shared library tracking is tested on Linux only"
    for tool in ("ldd", "readelf"):
        if shutil.which(tool) is None:
            return f"{tool} not found"
    if compiler() is None:
        return "no C compiler (cc/gcc/clang) found"
    return None


def compiler() -> str | None:
    for name in (os.environ.get("CC") or "", "cc", "gcc", "clang"):
        if name and shutil.which(name):
            return shutil.which(name)
    return None


def compile_c(sources: Iterable[Path], output: Path, *flags: str) -> Path:
    cc = compiler()
    assert cc is not None
    output.parent.mkdir(parents=True, exist_ok=True)
    cmd = [cc, "-O0", "-o", str(output), *map(str, sources), *flags]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"compiling {output.name} failed: {' '.join(cmd)}\n{proc.stderr}")
    return output


def build_shared_library(source: Path, output: Path, *flags: str) -> Path:
    """Build `output` (`lib<name>.so`, soname = its file name) from `source` in place of any old one."""
    staged = output.with_name(output.name + ".new")
    compile_c([source], staged, "-shared", "-fPIC", f"-Wl,-soname,{output.name}", *flags)
    os.replace(staged, output)  # a new inode, as a real rebuild/reinstall gives
    return output
