"""Small entry point so headless installations never import Qt."""

from __future__ import annotations

import argparse
import os
import sys

from .config import SCOPES


def open_studio(*, scope: str = "project") -> int:
    try:
        from ._studio import run
    except ImportError as exc:
        raise RuntimeError(
            "Praxic Studio requires the studio extra and Qt desktop libraries. "
            f"Install the full package with [studio] or use 'praxic config'. Details: {exc}"
        ) from exc
    if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        raise RuntimeError("No desktop display found. Use 'praxic config' for headless setup.")
    return run(scope)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Configure Praxic for this machine or the current project")
    parser.add_argument("--scope", choices=SCOPES, default="project")
    try:
        return open_studio(**vars(parser.parse_args(argv)))
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
