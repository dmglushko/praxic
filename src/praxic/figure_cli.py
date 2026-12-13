"""Draw or check an SVG figure from a verified table."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .figures import FIGURE_FILE, SCALES, STYLES, check_figure, export_figure, plot_results

EXIT = {"exported": 0, "verified": 0, "mismatch": 1, "incomplete": 3}


def register(subparsers) -> None:
    figure = subparsers.add_parser("figure", help="Draw or check an SVG figure from a verified table")
    actions = figure.add_subparsers(dest="figure_action", required=True)
    export = actions.add_parser("export", help="Draw two table columns as a new SVG figure with provenance")
    check = actions.add_parser("check", help="Rederive a figure and compare every byte and claim")
    for action in (export, check):
        action.add_argument("run", type=Path, help="Saved run directory or report.json")
        action.add_argument("table", type=Path, nargs="?", help="Separate verified table, omit for a combined plot")
        action.add_argument("directory", type=Path, help="Directory for the figure or combined plot")
        action.add_argument("--json", action="store_true")
    export.add_argument("--x", required=True, help="Numeric table column for the horizontal axis")
    export.add_argument("--y", required=True, help="Numeric table column for the vertical axis")
    export.add_argument("--series", action="append", help="Column whose text groups rows, repeat to combine")
    export.add_argument("--style", choices=STYLES, default="scatter", help="Markers only, or markers joined in x order")
    export.add_argument("--x-scale", choices=SCALES, default="linear")
    export.add_argument("--y-scale", choices=SCALES, default="linear")
    for name in ("title", "x-label", "y-label", "x-unit", "y-unit"):
        export.add_argument(f"--{name}")


def dispatch(args: argparse.Namespace) -> int:
    directory = args.directory if args.table else args.directory / "figure"
    if args.figure_action == "export":
        options = dict(
            x=args.x, y=args.y, series=args.series, style=args.style,
            x_scale=args.x_scale, y_scale=args.y_scale, title=args.title, x_label=args.x_label,
            y_label=args.y_label, x_unit=args.x_unit, y_unit=args.y_unit,
        )
        if args.table:
            result = export_figure(args.run, args.table, directory, **options)
        else:
            result = plot_results(args.run, args.directory, **options)
    else:
        result = check_figure(args.run, args.table or args.directory / "table", directory)
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        print(f"{result['status'].upper()}  {directory / FIGURE_FILE}")
        if result.get("figure_sha256"):
            print(f"  Figure SHA-256  {result['figure_sha256']}")
        if result.get("points") is not None:
            print(f"  Points  {result['points']}")
        for line in [*result["mismatches"], *result["issues"]]:
            print(f"  {line}")
    return EXIT[result["status"]]
