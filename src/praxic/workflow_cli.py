"""Command line interface for declarative workflows."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from ._launch_control import workflow_budget
from .cache import Cache
from .config import load_config
from ._evidence import WORKFLOW_DRIFT
from .workflow import _validate_selection, load_workflow, plan_workflow, run_workflow


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("workflow", help="Validate, plan or run a graph of researcher modules")
    commands = parser.add_subparsers(dest="workflow_cmd", required=True)
    split = commands.add_parser("split", help="Draft separate linked steps from one command per line")
    split.add_argument("path", type=Path, help="Text file with example commands")
    split.add_argument("--ordered", action="store_true", help="Examples run in order in the project root")
    split.add_argument("--in-place", action="append", default=[], metavar="STEP.PORT")
    suggest = commands.add_parser("suggest", help="Review a recipe or confirm its connections")
    suggest.add_argument("path", type=Path, help="Reviewed recipe JSON")
    suggest.add_argument("--accept", metavar="DIGEST", help="Publish new modules and workflow.json")
    for command in (split, suggest):
        command.add_argument("--root", type=Path, default=Path.cwd(), help="Project root (default cwd)")
    splice = commands.add_parser("splice", help="Insert a new node on a selected edge")
    splice.add_argument("path", type=Path)
    splice.add_argument("target", metavar="CONSUMER.PORT")
    splice.add_argument("node")
    splice.add_argument("module")
    splice.add_argument("inlet")
    splice.add_argument("outlet")
    splice.add_argument("--index", type=int)
    splice.add_argument("--save", action="store_true", help="Apply the explicit edit (default preview)")
    for name, help_text in (
        ("validate", "Check the graph and files without running modules"),
        ("plan", "Show connections, resources and sweep size"),
        ("run", "Execute trusted module code and save a report"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("path", type=Path, help="Workflow JSON file or directory containing workflow.json")
        command.add_argument("--json", action="store_true", help="Print machine-readable JSON")
        if name != "validate":
            command.add_argument("--config", type=Path, metavar="FILE",
                                 help="Use this project settings file (default: PRAXIC_CONFIG or ./praxic.json)")
            command.add_argument("--cache-dir", "--cache", type=Path, help="Cache for execution or probing")
            command.add_argument("--select", action="append", metavar="AXIS=LABEL",
                                 help="Inspect a partial run, repeat once per sweep axis")
        if name == "plan":
            command.add_argument("--probe-cache", action="store_true", help="Probe Python stages in a dry run")
        if name == "run":
            command.add_argument("-o", "--out", type=Path, required=True, help="New saved run directory")
            command.add_argument("--cores", type=int, help="Local core budget")
            command.add_argument("--keep-modules", action="store_true",
                                 help="Include linked source files and binaries in the saved run")
            command.add_argument("--require-cached", action="store_true", help="Fail on a cache miss")
            command.add_argument("--max-new-stage-executions", type=int,
                                 help="Limit new stage requests (zero permits cache hits only)")
            command.add_argument("--expect-settings", metavar="SHA256",
                                 help="Require the effective settings fingerprint returned by plan --json")
            command.add_argument("--expect-snapshot", metavar="ID",
                                 help="Require a reviewed impact snapshot ID and record impact")
            command.add_argument("--record-impact", action="store_true",
                                 help="Check declared files before and after the run and keep a snapshot")
            command.add_argument("--summary-only", action="store_true", help="Omit scalar rows from JSON")


def _parse_selection(pairs: list[str] | None) -> dict[str, str]:
    selection = {}
    for pair in pairs or ():
        axis, separator, label = pair.partition("=")
        if not axis or not separator:
            raise ValueError("--select requires AXIS=LABEL")
        if axis in selection:
            raise ValueError(f"--select: duplicate sweep {axis!r}")
        selection[axis] = label
    return selection


def _ignored_config(workflow_file: Path, config: Path | None) -> str | None:
    if config is not None or os.environ.get("PRAXIC_CONFIG") or os.environ.get("PRAXIC_NO_CONFIG") == "1":
        return None
    adjacent = workflow_file.with_name("praxic.json")
    default = Path("praxic.json")
    try:
        if not adjacent.is_file() or (default.is_file() and default.samefile(adjacent)):
            return None
    except OSError:
        # An inaccessible file outside the working directory should not block a launch.
        return None
    return (f"Ignoring {str(adjacent)!r}. Project settings default to the working directory. "
            "Review the file before selecting it with --config FILE.")


def _author(args):
    from ._evidence import load_json
    from .authoring import WorkflowDraft
    from .linking import apply_links, review_import, split_commands

    if args.workflow_cmd == "split":
        return split_commands(args.root, args.path.read_text(), ordered=args.ordered, in_place=args.in_place)
    if args.workflow_cmd == "suggest":
        recipe = load_json(args.path.read_bytes())
        if args.accept is not None:
            return {"saved": str(apply_links(args.root, recipe, args.accept))}
        return review_import(args.root, recipe)
    draft = WorkflowDraft.open(args.path)
    consumer, port = args.target.split(".")
    draft.add_node(args.node, args.module)
    draft.splice(consumer, port, args.node, args.inlet, args.outlet, index=args.index)
    if args.save:
        draft.save()
    return draft.data


def dispatch(args: argparse.Namespace) -> int:
    if args.workflow_cmd in ("split", "suggest", "splice"):
        try:
            print(json.dumps(_author(args), allow_nan=False, indent=2))
            return 0
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    effective = {}
    try:
        workflow = load_workflow(args.path)
        summary = f"{len(workflow.nodes)} nodes, {workflow.branches} branches"
        if args.workflow_cmd != "validate":
            # Validate before opening a cache, which can create directories.
            selection = _validate_selection(workflow, _parse_selection(args.select))
            settings = load_config(project=args.config)
            effective = {"profile": settings.get("profile"), "preset": settings.get("preset"),
                         "verify_hashes": settings.get("cache.verify_hashes"),
                         "settings_sha256": settings.fingerprint()}
            warning = _ignored_config(workflow.path, args.config)
            if warning:
                print(f"warning: {warning}", file=sys.stderr)
                effective["warnings"] = [warning]
        if args.workflow_cmd == "validate":
            data = {"status": "ok", "nodes": len(workflow.nodes), "branches": workflow.branches}
            lines = [f"Valid workflow ({summary})"]
        elif args.workflow_cmd == "plan":
            data = plan_workflow(workflow, select=selection, probe_cache=args.probe_cache, settings=settings,
                                 cache=settings.open_cache(args.cache_dir) if args.probe_cache else None)
            data["cores"] = settings.cores()
            data["max_branches"] = settings.get("execution.max_branches")
            if selection:
                summary = (f"{len(workflow.nodes)} nodes, {data['branches']} of {workflow.branches} branches "
                           f"selected {json.dumps(selection)}")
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
            if args.expect_settings is not None and effective["settings_sha256"] != args.expect_settings:
                raise ValueError("Effective settings changed. Check the plan before running again.")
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
            with workflow_budget(limit) as control:
                try:
                    report = run_workflow(workflow, cache_dir=args.cache_dir, out=args.out,
                                          cores=cores, require_cached=args.require_cached, settings=settings,
                                          record_impact=args.record_impact, select=selection,
                                          expected_snapshot=args.expect_snapshot, keep_modules=args.keep_modules)
                except RuntimeError:
                    # A parallel consumer may surface a wrapped failure from the producer.
                    if control is None or control.refusal is None:
                        raise
                    if args.json:
                        print(json.dumps({**effective, "status": "budget_exceeded", "error": control.refusal,
                                          "message": control.refusal, "out": str(args.out),
                                          "new_stage_executions": control.used, "max_new_stage_executions": limit}))
                    else:
                        print(f"error: {control.refusal}", file=sys.stderr)
                    return 1
            status = "failed" if any(not b.ok for b in report.branches) else (
                "partial" if report.selection or report.branch_limit is not None else "ok")
            data = {"status": status, "out": str(args.out), "branches": len(report.branches),
                    "cache_hits": report.cache_hits, "cache_misses": report.cache_misses,
                    "reused": report.reused, "max_new_stage_executions": limit,
                    "new_stage_executions": control.used if control else report.cache_misses}
            lines = []
            if not args.json:
                lines = ["  ".join(f"{k}={v}" for k, v in b.scalars.items()) for b in report.branches]
            elif not args.summary_only:
                data["rows"] = [b.scalars for b in report.branches]
            if selection:
                data.update(selection=selection, total_branches=workflow.branches)
                lines.append(f"Partial run ({len(report.branches)} of {workflow.branches} branches) "
                             f"selected {json.dumps(selection)}")
            if report.workflow_evidence:
                if report.workflow_evidence["status"] == "stable":
                    data["snapshot_id"] = report.workflow_evidence["snapshot_id"]
                else:
                    data.update(status="changed", error=WORKFLOW_DRIFT)
                    lines.append(WORKFLOW_DRIFT)
            lines.append(f"Saved {args.out} ({report.cache_hits} cache hits, {report.cache_misses} stages run)")
        data.update(effective)
        print(json.dumps(data, indent=2, allow_nan=False) if args.json else "\n".join(lines))
        return 1 if data.get("status") in {"failed", "changed"} else 0
    except (OSError, ValueError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({**effective, "status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1 if args.workflow_cmd == "validate" else 2
