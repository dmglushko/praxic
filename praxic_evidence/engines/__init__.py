"""Portable command graphs for the local runner and saved manager receipts.

local.py runs a plan. The payload command is a separate process and is
responsible for recording its observations and checking reuse. receipts.py
still checks saved receipts from retired workflow manager adapters, offline.
Only submit trusted plans: argv is executable code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path

from ..store import parse


@dataclass(frozen=True)
class Node:
    id: str
    argv: tuple[str, ...]
    deps: tuple[str, ...] = ()


@dataclass(frozen=True)
class Plan:
    run_dir: Path
    jobs: int
    nodes: tuple[Node, ...]


ID_PATTERN = r"[a-z][a-z0-9_]{0,62}"


def valid_id(name: str) -> bool:
    return isinstance(name, str) and re.fullmatch(ID_PATTERN, name) is not None


def read_plan(path: str | Path) -> Plan:
    """Check a trusted JSON plan and return its nodes in dependency order."""
    return parse_plan(Path(path).read_bytes())


def parse_plan(blob: bytes) -> Plan:
    """Validate a saved plan without opening the original working directory."""
    data = parse(blob)
    if not isinstance(data, dict) or set(data) != {"version", "run_dir", "jobs", "nodes"}:
        raise ValueError("Expected version, run_dir, jobs and nodes")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("Unsupported plan version")
    directory, jobs, rows = data["run_dir"], data["jobs"], data["nodes"]
    if not isinstance(directory, str) or not Path(directory).is_absolute() or "\0" in directory:
        raise ValueError("Expected an absolute run directory")
    if type(jobs) is not int or jobs < 1:
        raise ValueError("Expected a positive job limit")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected at least one node")
    nodes = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "argv", "deps"}:
            raise ValueError("Expected id, argv and deps for every node")
        name, argv, deps = row["id"], row["argv"], row["deps"]
        if not valid_id(name):
            raise ValueError(f"Invalid node ID {name!r}")
        if name in nodes:
            raise ValueError(f"Duplicate node {name}")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(s, str) and "\0" not in s for s in argv)
            or not Path(argv[0]).is_absolute()
        ):
            raise ValueError(f"Expected argv with an absolute executable for {name}")
        if (
            not isinstance(deps, list)
            or not all(isinstance(d, str) for d in deps)
            or len(set(deps)) != len(deps)
        ):
            raise ValueError(f"Expected distinct dependency IDs for {name}")
        nodes[name] = Node(name, tuple(argv), tuple(deps))
    for node in nodes.values():
        for dep in node.deps:
            if dep not in nodes:
                raise ValueError(f"Unknown dependency {dep} for {node.id}")
    order = TopologicalSorter({k: v.deps for k, v in nodes.items()}).static_order()
    return Plan(Path(directory), jobs, tuple(nodes[k] for k in order))
