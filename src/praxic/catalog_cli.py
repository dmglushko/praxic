"""Command line for offline module catalogs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .catalog import (
    add_module,
    list_modules,
    lock_modules,
    restore_modules,
    verify_modules,
)
from .catalog_exchange import inspect_catalog_pack, pack_catalog, unpack_catalog

_TRUST = "Hashes check integrity only. Trust the lock source and review code before execution."


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("catalog", help="Share and pin local module packs offline", epilog=_TRUST)
    commands = parser.add_subparsers(dest="catalog_cmd", required=True)
    add = commands.add_parser("add", help="Contribute a module folder or pack")
    listing = commands.add_parser("list", help="Discover compatible modules")
    lock = commands.add_parser("lock", help="Pin exact versions in a new lockfile")
    restore = commands.add_parser("restore", help="Unpack a lock into a new directory")
    verify = commands.add_parser("verify", help="Check installed files before execution")
    pack = commands.add_parser("pack", help="Bundle a lock and its selected catalog archives")
    inspect = commands.add_parser("inspect-pack", help="Check a catalog bundle and show its SHA-256")
    unpack = commands.add_parser("unpack", help="Check a trusted digest and unpack a catalog bundle")
    for command in (add, listing, lock, restore, verify, pack, inspect, unpack):
        command.epilog = _TRUST
        command.add_argument("--json", action="store_true", help="Print JSON")
        if command in (add, listing, lock, restore, pack):
            command.add_argument("catalog", type=Path, help="Local catalog directory")
    pack.add_argument("lockfile", type=Path)
    for command in (pack, inspect, unpack):
        command.add_argument("archive", type=Path)
    unpack.add_argument("new_dir", type=Path)
    unpack.add_argument("--sha256", required=True, help="Trusted SHA-256 of the entire bundle")
    add.add_argument("source", type=Path, help="Module folder or pack archive")
    for field in ("name", "category", "version"):
        listing.add_argument("--" + field, help=f"Exact {field}")
    listing.add_argument("--input-type", help="Accepts an upstream output of this type")
    listing.add_argument("--output-type", help="Produces an output for a downstream input of this type")
    lock.add_argument("selections", nargs="+", metavar="NAME@VERSION")
    lock.add_argument("-o", "--output", required=True, type=Path)
    for command in (restore, verify):
        command.add_argument("lockfile", type=Path)
        command.add_argument("directory", type=Path, help="Modules directory")


def dispatch(args: argparse.Namespace) -> int:
    cmd = args.catalog_cmd
    try:
        if cmd == "pack":
            result = pack_catalog(args.catalog, args.lockfile, args.archive)
        elif cmd == "inspect-pack":
            result = inspect_catalog_pack(args.archive)
        elif cmd == "unpack":
            result = unpack_catalog(args.archive, args.new_dir, sha256=args.sha256)
        elif cmd == "list":
            result = {"modules": list_modules(
                args.catalog, name=args.name, category=args.category, version=args.version,
                input_type=args.input_type, output_type=args.output_type,
            )}
        elif cmd == "add":
            result = {"modules": [add_module(args.catalog, args.source)]}
        elif cmd == "lock":
            result = {"modules": lock_modules(args.catalog, args.selections, args.output)["modules"]}
        elif cmd == "restore":
            result = {"modules": restore_modules(args.catalog, args.lockfile, args.directory)["modules"]}
        else:
            result = {"modules": verify_modules(args.lockfile, args.directory)["modules"]}
    except (OSError, ValueError, RuntimeError) as exc:
        if args.json:
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"status": "ok", **result, "trust": _TRUST}, indent=2, allow_nan=False))
    else:
        rows = result["modules"]
        for row in rows:
            print(f"{row['name']}@{row['version']}  sha256 {row['archive_sha256']}")
            if "inputs" in row:
                inputs = ", ".join(row["inputs"].values()) or "-"
                outputs = ", ".join(row["outputs"].values()) or "-"
                print(f"  {row['category']!a}  {inputs} -> {outputs}")
        if "sha256" in result:
            print(f"Catalog pack SHA-256 {result['sha256']}")
        print(f"{cmd} OK ({len(rows)} modules). {_TRUST}")
    return 0
