"""Shared command-line behavior for Praxic and the standalone components."""

from __future__ import annotations

import argparse
import json
import sys
from contextvars import ContextVar
from importlib import metadata


def version_text(prog: str, distribution: str) -> str:
    try:
        version = metadata.version(distribution)
    except metadata.PackageNotFoundError:
        version = "unknown"
    return f"{prog} {version}"


def check_version(argv: list[str] | None, prog: str, distribution: str) -> None:
    """Handle a lone --version without registering the command tree."""
    if list(sys.argv[1:] if argv is None else argv) == ["--version"]:
        print(version_text(prog, distribution))
        raise SystemExit(0)


# Nested argparse parsers report errors themselves, even for options that
# appear before --json. Keep the output mode local to this parse.
_json_errors = ContextVar("json_errors", default=False)


class ArgumentParser(argparse.ArgumentParser):
    def __init__(self, **kwargs):
        if sys.version_info >= (3, 14):
            kwargs["color"] = False
        super().__init__(**kwargs)

    def parse_args(self, args=None, namespace=None):
        argv = list(sys.argv[1:] if args is None else args)
        flags = argv[:argv.index("--")] if "--" in argv else argv
        token = _json_errors.set("--json" in flags)
        try:
            return super().parse_args(argv, namespace)
        finally:
            _json_errors.reset(token)

    def error(self, message):
        if _json_errors.get():
            print(json.dumps({"status": "error", "error": message}))
            self.exit(2)
        super().error(message)
