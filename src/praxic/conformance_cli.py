"""Command line for researcher module conformance suites."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .conformance import run_suite, validate_suite


def register(sub: Any) -> None:
    parser = sub.add_parser("conformance", help="Check a researcher module against published cases")
    commands = parser.add_subparsers(dest="conformance_cmd", required=True)
    for command, help_text in (
        ("validate", "Check the suite and fixtures without executing module code"),
        ("run", "Execute trusted module code locally without a sandbox"),
    ):
        child = commands.add_parser(command, help=help_text, description=help_text)
        child.add_argument("suite", type=Path, metavar="SUITE")
        if command == "run":
            child.add_argument("--expect-validation", metavar="SHA256",
                               help="Run only if the validation digest still matches")
        child.add_argument("--json", action="store_true", help="Print a machine-readable report")


def dispatch(args: argparse.Namespace) -> int:
    if args.conformance_cmd == "run":
        report = run_suite(args.suite, expected_validation=args.expect_validation)
    else:
        report = validate_suite(args.suite)
    if args.json:
        print(json.dumps(report, indent=2, allow_nan=False))
    else:
        print(f"{args.suite}  {report['status']}")
        if module := report.get("module"):
            print(f"{module['name']} {module['version']}")
            for item in module["files"]:
                print(f"  {item['path']}  sha256 {item['sha256']}")
        if "error" in report:
            print(report["error"])
        for case in report["cases"]:
            print(f"{case['name']}  {case['status']}")
            for key in ("expected", "measured"):
                if key in case:
                    print(f"  {key} {json.dumps(case[key])}")
            for failure in case.get("failures", []):
                print(f"  failed {failure}")
            if "error" in case:
                print(f"  {case['error']}")
    return {"valid": 0, "passed": 0, "invalid": 1, "failed": 1, "error": 2}[report["status"]]
