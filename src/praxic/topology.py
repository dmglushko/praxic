"""CPU topology and NUMA-aware core placement for the execution engine (`engine.py`).

`CpuTopology.detect()` reads the CPUs this process may run on (`sched_getaffinity`), their NUMA
nodes (`/sys/devices/system/node/node*/cpulist`) and sockets
(`/sys/devices/system/cpu/cpu*/topology/physical_package_id`). `CpuAllocator` hands out CPU sets
best-fit: inside one NUMA node if possible, else inside one socket, else anywhere free, so a
request never waits while enough cores are free somewhere. A topology with more slots than real
CPUs (`cores=16` on an 8-CPU laptop) is "virtual": slots are counted but never pinned.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["CpuAllocator", "CpuTopology", "ISOLATE_LEVELS", "format_cpulist", "parse_cpulist"]

ISOLATE_LEVELS = ("numa", "socket", "node")


def parse_cpulist(text: str) -> list[int]:
    """`"0-3,8,10-11"` -> `[0, 1, 2, 3, 8, 10, 11]` (the kernel's cpulist format)."""
    out: list[int] = []
    for part in text.strip().split(","):
        part = part.strip()
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        if sep:
            out.extend(range(int(lo), int(hi) + 1))
        else:
            out.append(int(lo))
    return sorted(set(out))


def format_cpulist(cpus: Iterable[int]) -> str:
    """`[0, 1, 2, 5]` -> `"0-2,5"`."""
    ordered = sorted(set(cpus))
    parts: list[str] = []
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        parts.append(str(ordered[i]) if i == j else f"{ordered[i]}-{ordered[j]}")
        i = j + 1
    return ",".join(parts)


def _affinity() -> list[int]:
    try:
        return sorted(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return list(range(os.cpu_count() or 1))


@dataclass(frozen=True)
class CpuTopology:
    """Schedulable CPUs grouped by NUMA node and socket.

    `pinnable` is False for a virtual topology (slots are not real CPU ids)."""

    cpus: tuple[int, ...]
    nodes: dict[int, tuple[int, ...]] = field(default_factory=dict)
    sockets: dict[int, tuple[int, ...]] = field(default_factory=dict)
    pinnable: bool = True

    @property
    def size(self) -> int:
        return len(self.cpus)

    def node_of(self, cpu: int) -> int:
        for node, members in self.nodes.items():
            if cpu in members:
                return node
        return 0

    def socket_of(self, cpu: int) -> int:
        for sock, members in self.sockets.items():
            if cpu in members:
                return sock
        return 0

    @classmethod
    def virtual(cls, n: int) -> CpuTopology:
        slots = tuple(range(n))
        return cls(cpus=slots, nodes={0: slots}, sockets={0: slots}, pinnable=False)

    @classmethod
    def detect(
        cls,
        *,
        affinity: Sequence[int] | None = None,
        sys_root: str | os.PathLike[str] = "/sys",
        limit: int | None = None,
    ) -> CpuTopology:
        """The CPUs of this process with their NUMA nodes and sockets.

        `limit=N` keeps a compact best-fit subset of N CPUs (a local `cores=N` run); a limit above
        the CPUs available gives a virtual topology of N slots that are never pinned."""
        allowed = sorted(set(affinity if affinity is not None else _affinity()))
        if not allowed:
            allowed = [0]
        if limit is not None and limit > len(allowed):
            return cls.virtual(limit)
        root = Path(sys_root)
        allowed_set = set(allowed)
        nodes: dict[int, tuple[int, ...]] = {}
        node_dir = root / "devices/system/node"
        try:
            entries = sorted(node_dir.glob("node[0-9]*"))
        except OSError:
            entries = []
        for entry in entries:
            try:
                node = int(entry.name[4:])
                members = [c for c in parse_cpulist((entry / "cpulist").read_text()) if c in allowed_set]
            except (OSError, ValueError):
                continue
            if members:
                nodes[node] = tuple(members)
        covered = {c for members in nodes.values() for c in members}
        if not nodes or covered != allowed_set:
            leftover = [c for c in allowed if c not in covered]
            if not nodes:
                nodes = {0: tuple(allowed)}
            elif leftover:
                nodes[max(nodes) + 1] = tuple(leftover)
        sockets: dict[int, list[int]] = {}
        for cpu in allowed:
            try:
                sock = int((root / f"devices/system/cpu/cpu{cpu}/topology/physical_package_id").read_text().strip())
            except (OSError, ValueError):
                sock = 0
            sockets.setdefault(max(sock, 0), []).append(cpu)
        topo = cls(
            cpus=tuple(allowed),
            nodes=nodes,
            sockets={s: tuple(sorted(c)) for s, c in sockets.items()},
            pinnable=True,
        )
        if limit is not None and limit < len(allowed):
            chosen = CpuAllocator(topo).allocate(limit)
            assert chosen is not None
            return topo.restricted(chosen[0])
        return topo

    def restricted(self, cpus: Iterable[int]) -> CpuTopology:
        keep = set(cpus)
        return CpuTopology(
            cpus=tuple(c for c in self.cpus if c in keep),
            nodes={n: tuple(c for c in m if c in keep) for n, m in self.nodes.items() if keep & set(m)},
            sockets={s: tuple(c for c in m if c in keep) for s, m in self.sockets.items() if keep & set(m)},
            pinnable=self.pinnable,
        )


class CpuAllocator:
    """Best-fit CPU sets over a `CpuTopology`. Not thread-safe: the engine holds its own lock."""

    def __init__(self, topology: CpuTopology) -> None:
        self.topology = topology
        self.free: set[int] = set(topology.cpus)

    @property
    def free_count(self) -> int:
        return len(self.free)

    def _free_in(self, members: Iterable[int]) -> list[int]:
        return [c for c in members if c in self.free]

    def _pick(self, n: int) -> list[int] | None:
        if n > len(self.free):
            return None
        topo = self.topology
        # 1. Best fit inside one NUMA node: the node with the fewest free CPUs that still fits.
        fits = [(len(f), node, f) for node, members in topo.nodes.items() if len(f := self._free_in(members)) >= n]
        if fits:
            _, _, free = min(fits, key=lambda x: (x[0], x[1]))
            return free[:n]
        # 2. Inside one socket: fill its nodes with the most free CPUs first.
        sock_fits = [(len(f), s, f) for s, members in topo.sockets.items() if len(f := self._free_in(members)) >= n]
        if sock_fits:
            _, sock, _ = min(sock_fits, key=lambda x: (x[0], x[1]))
            members = set(topo.sockets[sock])
            return self._fill([(node, [c for c in self._free_in(m) if c in members]) for node, m in topo.nodes.items()], n)
        # 3. Anywhere free (never strand cores): nodes with the most free CPUs first.
        return self._fill([(node, self._free_in(m)) for node, m in topo.nodes.items()], n)

    @staticmethod
    def _fill(groups: list[tuple[int, list[int]]], n: int) -> list[int] | None:
        picked: list[int] = []
        for _, free in sorted(groups, key=lambda g: (-len(g[1]), g[0])):
            take = free[: n - len(picked)]
            picked.extend(take)
            if len(picked) >= n:
                return picked
        return None

    def _isolation_set(self, n: int, isolate: str) -> list[int] | None:
        """Whole, fully free NUMA nodes / sockets (or every CPU) holding at least `n` CPUs."""
        topo = self.topology
        if isolate == "node":
            return sorted(topo.cpus) if self.free == set(topo.cpus) else None
        groups = topo.nodes if isolate == "numa" else topo.sockets
        whole = [(node, list(m)) for node, m in groups.items() if all(c in self.free for c in m)]
        single = [(len(m), node, m) for node, m in whole if len(m) >= n]
        if single:
            return sorted(min(single, key=lambda x: (x[0], x[1]))[2])
        picked: list[int] = []
        for _, m in sorted(whole, key=lambda g: (-len(g[1]), g[0])):
            picked.extend(m)
            if len(picked) >= n:
                return sorted(picked)
        return None

    def can_allocate(self, n: int, *, exclusive: bool = False, isolate: str | None = None) -> bool:
        if exclusive or isolate == "node":
            return self.free == set(self.topology.cpus)
        if isolate is not None:
            return self._isolation_set(n, isolate) is not None
        return min(n, self.topology.size) <= len(self.free)

    def allocate(
        self, n: int, *, exclusive: bool = False, isolate: str | None = None
    ) -> tuple[tuple[int, ...], tuple[int, ...]] | None:
        """`(held, pinned)`: the CPUs taken from the pool and the ones the task is pinned to.

        `n` above the topology's size is clamped. `exclusive` (or `isolate="node"`) holds every CPU
        and pins best-fit `n` of them; `isolate="numa"|"socket"` holds whole free nodes/sockets."""
        n = max(1, min(n, self.topology.size))
        if exclusive or isolate == "node":
            if not self.can_allocate(n, exclusive=True):
                return None
            pinned = self._pick(n)
            assert pinned is not None
            held = tuple(sorted(self.free))
            self.free.clear()
            return held, tuple(sorted(pinned))
        if isolate is not None:
            whole = self._isolation_set(n, isolate)
            if whole is None:
                return None
            self.free.difference_update(whole)
            return tuple(whole), tuple(whole[:n])
        picked = self._pick(n)
        if picked is None:
            return None
        self.free.difference_update(picked)
        cpus = tuple(sorted(picked))
        return cpus, cpus

    def release(self, cpus: Iterable[int]) -> None:
        self.free.update(c for c in cpus if c in set(self.topology.cpus))
