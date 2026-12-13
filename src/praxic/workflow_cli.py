"""Command line interface for declarative workflows."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import load_config
from .workflow import load_workflow, plan_workflow, run_workflow


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("workflow", help="Validate, plan or run a graph of researcher modules")
    commands = parser.add_subparsers(dest="workflow_cmd", required=True)
    for name, help_text in (
        ("validate", "Check the graph and files without running modules"),
        ("plan", "Show connections, resources and sweep size"),
        ("run", "Execute trusted module code and save a report"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("path", type=Path, help="Workflow JSON file or directory containing workflow.json")
        command.add_argument("--json", action="store_true", help="Print machine-readable JSON")
        if name != "validate":
            command.add_argument("--cache-dir", type=Path, help="Cache for execution or probing")
        if name == "plan":
            command.add_argument("--probe-cache", action="store_true", help="Probe Python stages in a dry run")
        if name == "run":
            command.add_argument("-o", "--out", type=Path, required=True, help="New saved run directory")
            command.add_argument("--cores", type=int, help="Local core budget")
            command.add_argument("--require-cached", action="store_true", help="Fail on a cache miss")


def dispatch(args: argparse.Namespace) -> int:
    try:
        workflow = load_workflow(args.path)
        summary = f"{len(workflow.nodes)} nodes, {workflow.branches} branches"
        if args.workflow_cmd == "validate":
            data = {"status": "ok", "nodes": len(workflow.nodes), "branches": workflow.branches}
            lines = [f"Valid workflow ({summary})"]
        elif args.workflow_cmd == "plan":
            settings = load_config()
            data = plan_workflow(workflow, probe_cache=args.probe_cache, settings=settings,
                                 cache=settings.open_cache(args.cache_dir) if args.probe_cache else None)
            data["cores"] = settings.cores()
            data["max_branches"] = settings.get("execution.max_branches")
            lines = [summary, "Order: " + " -> ".join(workflow.order)]
            for name, spec in workflow.inputs.items():
                lines.append(f"  inputs.{name} = {spec['path']} ({spec['type']})")
            for edge in workflow.edges:
                lines.append(f"  {edge['from']} -> {edge['to']} ({edge['type']})")
            for name, node in data["nodes"].items():
                lines.append(f"  {name} = {node['module']}@{node['version']} resources={node['resources']}")
            for section in ("sweeps", "labels", "artifacts", "metrics"):
                if data[section]:
                    lines.append(f"{section}: {json.dumps(data[section])}")
            if args.probe_cache:
                probe = data["cache"]
                lines.append(f"{probe['cached']} cached, {probe['new']} new, {probe['shared']} shared")
                lines.extend(probe["warnings"])
        else:
            settings = load_config()
            cores = settings.cores(args.cores)
            report = run_workflow(workflow, cache=settings.open_cache(args.cache_dir), out=args.out,
                                  cores=cores, require_cached=args.require_cached, settings=settings)
            status = "failed" if any(not b.ok for b in report.branches) else (
                "partial" if report.branch_limit is not None else "ok")
            data = {"status": status, "out": str(args.out), "branches": len(report.branches),
                    "cache_hits": report.cache_hits, "cache_misses": report.cache_misses,
                    "reused": report.reused, "rows": [b.scalars for b in report.branches]}
            lines = ["  ".join(f"{k}={v}" for k, v in row.items()) for row in data["rows"]]
            lines.append(f"Saved {args.out} ({report.cache_hits} cache hits, {report.cache_misses} stages run)")
        print(json.dumps(data, indent=2, allow_nan=False) if args.json else "\n".join(lines))
        return 1 if data.get("status") == "failed" else 0
    except (OSError, ValueError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1 if args.workflow_cmd == "validate" else 2
