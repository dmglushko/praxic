"""Command line for trusted local script launches."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .config import load_config
from .launch import plan_script, run_script


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="praxic")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "run"):
        cmd = commands.add_parser(name, allow_abbrev=False,
                                  description="Execute a trusted experiment_main script without sandboxing.")
        cmd.add_argument("script")
        cmd.add_argument("--json", action="store_true")
        cmd.add_argument("--cache", metavar="DIR")
        cmd.add_argument("--max-branches", type=int)
        cmd.add_argument("--select", action="append", metavar="NAME=LABEL")
        cmd.add_argument("--timeout", type=float, metavar="SECONDS")
        if name == "run":
            cmd.add_argument("--out", required=True, metavar="NEW_DIR")
            cmd.add_argument("--cores", type=int)
            cmd.add_argument("--max-new-stage-executions", type=int,
                             help="hard cap on new requests, each including its warmups and repeats")
    options = vars(parser.parse_args(argv))
    as_json = options.pop("json")
    plan = options.pop("command") == "plan"
    try:
        settings = load_config()
        if options["timeout"] is None:
            options["timeout"] = settings.get("launch.timeout_s")
        if not plan:
            if options["max_new_stage_executions"] is None:
                options["max_new_stage_executions"] = settings.get("launch.max_new_stage_executions")
            if options["cores"] is not None:
                settings.cores(options["cores"])
        result = (plan_script if plan else run_script)(**options)
    except (OSError, ValueError) as exc:
        result = {"ok": False, "status": "error", "error": str(exc)}
    if as_json:
        print(json.dumps(result, allow_nan=False))
    elif not result["ok"]:
        print(result["error"], file=sys.stderr)
    elif plan:
        print(f"{result['status']}, {result['branches']} branches, estimated {result['new']} new requests, "
              f"{result['cached']} cached, {result['shared']} shared")
        for warning in result.get("warnings", []):
            print(warning)
    else:
        print(f"{result['status']}, {result['branches']} branches, {result['executed']} executed, "
              f"{result['cached']} cached, {result['reused']} reused")
        print(result["report"])
    if not as_json and "budget_note" in result:
        print(result["budget_note"], file=sys.stderr)
    return 0 if result["ok"] else 1
