"""Compatibility entry points for the local web application."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .config import SCOPES


def studio_arguments(parser):
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--scope", choices=SCOPES, default="project")
    for option, description in (
        ("workspace", "Browse a local workspace"), ("workflow", "Edit a workflow file or project"),
        ("blank", "Start a workflow in an existing directory"), ("module", "Edit a module"),
        ("new-module", "Create a module"), ("study", "Open a research notebook"),
        ("queue", "Open a queue plan"), ("new-queue", "Create a queue plan"),
        ("monitor", "Monitor a saved queue"),
    ):
        options.add_argument("--" + option, metavar="PATH", help=description)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")


def destination(options):
    for name in ("workspace", "workflow", "blank", "module", "new_module", "study",
                 "queue", "new_queue", "monitor"):
        if not options.get(name):
            continue
        path = Path(options[name]).absolute()
        if name == "workspace":
            return path, "workspace", ""
        if name in ("workflow", "blank"):
            if name == "blank" and (path / "workflow.json").exists():
                raise ValueError("A workflow already exists in this directory.")
            if name == "blank" or path.is_dir():
                return path, "experiment", ""
            return path.parent, "experiment", path.name
        if name == "study" and path.is_dir():
            return path, "study", "study.json"
        if name == "module":
            return path.parent if path.name == "module.json" else path, "modules", "."
        if name == "new_module":
            return path.parent, "modules", path.name
        return path.parent, "study" if name == "study" else "queue", path.name
    return Path.cwd(), "settings", ""


def open_studio(*, scope="project", port=0, no_browser=False, **options):
    from .web_studio import Project, serve
    root, view, target = destination(options)
    project = Project(root, view=view, target=target, scope=scope,
                      create=bool(options.get("new_queue") or options.get("new_module")),
                      monitor=bool(options.get("monitor")))
    return serve(project, port, no_browser)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Open Praxic web Studio")
    studio_arguments(parser)
    try:
        return open_studio(**vars(parser.parse_args(argv)))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
