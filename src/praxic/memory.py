"""Zero-config memory measurement for the execution engine (`engine.py`).

On a cgroup v2 host (for example, in a Slurm job) `MemoryProbe.detect()` walks up `/proc/self/cgroup`
(`0::<path>`) and takes the smallest finite `memory.max` of the job's cgroup and its ancestors as
the limit `L` (minus a headroom for the worker itself). The working set is

    W = memory.current - max(0, file - shmem - file_dirty - file_writeback)

(page cache that can be dropped does not count), `memory.events` gives the kernel's `oom_kill`
count, and per-task RSS is `RssAnon + RssShmem` of every process in the cgroup (`cgroup.procs`)
grouped by session id: each stage runs in its own session, so a session is a task with all its
children. Without a finite cgroup limit (a laptop, WSL) the probe falls back to `/proc/meminfo`
(`MemTotal`, `MemAvailable`) and the engine only gates admissions, never preempts.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["MemoryProbe", "parse_memory_size"]

GiB = 1024**3
MiB = 1024**2
DEFAULT_HEADROOM = 2 * GiB

_UNITS = {"": 1, "K": 1024, "M": MiB, "G": GiB, "T": 1024**4}


def parse_memory_size(text: str) -> int:
    """Slurm-style memory size in bytes: `4000M`, `16G`, `512K`, `1T`; a bare number is MiB."""
    value = str(text).strip().upper()
    if value.endswith("B"):
        value = value[:-1]
    unit = value[-1:] if value[-1:] in "KMGT" and value[-1:] else ""
    number = value[: len(value) - len(unit)] if unit else value
    if not number.isdigit():
        raise ValueError(f"not a memory size: {text!r}")
    return int(number) * (_UNITS[unit] if unit else MiB)


def _read_int(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    if text == "max":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _read_keyed(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) >= 2:
            try:
                out[parts[0].rstrip(":")] = int(parts[1])
            except ValueError:
                continue
    return out


@dataclass
class MemoryProbe:
    """Reads the worker's memory limit, working set, OOM-kill count and per-session RSS.

    `source` is `"cgroup"` (finite cgroup v2 `memory.max`), `"meminfo"` (fallback: admission
    gating only) or `"none"` (nothing readable: the engine ignores memory)."""

    source: str
    limit: int | None
    cgroup_dir: Path | None = None
    limit_dir: Path | None = None
    proc_root: Path = field(default_factory=lambda: Path("/proc"))
    headroom: int = DEFAULT_HEADROOM
    raw_limit: int | None = None

    @classmethod
    def detect(
        cls,
        *,
        proc_root: str | os.PathLike[str] = "/proc",
        cgroup_root: str | os.PathLike[str] = "/sys/fs/cgroup",
        headroom: int = DEFAULT_HEADROOM,
    ) -> MemoryProbe:
        proc = Path(proc_root)
        cg_root = Path(cgroup_root)
        rel: str | None = None
        try:
            for line in (proc / "self/cgroup").read_text().splitlines():
                if line.startswith("0::"):
                    rel = line[3:].strip()
                    break
        except OSError:
            rel = None
        if rel is not None:
            own = cg_root / rel.lstrip("/")
            best: tuple[int, Path] | None = None
            cur = own
            while True:
                limit = _read_int(cur / "memory.max")
                if limit is not None and (best is None or limit < best[0]):
                    best = (limit, cur)
                if cur == cg_root or cur.parent == cur or not str(cur).startswith(str(cg_root)):
                    break
                cur = cur.parent
            if best is not None and (own / "memory.current").exists():
                raw, where = best
                return cls(
                    source="cgroup",
                    limit=max(raw - headroom, raw // 2),
                    cgroup_dir=own,
                    limit_dir=where,
                    proc_root=proc,
                    headroom=headroom,
                    raw_limit=raw,
                )
        meminfo = _read_keyed(proc / "meminfo")
        if "MemTotal" in meminfo:
            total = meminfo["MemTotal"] * 1024
            return cls(source="meminfo", limit=total, proc_root=proc, headroom=0, raw_limit=total)
        return cls(source="none", limit=None, proc_root=proc)

    @property
    def can_preempt(self) -> bool:
        return self.source == "cgroup" and self.limit is not None

    def working_set(self) -> int | None:
        if self.source == "cgroup" and self.cgroup_dir is not None:
            current = _read_int(self.cgroup_dir / "memory.current")
            if current is None:
                return None
            stat = _read_keyed(self.cgroup_dir / "memory.stat")
            reclaimable = stat.get("file", 0) - stat.get("shmem", 0) - stat.get("file_dirty", 0) - stat.get(
                "file_writeback", 0
            )
            return max(0, current - max(0, reclaimable))
        if self.source == "meminfo":
            info = _read_keyed(self.proc_root / "meminfo")
            if "MemTotal" in info and "MemAvailable" in info:
                return max(0, (info["MemTotal"] - info["MemAvailable"]) * 1024)
        return None

    def oom_kills(self) -> int | None:
        """The kernel's `oom_kill` count for the job's cgroup (the limiting one, then our own)."""
        for where in (self.limit_dir, self.cgroup_dir):
            if where is not None:
                events = _read_keyed(where / "memory.events")
                if "oom_kill" in events:
                    return events["oom_kill"]
        return None

    def _pids(self) -> list[int]:
        if self.cgroup_dir is not None:
            try:
                return [int(p) for p in (self.cgroup_dir / "cgroup.procs").read_text().split()]
            except (OSError, ValueError):
                pass
        try:
            return [int(name) for name in os.listdir(self.proc_root) if name.isdigit()]
        except OSError:
            return []

    def session_of(self, pid: int) -> int | None:
        try:
            text = (self.proc_root / str(pid) / "stat").read_text()
        except OSError:
            return None
        # "pid (comm) state ppid pgrp session ..."; comm may contain spaces and parentheses.
        fields = text[text.rfind(")") + 2 :].split()
        try:
            return int(fields[3])
        except (IndexError, ValueError):
            return None

    def rss_of(self, pid: int) -> int:
        status = _read_keyed(self.proc_root / str(pid) / "status")
        return (status.get("RssAnon", 0) + status.get("RssShmem", 0)) * 1024

    def session_rss(self, sessions: set[int]) -> dict[int, int]:
        """Summed `RssAnon + RssShmem` (bytes) per session, for the sessions asked for."""
        out = {s: 0 for s in sessions}
        if not sessions:
            return out
        for pid in self._pids():
            sid = self.session_of(pid)
            if sid in out:
                out[sid] += self.rss_of(pid)
        return out

    def session_pids(self, sessions: set[int]) -> dict[int, list[int]]:
        out: dict[int, list[int]] = {s: [] for s in sessions}
        if not sessions:
            return out
        for pid in self._pids():
            sid = self.session_of(pid)
            if sid in out:
                out[sid].append(pid)
        return out
