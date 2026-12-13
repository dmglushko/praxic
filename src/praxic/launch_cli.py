"""Command line for trusted local script launches."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from ._cli_parser import ArgumentParser
from .config import load_config

def register(commands, *, saved_runs=False):
    for name in ("plan", "run"):
        run = name == "run"
        description = ("Launch a script and save its results." if run else
                       "Estimate new work. Adaptive experiments may give partial estimates.")
        kwargs = {}
        if run and saved_runs:
            kwargs.update(
                usage="%(prog)s SCRIPT --out NEW_DIR [options]\n"
                      "       %(prog)s status DIR [options]\n"
                      "       %(prog)s bundle DIR [options]",
                formatter_class=argparse.RawDescriptionHelpFormatter,
                epilog="Saved runs:\n"
                       "  %(prog)s status DIR    Check for missing or unbundled artifacts.\n"
                       "  %(prog)s bundle DIR    Link or copy artifacts into the run directory.\n"
                       "  Use status --help or bundle --help for more options.",
            )
        cmd = commands.add_parser(
            name, allow_abbrev=False, **kwargs,
            description=description + "\nOnly use trusted experiment_main scripts. "
                        "They run without sandboxing.",
        )
        cmd.add_argument("script", metavar="SCRIPT", help="Path to the experiment script")
        if run:
            cmd.add_argument("--out", required=True, metavar="NEW_DIR", help="Create this new run directory")
            cmd.add_argument("--cores", type=int, metavar="N", help="Request N CPU cores")
            cmd.add_argument("--max-new-stage-executions", type=int, metavar="N",
                             help="Cap new stage requests, each including its warmups and repeats")
        cmd.add_argument("--cache", "--cache-dir", metavar="DIR", help="Override the cache directory")
        cmd.add_argument("--max-branches", type=int, metavar="N", help="Limit the number of branches")
        cmd.add_argument("--select", action="append", metavar="NAME=LABEL", help="Select a choice (repeatable)")
        cmd.add_argument("--timeout", type=float, metavar="SECONDS", help="Limit script wall time")
        cmd.add_argument("--json", action="store_true", help="Print the result as JSON")


def main(argv: Sequence[str]) -> int:
    parser = ArgumentParser(prog="praxic")
    register(parser.add_subparsers(dest="command", required=True))
    return dispatch(parser.parse_args(argv))


def dispatch(args: argparse.Namespace) -> int:
    from .launch import plan_script, run_script

    options = vars(args).copy()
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
