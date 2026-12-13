"""Offline project handoffs."""

import json
import sys
from pathlib import Path

from .project import inspect_project, pack_project, project_inventory, restore_project


def register(subparsers) -> None:
    parser = subparsers.add_parser("project", help="Share a workflow and its declared files offline")
    actions = parser.add_subparsers(dest="project_cmd", required=True)
    pack = actions.add_parser("pack", help="Write a new project archive")
    pack.add_argument("workflow", type=Path, help="Workflow file or directory")
    target = pack.add_mutually_exclusive_group(required=True)
    target.add_argument("-o", "--output", type=Path, help="New archive")
    target.add_argument("--dry-run", action="store_true", help="Preview exactly which files would be included")
    pack.add_argument("--include-inputs", action="store_true", help="Embed raw data (default hashes only)")
    pack.add_argument("--protocol", type=Path, help="Review protocol JSON")
    pack.add_argument("--settings", type=Path, metavar="PATH", help="Include project settings as praxic.json")
    pack.add_argument("--preset", help="Built-in preset name or local preset JSON")
    inspect = actions.add_parser("inspect", help="Check integrity and list declared files")
    restore = actions.add_parser("restore", help="Verify and restore to a new directory")
    for action in (inspect, restore):
        action.add_argument("archive", type=Path)
    restore.add_argument("directory", type=Path)
    restore.add_argument("--input", action="append", default=[], metavar="NAME=PATH",
                         help="Supply an omitted input by workflow name (repeatable)")
    for action in (pack, inspect, restore):
        action.add_argument("--json", action="store_true", help="Print machine-readable inventory")


def dispatch(args) -> int:
    try:
        if args.project_cmd == "pack":
            options = dict(include_inputs=args.include_inputs, protocol=args.protocol,
                           preset=args.preset, settings=args.settings)
            index = (project_inventory(args.workflow, **options) if args.dry_run else
                     pack_project(args.workflow, args.output, **options))
        elif args.project_cmd == "restore":
            inputs = {}
            for item in args.input:
                name, _, path = item.partition("=")
                if not name or not path or name in inputs:
                    raise ValueError("use --input NAME=PATH once per omitted input")
                inputs[name] = path
            index = restore_project(args.archive, args.directory, inputs=inputs)
        else:
            index = inspect_project(args.archive)
    except (OSError, ValueError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(dict(index, status="ok", publisher_verified=False), indent=2))
    else:
        for record in index["files"]:
            state = "included" if record["included"] else ("supplied" if args.project_cmd == "restore" else "omitted")
            label = record.get("input", record["role"])
            print(f"{state:9} {label:12} {record['size']:10} {record['sha256']}  {record['path']}")
        print("Integrity checks do not authenticate the publisher. Review the code before running.")
    return 0
