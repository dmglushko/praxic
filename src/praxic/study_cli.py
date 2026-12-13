"""Manage local study notebooks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .study import (
    FILE_KINDS,
    KINDS,
    add_study_entry,
    create_study,
    inspect_study,
    study_status,
)
from .study_exchange import (
    inspect_study_pack,
    pack_study,
    restore_study,
    study_inventory,
)
from .study_merge import merge_studies, preview_study_merge


def register(subparsers) -> None:
    study = subparsers.add_parser("study", help="Record research notes and check evidence")
    actions = study.add_subparsers(dest="study_action", required=True)
    create = actions.add_parser("create", help="Start a notebook at the project root")
    add = actions.add_parser("add", help="Append an entry and snapshot its evidence")
    inspect = actions.add_parser("inspect", help="Read recorded entries and links")
    status = actions.add_parser("status", help="Check evidence for changes")
    merge = actions.add_parser("merge", help="Preview or combine two notebooks without copying evidence")
    merge.add_argument("left", type=Path)
    merge.add_argument("right", type=Path)
    mode = merge.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Compare the notebooks without writing")
    mode.add_argument("--out", type=Path, help="Name of a new merged notebook")
    merge.add_argument("--expect-preview", metavar="TOKEN", help="Require the exact notebooks previously reviewed")
    merge.add_argument("--json", action="store_true")
    pack = actions.add_parser("pack", help="Preview or create a study archive")
    pack.add_argument("notebook", type=Path)
    pack.add_argument("archive", type=Path, nargs="?")
    pack.add_argument("--dry-run", action="store_true", help="Show inventory without writing")
    pack.add_argument("--id", dest="entry_ids", action="append",
                      help="Share an entry and its outgoing links (repeatable, default all). "
                           "Add incoming observations explicitly.")
    pack.add_argument("--include", action="append", default=[], metavar="PATH",
                      help="Include bytes for this exact cited path (repeatable, default none)")
    verify = actions.add_parser("inspect-pack", help="Verify an archive and show its inventory")
    restore = actions.add_parser("restore", help="Verify and restore into a new directory")
    for action in (verify, restore):
        action.add_argument("archive", type=Path)
    restore.add_argument("directory", type=Path)
    for action in (pack, verify, restore):
        action.add_argument("--json", action="store_true")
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


def _show_scope(book):
    if book.get("scope") == "excerpt":
        print("Scope: excerpt. Incoming observations, including contradictions, may be missing.")
        print("Check incoming links with study inspect ORIGINAL --id ID. "
              "Repeat --id when packing or ask the sender for more context.")
    else:
        print("Scope: unrecorded. Earlier selections may be unknown.")
    print("'current' refers only to files and prerequisites. Coverage is unverified.")


def _exchange(args):
    if args.study_action == "inspect-pack":
        result = inspect_study_pack(args.archive)
    elif args.study_action == "restore":
        result = restore_study(args.archive, args.directory)
    elif args.dry_run:
        result = study_inventory(args.notebook, entry_ids=args.entry_ids, include=args.include)
    elif args.archive is None:
        raise ValueError("Supply an archive path or use --dry-run")
    else:
        result = pack_study(args.notebook, args.archive, entry_ids=args.entry_ids, include=args.include)
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
        return 0
    book = result["notebook"]
    print(repr(book["title"]), " source SHA-256", result["source_sha256"])
    _show_scope(book)
    print("Selected", *result["selected"])
    for entry in book["entries"]:
        state = result["source_status"][entry["id"]]
        print(entry["id"], entry["kind"], "at source", state["status"], repr(entry["text"]))
        for relation in ("supports", "contradicts", "depends_on"):
            if entry[relation]:
                print("  ", relation, "->", ", ".join(entry[relation]))
        for item in entry["files"]:
            print("  ", item["kind"], item["path"], "recorded", item["sha256"])
        for change in state["changes"]:
            print("  ", change["reason"], change["path"])
        if state["stale_dependencies"]:
            print("   stale dependencies", *state["stale_dependencies"])
    for item in result["files"]:
        print("included" if item["included"] else "omitted", item["path"],
              item["size"], item["sha256"] or "missing")
    return 0


def _merge(args):
    if args.dry_run:
        if args.expect_preview is not None:
            raise ValueError("--expect-preview requires --out")
        result = preview_study_merge(args.left, args.right)
    else:
        result = merge_studies(args.left, args.right, args.out, expected=args.expect_preview)
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        print(result["status"].upper(), repr(result["title"]), result["entry_count"], "entries")
        _show_scope(result)
        for group in ("left_only", "right_only", "identical"):
            print("  ", group.replace("_", " "), *result[group])
        for problem in result["conflicts"]:
            print("  ", problem)
        if args.dry_run:
            if result["status"] == "ready":
                print("Preview token", result["token"])
        else:
            print("Created", args.out, "  Evidence", result["evidence_status"])
            for change in result["changes"]:
                print("  ", change["entry_id"], change["path"], change["reason"])
    if result["status"] == "conflict":
        return 1
    return 3 if result.get("evidence_status") in ("stale", "unavailable") else 0


def dispatch(args: argparse.Namespace) -> int:
    action = args.study_action
    if action == "merge":
        return _merge(args)
    if action in ("pack", "inspect-pack", "restore"):
        return _exchange(args)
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
        _show_scope(result)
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
