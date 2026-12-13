"""Create and check a single saved-result citation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .citations import check_citation, cite_result


def register(subparsers) -> None:
    cite = subparsers.add_parser("cite", help="Share or check a single saved result")
    actions = cite.add_subparsers(dest="cite_action", required=True)
    create = actions.add_parser("create", help="Write a new citation file")
    check = actions.add_parser("check", help="Check a citation against a saved report")
    for action in (create, check):
        action.add_argument("run", type=Path)
        action.add_argument("--json", action="store_true")
    create.add_argument("--branch", type=int, required=True, help="Saved branch index")
    create.add_argument("--output", action="append", required=True, help="Literal field or index, repeat to descend")
    create.add_argument("--out", type=Path, required=True)
    check.add_argument("citation", type=Path)


def dispatch(args: argparse.Namespace) -> int:
    if args.cite_action == "create":
        citation = cite_result(args.run, branch=args.branch, output=args.output)
        data = json.dumps(citation, indent=2, allow_nan=False)
        try:
            with args.out.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(data + "\n")
        except OSError:
            raise ValueError("Cannot write citation. Supply a new file in a writable directory") from None
        print(data if args.json else f"CREATED  {citation['coverage']}  {citation['report_sha256']}")
        return 0
    result = check_citation(args.run, args.citation)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["status"].upper(), result.get("coverage", ""), *result["issues"])
    return {"verified": 0, "mismatch": 1, "incomplete": 3}[result["status"]]
