"""Preset commands shared by Praxic and standalone Review."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from .presets import _example, load_preset, preset_catalog


def register(subparsers) -> None:
    parser = subparsers.add_parser("preset", help="Inspect and copy domain review templates",
                                   epilog="Example: preset init numerical-simulation demo")
    actions = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("list", "List built-in presets"),
        ("show", "Print a complete editable JSON definition"),
        ("init", "Create a new directory with a synthetic review"),
        ("validate", "Check a preset and its synthetic observations"),
    ):
        action = actions.add_parser(name, help=help_text)
        if name not in ("list", "init"):
            action.add_argument("preset", help="Built-in name or local JSON path")
        if name == "init":
            action.add_argument("preset", nargs="?", help="Preset or file (default: project preset or generic)")
            action.add_argument("directory", type=Path, help="New directory to create")
        action.add_argument("--json", action="store_true", help="Emit JSON")


def _init(directory: Path, doc: dict) -> None:
    protocol, rows = _example(doc)
    directory.mkdir(parents=True, exist_ok=False)
    for name, data in (("preset.json", doc), ("review.json", protocol)):
        with (directory / name).open("x", encoding="utf-8") as file:
            print(json.dumps(data, indent=2, allow_nan=False), file=file)
    with (directory / "observations.csv").open("x", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with (directory / "README.md").open("x", encoding="utf-8") as file:
        file.write("""# Synthetic Review example

Both observations and the budget are synthetic. They demonstrate file
formats only. Run either command from this directory.

```sh
praxic review observations.csv --protocol review.json
praxic-review review observations.csv --protocol review.json
```

Edit preset.json and run `praxic preset validate preset.json`. To generate
another example use `praxic preset init preset.json ../another-example`.
Editing the preset leaves this review.json unchanged.

Before reviewing real observations, replace the CSV, method names, complete
case list and budget in the protocol. Alternatively remove budget and set a
quality target. CSV case values are strings. Check units, constraints and
the study settings in preset.json against your experiment.
""")


def dispatch(args: argparse.Namespace) -> int:
    if args.action == "list":
        result = preset_catalog()
        if not args.json:
            for slug, doc in result.items():
                print(f"{slug:24} {doc['title']}")
            return 0
    else:
        doc = load_preset(args.preset or "generic")
        if args.action == "init":
            _init(args.directory, doc)
            result = {"status": "created", "directory": str(args.directory), "synthetic": True}
            if not args.json:
                print(f"Created synthetic example in {args.directory}. See README.md for review commands.")
                return 0
        elif args.action == "validate":
            result = {"status": "valid", "title": doc["title"]}
            if not args.json:
                print(f"Valid preset: {doc['title']}")
                return 0
        else:
            result = doc
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0
