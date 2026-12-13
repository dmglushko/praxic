"""CLI for passive workflow comparisons."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .impact import compare_workflow, snapshot_workflow


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("impact", help="Check what a workflow edit could affect before running")
    commands = parser.add_subparsers(dest="impact_cmd", required=True)
    save = commands.add_parser("snapshot", help="Save declared workflow identities to a new file")
    check = commands.add_parser("check", help="Compare a workflow with a saved snapshot")
    for command in (save, check):
        command.add_argument("workflow", type=Path, help="Workflow JSON file or directory")
        command.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    save.add_argument("--out", "-o", type=Path, required=True, help="New snapshot file")
    check.add_argument("snapshot", type=Path, help="Previous snapshot file")
    check.add_argument("--max-files", type=int, help="Workspace JSON file limit (default 1000, maximum 20000)")
    check.add_argument("--workspace", type=Path, metavar="DIR",
                       help="Find saved results, exports and study entries that may need review")


def _summary(report: dict) -> str:
    lines = ["Potential impact only. Cache hits and misses are unknown.",
             f"Original: {report['original']['id']}", f"Current:  {report['current']['id']}",
             f"Branches: {report['original']['branches']} -> {report['current']['branches']}"]
    if not report["changed"]:
        lines.append("No declared changes.")
    for key, names in report["changes"].items():
        if names:
            lines.append(f"Changed {key}: {', '.join(names)}")
    for node, causes in report["direct"].items():
        lines.append(f"Direct {node}: {', '.join(causes)}")
    lines.append("Downstream: " + (", ".join(report["downstream"]) or "none"))
    for group in ("affected", "unaffected"):
        for key, names in report[group].items():
            lines.append(f"{group.capitalize()} {key}: {', '.join(names) or 'none'}")
    if "workspace" in report:
        from ._workspace_impact import describe, scan_summary

        evidence = report["workspace"]
        lines.append(scan_summary(evidence))
        for i, row in enumerate(evidence["review"], 1):
            kind, target, reason = describe(row, evidence["review"])
            lines.append(f"  {i}. {kind}  {target}  ({reason})")
        for d in evidence["diagnostics"][:8]:
            lines.append(f"  {d['path']}: {d['message']}")
        if len(evidence["diagnostics"]) > 8:
            lines.append("  More diagnostics available with --json.")
    return "\n".join(lines)


def dispatch(args: argparse.Namespace) -> int:
    try:
        if args.impact_cmd == "snapshot":
            data = snapshot_workflow(args.workflow)
            with args.out.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(data, indent=2, allow_nan=False) + "\n")
            summary = f"Saved snapshot {data['id']} ({len(data['nodes'])} nodes, {data['branches']} branches)"
        else:
            data = compare_workflow(args.workflow, args.snapshot, workspace=args.workspace, max_files=args.max_files)
            summary = _summary(data)
    except (OSError, ValueError) as exc:
        if isinstance(exc, FileExistsError):
            error = "Snapshot destination already exists. Choose a new file."
        elif isinstance(exc, OSError):
            error = "Cannot write snapshot file."
        else:
            error = str(exc)
        if args.json:
            print(json.dumps({"status": "error", "error": error}))
        else:
            print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(data, indent=2, allow_nan=False) if args.json else summary)
    return 0
