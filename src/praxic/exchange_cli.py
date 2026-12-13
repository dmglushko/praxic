"""Command line for offline cache exchange."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import load_config
from .exchange import export_exchange, import_exchange, verify_exchange


def register(subparsers) -> None:
    parser = subparsers.add_parser("exchange", help="Transfer trusted cached results offline")
    actions = parser.add_subparsers(dest="exchange_cmd", required=True)
    for name, help_text in (
        ("export", "Copy selected results to a new directory"),
        ("verify", "Inspect and hash the exchange without opening a cache"),
        ("import", "Verify and add trusted results to a local cache"),
    ):
        action = actions.add_parser(name, help=help_text)
        action.add_argument("directory", type=Path)
        action.add_argument("--json", action="store_true")
        if name != "verify":
            action.add_argument("--cache-dir", type=Path)
        if name == "export":
            selection = action.add_mutually_exclusive_group(required=True)
            selection.add_argument("--key", action="append", help="Request key or unique prefix (repeatable)")
            selection.add_argument("--all", action="store_true", help="Export all hashed requests")


def dispatch(args: argparse.Namespace) -> int:
    try:
        if args.exchange_cmd == "export":
            cache = load_config().open_cache(args.cache_dir, existing=True)
            result = export_exchange(cache, args.directory, args.key or (), all_requests=args.all)
        elif args.exchange_cmd == "verify":
            result = verify_exchange(args.directory)
        else:
            result = import_exchange(load_config().cache_path(args.cache_dir), args.directory)
    except (OSError, ValueError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        print(f"{len(result['request_keys'])} requests, {result['objects']} objects, {result['size_bytes']} bytes")
        if "imported" in result:
            print(f"{result['imported']} imported, {result['reused']} already present")
        for key in result["request_keys"]:
            print(key)
    return 0
