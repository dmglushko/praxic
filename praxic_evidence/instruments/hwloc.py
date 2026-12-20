"""Observe the calling Linux thread's CPU binding and visible hardware with hwloc."""

from __future__ import annotations

import ctypes as C
import os
import sys
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from functools import cache
from operator import itemgetter

from ..store import Error, canonical, digest

__all__ = ["binding", "collect"]

# Public hwloc 2.x constants. Discovery must never move a running worker.
_INCLUDE_DISALLOWED = 1 << 0
_DONT_CHANGE_BINDING = 1 << 6
_CPUBIND_THREAD = 1 << 1


@cache  # Only the loaded ABI is shared. Each observation owns a fresh topology.
def _library() -> C.CDLL:
    # Use the Linux loader directly. No compiler, helper process or headers needed.
    failures = []
    for name in ("libhwloc.so.15", "libhwloc.so"):
        try:
            lib = C.CDLL(name, use_errno=True)
            break
        except OSError as exc:
            failures.append(str(exc))
    else:
        raise Error("hwloc_unavailable", f"cannot load libhwloc 2.x (>=2.5): {', '.join(failures)}")

    def bind(symbol, result, *args):
        try:
            function = getattr(lib, "hwloc_" + symbol)
        except AttributeError as exc:
            raise Error("hwloc_unavailable", f"missing libhwloc symbol hwloc_{symbol}") from exc
        function.restype = result
        function.argtypes = args

    # Only use opaque handles and the in-memory XML export. Never mirror the
    # hwloc_obj struct layout in Python or retain pointers past destruction.
    ptr = C.c_void_p
    bind("get_api_version", C.c_uint)
    api = lib.hwloc_get_api_version()
    if not 0x00020500 <= api < 0x00030000:
        raise Error("hwloc_unavailable", f"need hwloc 2.x API >=2.5, found {api:#x}")
    bind("topology_init", C.c_int, C.POINTER(ptr))
    bind("topology_set_flags", C.c_int, ptr, C.c_ulong)
    bind("topology_load", C.c_int, ptr)
    bind("topology_is_thissystem", C.c_int, ptr)
    bind("topology_destroy", None, ptr)
    bind("bitmap_alloc", ptr)
    bind("bitmap_free", None, ptr)
    bind("bitmap_weight", C.c_int, ptr)
    bind("bitmap_next", C.c_int, ptr, C.c_int)
    bind("get_cpubind", C.c_int, ptr, ptr, C.c_int)
    bind("topology_export_xmlbuffer", C.c_int, ptr, C.POINTER(ptr), C.POINTER(C.c_int), C.c_ulong)
    bind("free_xmlbuffer", None, ptr, ptr)
    return lib


def _check(function, *args) -> None:
    C.set_errno(0)
    if function(*args) != 0:
        code = C.get_errno()
        detail = f": {os.strerror(code)}" if code else ""
        raise Error("hwloc_failed", f"{function.__name__} failed{detail}")


def _observe(lib: C.CDLL) -> tuple[list[int], bytes]:
    with ExitStack() as cleanup:
        topology = C.c_void_p()
        _check(lib.hwloc_topology_init, C.byref(topology))
        cleanup.callback(lib.hwloc_topology_destroy, topology)
        _check(lib.hwloc_topology_set_flags, topology, _INCLUDE_DISALLOWED | _DONT_CHANGE_BINDING)
        _check(lib.hwloc_topology_load, topology)
        if lib.hwloc_topology_is_thissystem(topology) != 1:
            raise Error("hwloc_failed", "hwloc did not discover the local system")

        binding = lib.hwloc_bitmap_alloc()
        if not binding:
            raise Error("hwloc_failed", "hwloc_bitmap_alloc failed")
        cleanup.callback(lib.hwloc_bitmap_free, binding)
        _check(lib.hwloc_get_cpubind, topology, binding, _CPUBIND_THREAD)
        count = lib.hwloc_bitmap_weight(binding)
        if count <= 0:
            raise Error("hwloc_failed", "hwloc returned an empty or infinite binding")
        affinity = []
        cpu = -1
        for _ in range(count):
            cpu = lib.hwloc_bitmap_next(binding, cpu)
            affinity.append(cpu)

        buffer, size = C.c_void_p(), C.c_int()
        _check(lib.hwloc_topology_export_xmlbuffer, topology, C.byref(buffer), C.byref(size), 0)
        if not buffer:
            raise Error("hwloc_failed", "hwloc returned no XML buffer")
        cleanup.callback(lib.hwloc_free_xmlbuffer, topology, buffer)
        if size.value <= 1:
            raise Error("hwloc_failed", "hwloc returned an empty XML buffer")
        # hwloc counts the terminating NUL in the length.
        return affinity, C.string_at(buffer, size.value - 1)


def _cpus(obj: ET.Element) -> list[int]:
    """Decode hwloc's high-to-low 32-bit hex blocks, including empty zero blocks."""
    cpus = []
    for block, raw in enumerate(reversed(obj.attrib["cpuset"].split(","))):
        word = int(raw or "0", 16)
        if not 0 <= word <= 0xFFFFFFFF:
            raise ValueError("invalid hwloc cpuset block")
        while word:
            bit = word & -word
            cpus.append(32 * block + bit.bit_length() - 1)
            word ^= bit
    return cpus


def _snapshot(xml: bytes, affinity: list[int]) -> dict:
    machine = ET.fromstring(xml).find("object[@type='Machine']")
    if machine is None or machine.find("info[@name='Backend'][@value='Linux']") is None:
        raise ValueError("missing Linux machine")
    info = {entry.get("name"): entry.get("value") for entry in machine.findall("info")}
    version = info.get("hwlocVersion")
    if not version:
        raise ValueError("missing hwlocVersion")

    # Allowlist the hardware fields. In particular, never persist the raw XML,
    # which may contain the hostname, DMI serials and process-specific metadata.
    cpus = _cpus(machine)
    visible = set(cpus)
    pus, cores, packages, nodes, models, caches = [], [], [], [], [], []
    for obj in machine.iter("object"):
        kind = obj.attrib["type"]
        if kind in {"Bridge", "PCIDev", "OSDev", "Misc"}:
            continue  # I/O and Misc objects have no CPU set.
        group = _cpus(obj)
        if not visible.issuperset(group):
            raise ValueError("object outside machine CPU set")
        if not group and kind in {"Machine", "Package", "Core"}:
            raise ValueError(f"empty {kind} CPU set")
        model = obj.find("info[@name='CPUModel']")
        if model is not None and model.get("value"):
            models.append({"cpus": group, "model": model.attrib["value"]})
        if kind == "PU":
            cpu = int(obj.attrib["os_index"])
            if group != [cpu]:
                raise ValueError("inconsistent PU index")
            pus.append(cpu)
        elif kind == "Core":
            cores.append(group)
        elif kind == "Package":
            packages.append(group)
        elif kind == "NUMANode":
            index = int(obj.attrib["os_index"])
            if not 0 <= index < 0xFFFFFFFF:
                raise ValueError("invalid NUMA node index")
            nodes.append({"os_index": index, "cpus": group})
        elif kind.startswith("L") and kind.endswith("Cache"):
            caches.append(
                {
                    "type": kind,
                    "cpus": group,
                    "size_bytes": int(obj.attrib["cache_size"]),
                }
            )
    if sorted(pus) != cpus or not visible.issuperset(affinity):
        raise ValueError("machine, processing units and worker binding disagree")
    if len({node["os_index"] for node in nodes}) != len(nodes):
        raise ValueError("duplicate NUMA node index")
    topology = {
        "schema": 1,
        "architecture": info.get("Architecture"),
        "cpus": cpus,
        "cpu_models": sorted(models, key=itemgetter("cpus", "model")),
        "packages": sorted(packages),
        "cores": sorted(cores),
        "numa_nodes": sorted(nodes, key=itemgetter("os_index")),
        "caches": sorted(caches, key=itemgetter("type", "cpus", "size_bytes")),
    }
    return binding(topology, affinity, version)


def binding(topology: dict, affinity: list[int], version: str) -> dict:
    """Derive locality for a Linux CPU mask, also when checking a saved observation."""
    bound = set(affinity)
    if topology["schema"] != 1 or not bound or not bound.issubset(topology["cpus"]):
        raise ValueError("invalid topology or affinity")
    unknown_model = bound.copy()
    bound_models = set()
    for model in topology["cpu_models"]:
        if not bound.isdisjoint(model["cpus"]):
            unknown_model.difference_update(model["cpus"])
            bound_models.add(model["model"])
    return {
        "version": version,
        "affinity": affinity,
        "cpu_model": bound_models.pop() if not unknown_model and len(bound_models) == 1 else None,
        "locality": {
            "cores": [core.copy() for core in topology["cores"] if not bound.isdisjoint(core)],
            "numa_nodes": [
                node["os_index"]
                for node in topology["numa_nodes"]
                if not bound.isdisjoint(node["cpus"])
            ],
        },
        "topology": topology,
        "topology_digest": digest(canonical(topology)),
    }


def collect() -> dict:
    """Return a fresh JSON-safe observation after worker placement.

    Raises praxic_evidence.store.Error if hwloc is unavailable or the observation
    is inconsistent. This neither sets affinity nor decides reuse or comparison.
    """
    if sys.platform != "linux" or not hasattr(os, "sched_getaffinity"):
        raise Error("hwloc_unavailable", "hwloc observation requires Linux sched_getaffinity")
    # An imported or synthetic topology can even be forced to report thissystem=1.
    for name in ("HWLOC_XMLFILE", "HWLOC_SYNTHETIC", "HWLOC_FSROOT", "HWLOC_CPUID_PATH"):
        if name in os.environ:
            raise Error("hwloc_failed", f"unset {name} to observe local hardware")
    lib = _library()
    try:
        before = sorted(os.sched_getaffinity(0))
        affinity, xml = _observe(lib)
        after = sorted(os.sched_getaffinity(0))
    except OSError as exc:
        raise Error("hwloc_failed", f"cannot observe worker binding: {exc}") from exc
    if before != affinity or after != affinity:
        raise Error("hwloc_failed", "worker binding changed or disagrees with Linux")
    try:
        return _snapshot(xml, affinity)
    except (ET.ParseError, KeyError, ValueError) as exc:
        raise Error("hwloc_failed", f"invalid hwloc topology: {exc}") from exc
