"""Command-line installation and hardware diagnostics."""

import argparse
import json

from ._format import format_bytes
from .doctor import diagnose
from .config import load_config


def register(subparsers) -> None:
    parser = subparsers.add_parser("doctor", help="Check installation, hardware and cache access")
    parser.add_argument("--cache-dir", metavar="DIR", help="Check this cache directory without creating it")
    parser.add_argument("--json", action="store_true", help="Print the diagnostic as JSON")


def _size(value: int | None) -> str:
    return format_bytes(value) if value is not None else "unknown"


def dispatch(args: argparse.Namespace) -> int:
    report = diagnose(cache_dir=load_config().cache_path(args.cache_dir))
    if args.json:
        print(json.dumps(report, indent=2, allow_nan=False))
        return 0
    print(f"Python {report['python']}")
    for name, package in report["packages"].items():
        state = "found" if package["launchable"] else "module missing"
        print(f"  {name}  {package['version'] or 'version unknown'} ({state})")
    print(f"Usable CPUs  {report['cpu']['count'] or 'unknown'}")
    mem = report["memory"]
    print(f"Memory  {_size(mem['physical_bytes'])} physical, {_size(mem['effective_bytes'])} effective")
    if mem["cgroup_limit_bytes"] is not None:
        print(f"  Cgroup limit  {_size(mem['cgroup_limit_bytes'])}")
    gpu = report["gpus"]
    print(f"GPUs  {gpu['count'] if gpu['count'] is not None else 'unknown'} ({gpu['status']})")
    for device in gpu["devices"]:
        print(f"  {device['model'] or 'unknown model'}  {_size(device['memory_bytes'])}")
    cache = report["cache"]
    access = {True: "writable", False: "not writable", None: "access unknown"}[cache["writable"]]
    print(f"Cache  {cache['status']}, {access}, {_size(cache['free_bytes'])} free")
    for name, present in report["tools"].items():
        print(f"  {name}  {'found' if present else 'missing'}")
    return 0
