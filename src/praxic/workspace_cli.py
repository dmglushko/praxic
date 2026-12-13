"""List local Praxic documents without loading a project."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .workspace import KINDS, scan_workspace


def register(subparsers) -> None:
    parser = subparsers.add_parser("workspace", help="Browse local Praxic documents")
    actions = parser.add_subparsers(dest="workspace_action", required=True)
    listing = actions.add_parser("list", help="Index JSON files without executing code")
    listing.add_argument("root", type=Path)
    listing.add_argument("--kind", choices=KINDS)
    listing.add_argument("--max-files", type=int, default=1000, help="JSON candidates to read (default 1000)")
    listing.add_argument("--max-depth", type=int, default=8, help="Maximum depth, with root files at 0 (default 8)")
    listing.add_argument("--json", action="store_true")


def dispatch(args: argparse.Namespace) -> int:
    result = scan_workspace(args.root, max_files=args.max_files, max_depth=args.max_depth)
    if args.kind:
        result["items"] = [item for item in result["items"] if item["kind"] == args.kind]
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        for item in result["items"]:
            counts = " ".join(f"{key}={value}" for key, value in item["summary"].items())
            print(item["kind"], item["path"], item["title"], counts, sep="  ")
        if result["skipped_count"]:
            print(f"{result['skipped_count']} entries skipped. Use --json to see paths and reasons.")
        for issue in result["diagnostics"]:
            print(f"Warning [{issue['code']}] {issue['path']}: {issue['message']}")
        if result["diagnostics_omitted"]:
            print(f"{result['diagnostics_omitted']} additional warnings omitted")
        print(f"{len(result['items'])} documents, {result['scanned']} JSON files scanned"
              + (" (truncated)" if result["truncated"] else ""))
    return 0
