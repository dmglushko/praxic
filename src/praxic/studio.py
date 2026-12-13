"""Small entry point so headless installations never import Qt."""

from __future__ import annotations

import argparse
import os
import sys

from .config import SCOPES


def studio_arguments(parser) -> None:
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--scope", choices=SCOPES, default="project")
    options.add_argument("--workspace", metavar="DIR", help="Browse local projects, studies, queues and evidence")
    options.add_argument("--workflow", metavar="PATH", help="Edit a workflow JSON file or project directory")
    options.add_argument("--module", metavar="PATH", help="Edit a module directory or module.json")
    options.add_argument("--study", metavar="FILE", help="Open a local research notebook")
    options.add_argument("--new-module", metavar="DIR", help="Create and edit a new researcher module")
    options.add_argument("--queue", metavar="PLAN", help="Edit a local queue plan")
    options.add_argument("--new-queue", metavar="PLAN", help="Start a new queue plan")
    options.add_argument("--monitor", metavar="DIR", help="Open a running or saved queue")
    options.add_argument("--blank", metavar="DIR", help="Start a blank workflow in an existing folder")


def open_studio(*, scope: str = "project", workspace=None, workflow=None, blank=None, queue=None, study=None,
                new_queue=None, monitor=None, module=None, new_module=None) -> int:
    try:
        from ._studio import run
    except ImportError as exc:
        raise RuntimeError(
            "Praxic Studio requires the studio extra and Qt desktop libraries. "
            f"Install the full package with [studio] or use 'praxic config'. Details: {exc}"
        ) from exc
    if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        raise RuntimeError("No desktop display found. Use 'praxic config' for headless setup.")
    return run(scope, workflow=workflow, blank=blank, queue=queue, new_queue=new_queue, monitor=monitor,
               module=module, new_module=new_module, study=study, workspace=workspace)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Edit Praxic settings or a research workflow")
    studio_arguments(parser)
    try:
        return open_studio(**vars(parser.parse_args(argv)))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
