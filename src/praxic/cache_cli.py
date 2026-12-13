"""Command-line access to the cache and local commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ._cli_parser import ArgumentParser, check_version, version_text
from . import catalog_cli, conformance_cli, exchange_cli, module_cli
from ._format import format_bytes as _format_bytes
from .cache import Artifact, Cache
from .config import load_config
from .hashing import blake3_file, blake3_version
from .stages import Stage


def register(sub, cache_type: type[Cache] = Cache) -> None:
    catalog_cli.register(sub)
    conformance_cli.register(sub)
    exchange_cli.register(sub)
    module_cli.register(sub)
    cache_p = sub.add_parser("cache", help="Inspect or clean the stage cache")
    cache_p.add_argument("--cache-dir", "--cache", default=None, help=f"Cache directory (default: {cache_type.env_prefix}DIR or {cache_type.default_root})")
    cache_p.add_argument(
        "--lock-mode",
        default=None,
        choices=["flock", "lockfile", "none"],
        help=f"Override cache lock mode (default: cache .lock_mode marker, {cache_type.env_prefix}LOCK_MODE, or flock)",
    )
    cache_sub = cache_p.add_subparsers(dest="cache_cmd", required=True)

    cache_status = cache_sub.add_parser("status", help="Show cache disk usage and entry counts")

    clean_p = cache_sub.add_parser("clean", help="Remove temporary files and/or evict cached objects")
    group = clean_p.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="Remove all cached objects and request metadata")
    group.add_argument("--max-gb", type=float, default=None, help="Trim cache objects via LRU down to this size (GiB)")

    inspect_p = cache_sub.add_parser("inspect", help="Show provenance metadata for cached entries")
    inspect_p.add_argument("prefix", nargs="?", default="", help="Optional request_key or content_id hex prefix")

    for action in (cache_status, clean_p, inspect_p):
        action.add_argument("--cache-dir", "--cache", default=argparse.SUPPRESS, help="Cache directory")

    hash_p = sub.add_parser("hash", help="Compute BLAKE3 hex digest of one or more files")
    hash_p.add_argument("files", nargs="+", type=Path, help="Files to hash")

    exec_p = sub.add_parser("exec", help="Run one cached executable with file inputs and outputs")
    exec_p.add_argument("executable", help="Program name or path")
    exec_p.add_argument("--input", action="append", default=[], metavar="NAME=PATH", help="File passed as --NAME PATH")
    exec_p.add_argument("--positional", action="append", default=[], metavar="PATH", help="Positional file input")
    exec_p.add_argument("--setting", action="append", default=[], metavar="NAME=VALUE", help="Literal string passed as --NAME VALUE")
    exec_p.add_argument("--output", action="append", default=[], metavar="NAME=.EXT", help="Named output (default: out=.bin)")
    exec_p.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="Explicit environment override")
    exec_p.add_argument("--cache-dir", "--cache", default=None)
    mode = exec_p.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true")
    mode.add_argument("--require-cached", action="store_true")
    exec_p.add_argument("--json", action="store_true")


def _entries(values: list[str]) -> dict[str, str]:
    result = {}
    for item in values:
        name, sep, value = item.partition("=")
        if not sep or not name or name.startswith("-") or name in result:
            raise ValueError(f"Expected a distinct NAME=VALUE entry, got {item!r}")
        result[name] = value
    return result


def _exec(args: argparse.Namespace, cache_type: type[Cache]) -> int:
    inputs = _entries(args.input)
    settings = _entries(args.setting)
    outputs = _entries(args.output) if args.output else {"out": ".bin"}
    if inputs.keys() & settings.keys() or outputs.keys() & (inputs.keys() | settings.keys()):
        raise ValueError("File and setting names must be distinct")
    flags = {k: f"--{k}" for k in inputs}
    if args.positional:
        if "_positional" in inputs:
            raise ValueError("The name _positional is reserved for positional paths")
        inputs["_positional"] = args.positional
        flags["_positional"] = ""
    stage = Stage.from_cli(
        Path(args.executable).name, binary=args.executable, input_flags=flags,
        setting_flags={k: f"--{k}" for k in settings}, output_specs=outputs,
    )
    cpu_options = {}
    if cache_type is Cache:
        config = load_config()
        cpu_options["cpu_limit"] = config.get("machine.max_cores")
        cache = config.open_cache(args.cache_dir, existing=args.require_cached)
        mode = config.get("cache.mode", "use")
    else:
        cache = cache_type.open_existing(args.cache_dir) if args.require_cached else cache_type(args.cache_dir)
        mode = "use"
    result = cache.run(stage, inputs=inputs, settings=settings, env=_entries(args.env),
                       mode="refresh" if args.refresh else "use" if args.require_cached else mode,
                       require_cached=args.require_cached, **cpu_options)
    files = {"out": result} if isinstance(result, Artifact) else result
    first = next(iter(files.values()))
    status = "HIT" if first.cached else "MISS"
    if args.json:
        print(json.dumps({
            "status": status, "request_key": first.request_key,
            "outputs": {name: {"path": str(art.path), "content_id": art.content_id,
                              "size_bytes": art.size_bytes} for name, art in files.items()},
        }, indent=2))
    else:
        for name, art in files.items():
            print(f"{status}  {name}  {art.path}")
    return 0


def dispatch(args: argparse.Namespace, cache_type: type[Cache] = Cache) -> int:
    if args.command == "conformance":
        return conformance_cli.dispatch(args)
    if args.command == "catalog":
        return catalog_cli.dispatch(args)
    if args.command == "exchange":
        return exchange_cli.dispatch(args)
    if args.command == "module":
        return module_cli.dispatch(args)
    if args.command == "exec":
        return _exec(args, cache_type)

    if args.command == "hash":
        for path in args.files:
            print(f"{blake3_file(path)}  {path}")
        return 0

    if args.command == "cache":
        if cache_type is Cache:
            cache = load_config().open_cache(args.cache_dir, existing=True, lock_mode=args.lock_mode)
        else:
            cache = cache_type.open_existing(args.cache_dir, lock_mode=args.lock_mode)
        if args.cache_cmd == "status":
            st = cache.stats()
            own_count = st.object_count - st.shared_count
            own_bytes = st.object_bytes - st.shared_bytes
            print(f"Cache root:    {st.root}")
            print(f"Lock mode:     {cache.lock_mode.value}")
            print(f"BLAKE3:        v{blake3_version()}")
            print(f"Objects:       {st.object_count} ({_format_bytes(st.object_bytes)})")
            if st.shared_count:
                print(f"  Cache-only:  {own_count} ({_format_bytes(own_bytes)})")
                print(f"  Shared runs: {st.shared_count} ({_format_bytes(st.shared_bytes)})")
            print(f"Requests:      {st.request_count} ({_format_bytes(st.metadata_bytes)})")
            print(f"Ephemeral:     {st.ephemeral_count} ({_format_bytes(st.ephemeral_bytes)})")
            print(f"Temp files:    {st.temp_count}")
            limit = _format_bytes(st.max_bytes) if st.max_bytes is not None else "unlimited"
            print(f"Max size cap:  {limit}")
            return 0

        if args.cache_cmd == "clean":
            if args.max_gb is not None and args.max_gb < 0:
                print(f"error: --max-gb must be non-negative, got {args.max_gb}", file=sys.stderr)
                return 2
            max_bytes = int(args.max_gb * (1024**3)) if args.max_gb is not None else None
            res = cache.clean(max_bytes=max_bytes, all_entries=args.all)
            print(
                f"Removed {res['removed_objects']} objects, "
                f"{res['removed_requests']} requests, {res['removed_tmp']} temp files, "
                f"{res['removed_ephemeral']} ephemeral files, {res.get('removed_pools', 0)} finished pool runs."
            )
            if res.get("live_pools"):
                print(
                    f"{res['live_pools']} pool run(s) are live: objects and requests were left alone "
                    "(eviction resumes once their workers stop)."
                )
            return 0

        if args.cache_cmd == "inspect":
            records = cache.inspect(args.prefix)
            print(json.dumps(records, indent=2))
            return 0

    raise ValueError(f"Unknown cache command {args.command!r}")


def main(argv: list[str] | None = None) -> int:
    prog = "praxic-cache"
    check_version(argv, prog, prog)
    parser = ArgumentParser(prog=prog)
    parser.add_argument("--version", action="version", version=version_text(prog, prog))
    from . import config_cli

    commands = parser.add_subparsers(dest="command", required=True)
    register(commands)
    config_cli.register(commands, desktop=False)
    args = parser.parse_args(argv)
    try:
        if args.command == "config":
            return config_cli.dispatch(args)
        return dispatch(args)
    except (OSError, ValueError, RuntimeError, OverflowError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
