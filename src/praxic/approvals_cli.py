"""Local operator commands for the optional jobs service."""

import argparse
import json
from pathlib import Path

from .approvals import _TRUST, check_approval, prepare_approval, preview_approval


def register(subparsers) -> None:
    parser = subparsers.add_parser("approval", help="Prepare or check local job approvals", epilog=_TRUST)
    commands = parser.add_subparsers(dest="approval_cmd", required=True)
    preview = commands.add_parser("preview", help="List and hash the files needed for a workflow")
    preview.add_argument("workflow", type=Path)
    prepare = commands.add_parser("prepare", help="Copy a declared workflow and pin its files", epilog=_TRUST)
    prepare.add_argument("workflow", type=Path)
    prepare.add_argument("--out", type=Path, required=True, help="New private directory")
    prepare.add_argument("--name", required=True, help="Job identifier")
    prepare.add_argument("--include-inputs", action="store_true", help="Allow copying declared raw data files")
    prepare.add_argument("--expect-inventory", help="Require a SHA-256 from the preview")
    prepare.add_argument("--cores", type=int, default=1, help="Cores per run (default 1)")
    prepare.add_argument("--timeout", type=float, default=60, help="Seconds per run (default 60)")
    prepare.add_argument("--max-new-stage-executions", type=int, default=0, help="Per run (default 0)")
    prepare.add_argument("--max-plans", type=int, default=1, help="Total plan requests (default 1)")
    prepare.add_argument("--max-runs", type=int, default=0, help="Total executions (default 0)")
    check = commands.add_parser("check", help="Verify a manifest and its pins without running jobs", epilog=_TRUST)
    check.add_argument("manifest", type=Path)
    for command in (preview, prepare, check):
        command.add_argument("--json", action="store_true", help="Emit JSON")


def dispatch(args: argparse.Namespace) -> int:
    if args.approval_cmd == "preview":
        result = preview_approval(args.workflow)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            for file in result["files"]:
                print(f"{file['role']:10} {file['size']:>12,} bytes  {file['path']!a}")
            print(f"Inventory SHA-256  {result['inventory_sha256']}")
            print(result["trust"])
        return 0
    if args.approval_cmd == "prepare":
        result = prepare_approval(args.workflow, out=args.out, name=args.name, include_inputs=args.include_inputs,
                                  cores=args.cores, timeout=args.timeout,
                                  max_new_stage_executions=args.max_new_stage_executions,
                                  max_plans=args.max_plans, max_runs=args.max_runs,
                                  expected_inventory=args.expect_inventory)
    else:
        result = check_approval(args.manifest)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Verified {result['manifest']!a}")
        for row in result["jobs"]:
            print("{job} ({kind}), {file_count} files, {cores} cores, {timeout}s, "
                  "{max_new_stage_executions} new stages per run, "
                  "{max_plans} plans, {max_runs} runs".format(**row))
        for path in result.get("inputs", []):
            print(f"Copied raw input {path!a}")
        print(result["trust"])
    return 0
