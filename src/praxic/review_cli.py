"""Review evidence from files without importing the execution engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .comparison import compare_runs
from .inspection import inspect_run
from .measurements import audit_measurements
from .review import review_methods, review_protocol
from .verification import verify


def _numeric_bound(value: str) -> int | float:
    try:
        return int(value)
    except ValueError:
        return float(value)


def register(sub) -> None:
    inspect_p = sub.add_parser("inspect", help="Summarize a report and trace possible downstream file dependencies")
    inspect_p.add_argument("run", type=Path)
    inspect_p.add_argument("--stage", help="Stage to trace by exact name")
    inspect_p.add_argument("--json", action="store_true")

    measure_p = sub.add_parser("measurements", help="Audit timing evidence from one or more saved runs")
    measure_p.add_argument("runs", type=Path, nargs="+")
    measure_p.add_argument("--json", action="store_true")

    compare_p = sub.add_parser("compare", help="Pair saved branches using explicit matching outputs")
    compare_p.add_argument("baseline", type=Path)
    compare_p.add_argument("candidate", type=Path)
    compare_p.add_argument("--metric", required=True, help="Numeric branch output")
    compare_p.add_argument("--match", nargs="+", required=True, help="Outputs that must match")
    compare_p.add_argument("--better", choices=("lower", "higher"), required=True)
    compare_p.add_argument("--json", action="store_true")

    review_p = sub.add_parser("review", help="Compare observed cost at a target quality or quality under a budget")
    review_p.add_argument("source", type=Path, help="Saved run or CSV file")
    review_p.add_argument("--protocol", type=Path, help="Complete versioned review declaration")
    review_p.add_argument("--match", nargs="+", help="Columns identifying the case and replicate")
    review_p.add_argument("--method", help="Method column (default: method)")
    review_p.add_argument("--baseline", help="Baseline method name")
    review_p.add_argument("--candidate", help="Candidate method name")
    review_p.add_argument("--progress", help="Numeric observation coordinate, such as iterations")
    review_p.add_argument("--quality", help="Quality column")
    review_p.add_argument("--better", choices=("lower", "higher"), help="Preferred quality direction")
    review_p.add_argument("--cost", help="Nonnegative cost column")
    bound = review_p.add_mutually_exclusive_group()
    bound.add_argument("--target", type=_numeric_bound, help="Quality threshold for comparing cost")
    bound.add_argument("--budget", type=_numeric_bound, help="Cost limit for comparing quality")
    review_p.add_argument("--json", action="store_true")

    verify_p = sub.add_parser("verify", help="Apply a JSON protocol to a saved experiment")
    verify_p.add_argument("run", type=Path, help="Run directory or report.json")
    verify_p.add_argument("protocol", type=Path, help="JSON file of numeric checks")
    verify_p.add_argument("--json", action="store_true", help="Emit machine-readable evidence")


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "inspect":
        result = inspect_run(args.run, stage=args.stage)
        if args.json:
            print(json.dumps(result, indent=2, allow_nan=False))
        else:
            print(f"{result['status'].upper()}  {len(result['branches'])} branches  {result['counts']}")
            print("Stages", ", ".join(result["stages"]))
            for issue in result["issues"]:
                print(f"  {issue}")
            if result["trace"]:
                for branch in result["trace"]["branches"]:
                    stages = [s["stage"] for s in branch["downstream"]]
                    print(f"  Branch {branch['index']}  downstream {stages}  file outputs {branch['outputs']}")
                print("Possible file dependencies only. Equal bytes can have different origins.")
        return 0 if result["status"] == "complete" else 3

    if args.command == "measurements":
        result = audit_measurements(*args.runs)
        if args.json:
            print(json.dumps(result, indent=2, allow_nan=False))
        else:
            print(result["status"].upper(), result["counts"])
            for issue in result["issues"]:
                print(f"  {issue}")
            for flag in result["flags"]:
                print(f"  {flag['kind']}  {flag.get('request_key') or ''}".rstrip())
        return 0 if result["status"] == "complete" else 3

    if args.command == "review":
        names = ("match", "method", "baseline", "candidate", "progress", "quality",
                 "cost", "better", "target", "budget")
        options = {name: getattr(args, name) for name in names}
        if args.protocol is not None:
            if any(value is not None for value in options.values()):
                raise ValueError("A review protocol cannot be overridden by individual options")
            result = review_protocol(args.source, args.protocol)
        else:
            options["method"] = args.method if args.method is not None else "method"
            missing = [k for k in names[:-2] if options[k] is None]
            if missing:
                raise ValueError("Supply --protocol or the missing options " + ", ".join("--" + k for k in missing))
            result = review_methods(args.source, **options)
        if args.json:
            print(json.dumps(result, indent=2, allow_nan=False))
        else:
            print(f"{result['status'].upper()}  {result['baseline']} -> {result['candidate']}  {result['metric']}")
            for issue in result["issues"]:
                print(f"  {issue}")
            for pair in result["pairs"]:
                field = "cost" if result["target"] is not None else "quality"
                values = [pair[k][field] if pair[k] else "unmet" for k in ("baseline", "candidate")]
                print(f"  {pair['match']}  {values[0]} -> {values[1]}  {pair['direction'] or ''}".rstrip())
        return {"comparable": 0, "unmet": 1, "incomplete": 3}[result["status"]]

    if args.command == "compare":
        comparison = compare_runs(args.baseline, args.candidate, metric=args.metric,
                                  match=args.match, better=args.better)
        if args.json:
            print(json.dumps(comparison, indent=2, allow_nan=False))
        else:
            print(comparison["status"].upper())
            for issue in comparison["issues"]:
                print(f"  {issue}")
            for pair in comparison["pairs"]:
                print(f"  {pair['baseline_index']} -> {pair['candidate_index']}  {pair['direction']}  "
                      f"{args.metric} {pair['baseline']} -> {pair['candidate']} (delta {pair['delta']})")
        return 0 if comparison["status"] == "comparable" else 3

    if args.command == "verify":
        evidence = verify(args.run, args.protocol)
        if args.json:
            print(json.dumps(evidence, indent=2, allow_nan=False))
        else:
            print(evidence["status"].upper())
            for reason in evidence["reasons"]:
                print(f"  {reason}")
            for check in evidence["checks"]:
                print(f"  {check['status']:10} {check['name']}")
                for reason in check["reasons"]:
                    print(f"    {reason}")
                for row in check["branches"]:
                    if row["status"] != "pass":
                        detail = row["reason"] or f"measured {row['measured']}, expected {check['op']} {check['value']}"
                        print(f"    branch {row['index']}: {detail}")
        return {"pass": 0, "fail": 1, "incomplete": 3}[evidence["status"]]

    raise ValueError(f"Unknown review command {args.command!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="praxic-review")
    register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    try:
        return dispatch(args)
    except (OSError, ValueError, RuntimeError, OverflowError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
