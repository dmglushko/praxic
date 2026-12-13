"""Create editable projects and manage a local library of packed starters."""

import argparse
import json
from pathlib import Path

from .config import PROFILES
from .presets import preset_catalog
from .starter_library import add_starter, list_starters, show_starter, verify_starter
from .starters import create_project

_TRUST = "SHA-256 checks integrity only. Review code and data before running."


def register(subparsers) -> None:
    parser = subparsers.add_parser("new", help="Create a runnable research project")
    parser.add_argument("directory", type=Path, help="New project directory")
    parser.add_argument("--preset", choices=tuple(preset_catalog()), help="Built-in preset (default generic)")
    parser.add_argument("--profile", choices=tuple(PROFILES), help="Built-in project profile (default research)")
    parser.add_argument("--library", type=Path, help="Local starter directory, requires --starter and --sha256")
    parser.add_argument("--starter", metavar="ID@VERSION", help="Exact library starter, without --preset or --profile")
    parser.add_argument("--sha256", help="Expected archive SHA-256")
    parser.add_argument("--json", action="store_true", help="Emit JSON")


def dispatch(args: argparse.Namespace) -> int:
    result = create_project(args.directory, preset=args.preset, profile=args.profile,
                            library=args.library, starter=args.starter, sha256=args.sha256)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        if args.starter:
            print(_TRUST)
        name = args.starter or result["preset"]
        print(f"Created {name} in {args.directory}. From that directory run")
        print(result["run"])
        print(result["review"])
    return 0


def register_library(subparsers) -> None:
    parser = subparsers.add_parser("starter", help="Share verified working starters offline", epilog=_TRUST)
    commands = parser.add_subparsers(dest="starter_cmd", required=True)
    for action, description in (
        ("list", "Discover starters and check local archive hashes"),
        ("add", "Add an explicitly packed self-contained project"),
        ("show", "Inspect preset, review protocol and file hashes"),
        ("verify", "Check an exact archive pin and project declarations"),
    ):
        command = commands.add_parser(action, help=description, epilog=_TRUST)
        command.add_argument("library", type=Path, help="Local starter directory")
        if action != "list":
            command.add_argument("starter", metavar="ID@VERSION", help="Exact starter, e.g. decay@1.0.0")
            command.add_argument("--sha256", required=True, help="Expected archive SHA-256")
        if action == "add":
            command.add_argument("archive", type=Path, help="Existing .praxic project archive")
        command.add_argument("--json", action="store_true", help="Emit JSON")


def dispatch_library(args: argparse.Namespace) -> int:
    action = args.starter_cmd
    if action == "list":
        rows = list_starters(args.library)
    elif action == "add":
        rows = [add_starter(args.library, args.starter, args.archive, sha256=args.sha256)]
    else:
        inspect = show_starter if action == "show" else verify_starter
        rows = [inspect(args.library, args.starter, sha256=args.sha256)]
    if args.json:
        print(json.dumps({"status": "ok", "starters": rows, "trust": _TRUST}, indent=2))
    else:
        for row in rows:
            print(f"{row['id']}@{row['version']}  {row['title']!a}  sha256 {row['sha256']}")
            if action == "show":
                print(json.dumps({key: row[key] for key in ("preset", "protocol", "files")}, indent=2))
        print(f"{action} OK ({len(rows)} starters). {_TRUST}")
    return 0
