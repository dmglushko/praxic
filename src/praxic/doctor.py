"""Read-only, path-free diagnostics for the CLI and configuration window."""

from __future__ import annotations

import csv
import os
import platform
import shutil
import stat
import subprocess
from importlib import metadata, util
from importlib.machinery import PathFinder
from pathlib import Path

from .engine import detect_gpus
from .executor import _usable_cpu_count
from .memory import MemoryProbe, MiB, _read_keyed


def _package(distribution: str, module: str) -> dict:
    try:
        version = metadata.version(distribution)
    except (metadata.PackageNotFoundError, OSError, UnicodeError):
        version = None
    try:
        spec = util.find_spec(module)
        if module == "PySide6" and spec is not None:
            # find_spec("PySide6.QtWidgets") would import the parent.
            paths = spec.submodule_search_locations
            spec = PathFinder.find_spec("PySide6.QtWidgets", paths) if paths else None
        launchable = spec is not None
    except (ImportError, OSError, ValueError):
        launchable = False
    return {"version": version, "launchable": launchable}


def _memory() -> dict:
    total = _read_keyed(Path("/proc/meminfo")).get("MemTotal")
    physical = total * 1024 if total is not None else None
    probe = MemoryProbe.detect()
    limit = probe.raw_limit if probe.source == "cgroup" else None
    effective = min((n for n in (physical, limit) if n is not None), default=None)
    return {"physical_bytes": physical, "cgroup_limit_bytes": limit, "effective_bytes": effective}


def _cache(cache_dir: str | os.PathLike | None) -> dict:
    # Cache.open_existing can initialize a lock marker and depends on blake3.
    result = {"status": "unavailable", "writable": None, "free_bytes": None}
    try:
        path = Path(cache_dir if cache_dir is not None else os.getenv("PRAXIC_CACHE_DIR", ".praxic_cache"))
        status = "available"
        while True:
            try:
                mode = path.stat().st_mode
                break
            except FileNotFoundError:
                if path == path.parent:
                    return result
                status = "missing"
                path = path.parent
        if not stat.S_ISDIR(mode):
            return result
        result.update(status=status, writable=os.access(path, os.W_OK | os.X_OK))
        result["free_bytes"] = shutil.disk_usage(path).free
    except (OSError, ValueError):
        pass
    return result


def _inventory() -> dict | None:
    executable = shutil.which("nvidia-smi")
    if not executable:
        return None
    try:
        output = subprocess.run(
            [executable, "--query-gpu=index,uuid,name,memory.total", "--format=csv,noheader,nounits"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=1, text=True,
        ).stdout
        devices = {}
        for index, uuid, model, memory in csv.reader(output.splitlines(), skipinitialspace=True):
            if not index.isdecimal() or not uuid.startswith("GPU-"):
                return None
            devices[index] = (uuid, {
                "model": model if model not in ("", "N/A", "[N/A]") else None,
                "memory_bytes": int(memory) * MiB if memory.isdecimal() else None,
            })
        return devices
    except (OSError, subprocess.SubprocessError, ValueError, csv.Error):
        return None


def _gpus() -> dict:
    keys = ("CUDA_VISIBLE_DEVICES", "SLURM_STEP_GPUS", "SLURM_JOB_GPUS", "SLURM_GPUS_ON_NODE")
    source = next((key for key in keys if key in os.environ), None)
    if source == "SLURM_GPUS_ON_NODE":
        # A count alone does not identify which physical devices were assigned.
        try:
            count = int(os.environ[source])
        except ValueError:
            count = -1
        if count < 0:
            return {"status": "unknown", "count": None, "devices": []}
        return {"status": "visible" if count else "disabled", "count": count, "devices": []}
    if source is None and "SLURM_JOB_ID" in os.environ:
        return {"status": "unknown", "count": None, "devices": []}
    selected = detect_gpus() if source else None
    if selected == []:
        return {"status": "disabled", "count": 0, "devices": []}
    # Slurm can renumber a device inside a job. Avoid attributing the model
    # of an unrelated host GPU to a local ordinal.
    assigned = None
    if source == "CUDA_VISIBLE_DEVICES" and any(key in os.environ for key in keys[1:3]):
        assigned = detect_gpus({key: os.environ[key] for key in keys[1:3] if key in os.environ})
    inventory = _inventory()
    if selected is None:
        if inventory is None:
            return {"status": "unknown", "count": None, "devices": []}
        selected = list(inventory)
    devices = []
    for token in selected:
        # UUIDs (including unique abbreviated prefixes) are only used internally.
        matches = [info for index, (uuid, info) in (inventory or {}).items()
                   if (index == token and (assigned is None or index in assigned))
                   or (token.startswith("GPU-") and uuid.startswith(token))]
        devices.append(matches[0] if len(matches) == 1 else {"model": None, "memory_bytes": None})
    return {"status": "visible" if devices else "none", "count": len(devices), "devices": devices}


def diagnose(*, cache_dir: str | os.PathLike | None = None) -> dict:
    """Return a JSON-compatible snapshot without opening a cache or loading GPU libraries."""
    return {
        "python": platform.python_version(),
        "packages": {name: _package(name, module) for name, module in (
            ("praxic", "praxic"), ("PySide6-Essentials", "PySide6"), ("mcp", "mcp"),
            ("blake3", "blake3"), ("pandas", "pandas"),
        )},
        "cpu": {"count": _usable_cpu_count()},
        "memory": _memory(),
        "gpus": _gpus(),
        "cache": _cache(cache_dir),
        "tools": {name: shutil.which(name) is not None for name in (
            "bwrap", "srun", "sbatch", "squeue", "scontrol", "scancel", "sacct",
        )},
    }
