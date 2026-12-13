"""Resource helpers shared by the pool scheduler, the local engine and the experiment CLI.

A resource dict holds any subset of `cpus`, `time`, `mem_per_cpu`, `mem`, `isolate` and `gpus`
(dashes allowed in keys). Layers merge from weakest to strongest: `DEFAULT_RESOURCES` <
`--resources` < `--stage-resources` < a call's own `resources=`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .memory import parse_memory_size
from .topology import ISOLATE_LEVELS

__all__ = [
    "DEFAULT_RESOURCES",
    "ISOLATE_LEVELS",
    "format_time",
    "merge_resources",
    "normalize_resources",
    "parse_memory_size",
    "parse_resources",
    "parse_stage_resources",
    "time_seconds",
]

DEFAULT_RESOURCES: dict[str, Any] = {"cpus": 1, "time": "01:00:00", "mem_per_cpu": "3900M"}

_TIME_RE = re.compile(r"^(\d+-)?\d+(:\d{1,2}){0,2}$")
_MEM_RE = re.compile(r"^\d+[KMGT]?$")


def normalize_resources(raw: Mapping[str, Any], *, where: str) -> dict[str, Any]:
    """Validate `{"cpus", "time", "mem_per_cpu", "mem", "isolate", "gpus"}` (dashes allowed); any subset.

    `mem` (`16G`, `4000M`) is a task's total memory, a contract the engine reserves; `mem_per_cpu`
    is the Slurm default the pool workers are sized with. `isolate` (`numa`, `socket`, `node`) and
    `gpus` are honored by the engine (pool workers and local parallel runs)."""
    out: dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key).replace("-", "_")
        if name in ("cpus", "gpus"):
            try:
                count = int(value)
            except (TypeError, ValueError):
                count = -1
            low = 1 if name == "cpus" else 0
            if isinstance(value, bool) or count < low or str(count) != str(value).strip():
                what = "a positive integer" if name == "cpus" else "a whole number"
                raise ValueError(f"{where}: {name} must be {what}, got {value!r}")
            out[name] = count
        elif name == "time":
            try:
                time_seconds(value)  # also rejects out-of-range fields such as 00:99:00
            except (AttributeError, ValueError):
                raise ValueError(
                    f"{where}: time must look like 02:00:00 or 1-00:00:00 (0 for no limit), got {value!r}"
                ) from None
            out["time"] = value.strip()
        elif name in ("mem_per_cpu", "mem"):
            if not isinstance(value, str) or not _MEM_RE.match(value.strip().upper()):
                raise ValueError(f"{where}: {name} must look like 3900M or 16G, got {value!r}")
            out[name] = value.strip().upper()
        elif name == "isolate":
            if value is None or value == "":
                continue
            if value not in ISOLATE_LEVELS:
                raise ValueError(f"{where}: isolate must be one of {', '.join(ISOLATE_LEVELS)}, got {value!r}")
            out["isolate"] = value
        else:
            raise ValueError(
                f"{where}: unknown resource {key!r} (use cpus, time, mem_per_cpu, mem, isolate, gpus)"
            )
    return out


def merge_resources(*layers: Mapping[str, Any]) -> dict[str, Any]:
    """Merge resource dicts from weakest to strongest; `mem` and `mem_per_cpu` replace each other."""
    merged: dict[str, Any] = {}
    for layer in layers:
        for key, value in layer.items():
            if key == "mem":
                merged.pop("mem_per_cpu", None)
            elif key == "mem_per_cpu":
                merged.pop("mem", None)
            merged[key] = value
    return merged


def time_seconds(value: str) -> int:
    """Seconds in a Slurm time limit: `M`, `M:S`, `H:M:S`, `D-H`, `D-H:M` or `D-H:M:S`."""
    text = value.strip()
    if not _TIME_RE.match(text):
        raise ValueError(f"not a Slurm time limit: {value!r}")
    days, sep, rest = text.partition("-")
    if not sep:
        days, rest = "0", text
    fields = [int(f) for f in rest.split(":")]
    if sep:  # D-H, D-H:M, D-H:M:S
        h, m, s = (fields + [0, 0])[:3]
        limits = [(h, 24, "hours")] + [(f, 60, n) for f, n in zip(fields[1:], ("minutes", "seconds"))]
    elif len(fields) == 1:  # M (any number of minutes)
        h, m, s = 0, fields[0], 0
        limits = []
    elif len(fields) == 2:  # M:S
        h, m, s = 0, fields[0], fields[1]
        limits = [(s, 60, "seconds")]
    else:
        h, m, s = fields
        limits = [(m, 60, "minutes"), (s, 60, "seconds")]
    for field_value, limit, what in limits:
        if field_value >= limit:
            raise ValueError(f"not a Slurm time limit: {value!r} ({what} must be below {limit})")
    return ((int(days) * 24 + h) * 60 + m) * 60 + s


def format_time(seconds: int) -> str:
    """`D-HH:MM:SS` (or `HH:MM:SS` under a day) for a number of seconds."""
    days, rest = divmod(int(seconds), 86400)
    h, rest = divmod(rest, 3600)
    m, s = divmod(rest, 60)
    hms = f"{h:02d}:{m:02d}:{s:02d}"
    return f"{days}-{hms}" if days else hms


def parse_resources(text: str, *, where: str = "resources") -> dict[str, Any]:
    """Parse `"cpus=8,time=02:00:00,mem-per-cpu=3900M"` (or `mem=16G`, `isolate=numa`, `gpus=1`)."""
    raw: dict[str, str] = {}
    for part in text.split(","):
        if not part.strip():
            continue
        key, sep, value = part.partition("=")
        if not sep:
            raise ValueError(f"{where}: expected KEY=VALUE, got {part!r}")
        raw[key.strip()] = value.strip()
    return normalize_resources(raw, where=where)


def parse_stage_resources(text: str) -> tuple[str, dict[str, Any]]:
    """Parse `"solve:cpus=8,time=02:00:00"` into `("solve", {...})`."""
    stage, sep, rest = text.partition(":")
    if not sep or not stage.strip():
        raise ValueError(f"stage resources: expected STAGE:KEY=VALUE,..., got {text!r}")
    return stage.strip(), parse_resources(rest, where=f"resources of stage {stage.strip()!r}")


# ---------------------------------------------------------------------------- plan
