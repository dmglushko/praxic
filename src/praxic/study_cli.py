"""Manage local study notebooks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .study import FILE_KINDS, KINDS, add_study_entry, create_study, inspect_study, study_status


def register(subparsers) -> None:
    study = subparsers.add_parser("study", help="Record research notes and check evidence")
    actions = study.add_subparsers(dest="study_action", required=True)
    create = actions.add_parser("create", help="Start a notebook at the project root")
    add = actions.add_parser("add", help="Append an entry and snapshot its evidence")
    inspect = actions.add_parser("inspect", help="Read recorded entries and links")
    status = actions.add_parser("status", help="Check evidence for changes")
    for action in (create, add, inspect, status):
        action.add_argument("notebook", type=Path)
        action.add_argument("--json", action="store_true")
    create.add_argument("--title", required=True)
    create.add_argument("--overwrite", action="store_true", help="Replace an existing notebook")
    add.add_argument("entry_id")
    add.add_argument("kind", choices=KINDS)
    add.add_argument("text")
    add.add_argument("--file", nargs=2, action="append", default=[], metavar=("KIND", "PATH"),
                     help=f"Relative to the notebook, repeatable. Kinds: {', '.join(FILE_KINDS)}")
    for link in ("supports", "contradicts", "depends-on"):
        add.add_argument("--" + link, action="append", default=[], metavar="ID")
    for action in (inspect, status):
        action.add_argument("--id", dest="entry_id")
        action.add_argument("--kind", choices=KINDS)


def dispatch(args: argparse.Namespace) -> int:
    action = args.study_action
    if action == "create":
        result = create_study(args.notebook, args.title, overwrite=args.overwrite)
    elif action == "add":
        result = add_study_entry(args.notebook, args.entry_id, args.kind, args.text, files=args.file,
                                 supports=args.supports, contradicts=args.contradicts, depends_on=args.depends_on)
    else:
        query = inspect_study if action == "inspect" else study_status
        result = query(args.notebook, entry_id=args.entry_id, kind=args.kind)
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    elif action == "create":
        print(f"Created {args.notebook}  {result['title']}")
    elif action == "add":
        print(f"Added {result['kind']}  {result['id']}")
    else:
        print(result["title"], result.get("status", ""))
        for item in result["entries"]:
            print(item["id"], item["kind"], item.get("status", ""), item["text"])
            for file in item["files"]:
                print("  ", file["kind"], file["path"], file["sha256"])
            for relation, sources in item["incoming"].items():
                if item[relation]:
                    print("  ", relation, "->", ", ".join(item[relation]))
                if sources:
                    print("  ", relation, "<-", ", ".join(sources))
            for index in item.get("changes", []):
                change = result["changes"][index]
                print(f"  {change['entry_id']}  {change['path']}  {change['reason']}  "
                      f"{change['sha256']} -> {change['actual_sha256'] or '?'}")
    return 1 if result.get("status") == "stale" else 0
