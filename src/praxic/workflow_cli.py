"""Command line interface for declarative workflows."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ._launch_control import workflow_budget
from .cache import Cache
from .config import load_config
from .impact import snapshot_workflow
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
            command.add_argument("--max-new-stage-executions", type=int,
                                 help="Limit new stage requests (zero permits cache hits only)")
            command.add_argument("--record-impact", action="store_true",
                                 help="Check declared files before and after the run and keep a snapshot")
            command.add_argument("--summary-only", action="store_true", help="Omit scalar rows from JSON")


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
            limit = args.max_new_stage_executions
            if limit is None:
                limit = settings.get("launch.max_new_stage_executions")
            if limit is not None and limit < 0:
                raise ValueError("--max-new-stage-executions must be nonnegative")
            if args.out.exists() or args.out.is_symlink():
                raise ValueError(f"--out must be a new directory: {args.out} already exists")
            if Cache._resolve_root(settings.cache_path(args.cache_dir)).is_relative_to(args.out.resolve()):
                raise ValueError("Cache must be outside --out")
            before = snapshot_workflow(workflow.path) if args.record_impact else None
            with workflow_budget(limit) as control:
                try:
                    report = run_workflow(workflow, cache=settings.open_cache(args.cache_dir), out=args.out,
                                          cores=cores, require_cached=args.require_cached, settings=settings)
                except RuntimeError:
                    # A parallel consumer may surface a wrapped failure from the producer.
                    if control is None or control.refusal is None:
                        raise
                    if args.json:
                        print(json.dumps({"status": "budget_exceeded", "error": control.refusal,
                                          "message": control.refusal, "out": str(args.out),
                                          "new_stage_executions": control.used, "max_new_stage_executions": limit}))
                    else:
                        print(f"error: {control.refusal}", file=sys.stderr)
                    return 1
            status = "failed" if any(not b.ok for b in report.branches) else (
                "partial" if report.branch_limit is not None else "ok")
            data = {"status": status, "out": str(args.out), "branches": len(report.branches),
                    "cache_hits": report.cache_hits, "cache_misses": report.cache_misses,
                    "reused": report.reused, "max_new_stage_executions": limit,
                    "new_stage_executions": control.used if control else report.cache_misses}
            lines = []
            if not args.json:
                lines = ["  ".join(f"{k}={v}" for k, v in b.scalars.items()) for b in report.branches]
            elif not args.summary_only:
                data["rows"] = [b.scalars for b in report.branches]
            if before is not None:
                # A changed project is still worth inspecting. Never associate its
                # current files with results obtained from an earlier declaration.
                try:
                    unchanged = snapshot_workflow(workflow.path) == before
                except ValueError:
                    unchanged = False
                if unchanged:
                    with (args.out / "workflow-snapshot.json").open("x", encoding="utf-8") as file:
                        file.write(json.dumps(before, indent=2, allow_nan=False) + "\n")
                    data["snapshot_id"] = before["id"]
                else:
                    data["status"] = "changed"
                    data["error"] = "Declared files changed during execution. Check the saved run before reuse."
                    lines.append(data["error"])
            lines.append(f"Saved {args.out} ({report.cache_hits} cache hits, {report.cache_misses} stages run)")
        print(json.dumps(data, indent=2, allow_nan=False) if args.json else "\n".join(lines))
        return 1 if data.get("status") in {"failed", "changed"} else 0
    except (OSError, ValueError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1 if args.workflow_cmd == "validate" else 2
