"""Create an editable starter project."""

import argparse
import json
from pathlib import Path

from .config import PROFILES
from .presets import preset_catalog
from .starters import create_project


def register(subparsers) -> None:
    parser = subparsers.add_parser("new", help="Create a runnable research project")
    parser.add_argument("directory", type=Path, help="New project directory")
    parser.add_argument("--preset", choices=tuple(preset_catalog()), default="generic")
    parser.add_argument("--profile", choices=tuple(PROFILES), default="research")
    parser.add_argument("--json", action="store_true", help="Emit JSON")


def dispatch(args: argparse.Namespace) -> int:
    result = create_project(args.directory, preset=args.preset, profile=args.profile)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Created {args.preset} in {args.directory}. From that directory run")
        print(result["run"])
        print(result["review"])
    return 0
