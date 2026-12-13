"""Command-line interface for managing the Praxic stage cache and hashing files."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .bundle import bundle_saved_run, format_bytes, saved_run_status
from .cache import Cache
from .explain import explain
from . import (
    _replay_cli, cache_cli, config_cli, doctor_cli, project_cli, queue_cli, review_cli, slurm_cli, workflow_cli,
)

_COMMANDS = {
    "doctor": doctor_cli,
    "project": project_cli,
    "queue": queue_cli,
    "slurm": slurm_cli,
    "workflow": workflow_cli,
}


def _format_bytes(num: int) -> str:
    return format_bytes(num)


def build_parser(*, cache_type: type[Cache] = Cache, prog: str = "praxic") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Build, run and review computational experiments.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    cache_cli.register(sub, cache_type)
    review_cli.register(sub)
    _replay_cli.register(sub)
    config_cli.register(sub)
    for command in _COMMANDS.values():
        command.register(sub)

    explain_p = sub.add_parser("explain", help="Explain cache decisions from a saved report")
    explain_p.add_argument("run", type=Path)
    explain_p.add_argument("--against", type=Path, help="Earlier run to compare requests and outputs with")
    explain_p.add_argument("--json", action="store_true")

    sub.add_parser("plan", help="Plan a trusted experiment script and estimate new work")
    run_p = sub.add_parser("run", help="Run a trusted script with --out, or inspect a saved run",
                           description="Use praxic run SCRIPT --out NEW_DIR, or inspect a saved run below.")
    run_sub = run_p.add_subparsers(dest="run_cmd", required=True)

    bundle_p = run_sub.add_parser(
        "bundle",
        help="Hard-link or copy a saved run's artifacts into <dir>/objects/ so it survives cache clean or /scratch purge",
    )
    bundle_p.add_argument("directory", type=Path, help="Saved run directory (or path to report.json)")
    bundle_p.add_argument("--link-only", action="store_true", help="Only hard-link; do not copy across filesystems")
    bundle_p.add_argument("--stages", action="store_true", help="Also bundle intermediate stage outputs (not just final outputs)")
    bundle_p.add_argument("--cache-dir", default=None, help="Override cache directory for finding unbundled objects")

    status_p = run_sub.add_parser("status", help="Report whether a saved run's artifacts are bundled, in cache only, or missing")
    status_p.add_argument("directory", type=Path, help="Saved run directory (or path to report.json)")
    status_p.add_argument("--verify", action="store_true", help="Verify BLAKE3 digests of all present artifacts")
    status_p.add_argument("--stages", action="store_true", help="Also check intermediate stage outputs")
    status_p.add_argument("--cache-dir", default=None, help="Override cache directory for finding unbundled objects")

    return parser


def main(argv: list[str] | None = None, *, cache_type: type[Cache] = Cache, prog: str = "praxic") -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["plan"] or (argv[:1] == ["run"] and len(argv) > 1
                                 and argv[1] not in {"bundle", "status", "-h", "--help"}):
        from . import launch_cli

        return launch_cli.main(argv)
    parser = build_parser(cache_type=cache_type, prog=prog)
    args = parser.parse_args(argv)

    try:
        return _dispatch(args, cache_type)
    except (OSError, ValueError, RuntimeError, OverflowError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"status": "error", "error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2


def _dispatch(args: argparse.Namespace, cache_type: type[Cache]) -> int:
    if args.command in {"config", "configure"}:
        return config_cli.dispatch(args)
    if args.command == "preset" and args.action == "init" and args.preset is None:
        from .config import load_config
        args.preset = load_config().get("preset")
    if args.command in _COMMANDS:
        return _COMMANDS[args.command].dispatch(args)
    if args.command == "replay":
        return _replay_cli.dispatch(args)
    if args.command == "explain":
        report = explain(args.run, against=args.against)
        if args.json:
            print(json.dumps(report, indent=2, allow_nan=False))
        else:
            for branch in report["branches"]:
                print(f"Branch {branch['index']} {branch['choices']}")
                if branch["error"] is not None:
                    print(f"  Failed: {branch['error']}")
                for trace in branch["stages"]:
                    print(f"  {trace['status']:6} {trace['stage']}  {trace['reason']}")
                    if args.against:
                        old = trace["previous"]
                        if old is None:
                            print("         No unique previous call.")
                            continue
                        changes = old["changed"]
                        detail = "unknown" if changes is None else ", ".join(changes) or "none"
                        outputs = "identical" if old["same_outputs"] else "changed"
                        print(f"         Request changes: {detail}. Outputs: {outputs}.")
        return 0

    if args.command == "run":
        include = "stages" if args.stages else "outputs"
        if args.run_cmd == "bundle":
            mode = "link" if args.link_only else "link_or_copy"
            summary = bundle_saved_run(args.directory, mode=mode, include=include, cache_dir=args.cache_dir)
            parts = [
                f"{summary.linked} linked ({_format_bytes(summary.linked_bytes)})",
                f"{summary.copied} copied ({_format_bytes(summary.copied_bytes)})",
                f"{summary.already_present} already bundled",
            ]
            if summary.left_in_cache:
                parts.append(f"{summary.left_in_cache} left in cache ({_format_bytes(summary.left_in_cache_bytes)})")
            if summary.missing:
                parts.append(f"{summary.missing} missing")
            print(f"Bundled {args.directory}: {', '.join(parts)}.")
            if summary.missing:
                shown = ", ".join(summary.missing_objects[:10])
                more = f" (and {summary.missing - 10} more)" if summary.missing > 10 else ""
                print(f"error: missing objects: {shown}{more}", file=sys.stderr)
                return 1
            return 0

        if args.run_cmd == "status":
            st = saved_run_status(args.directory, include=include, cache_dir=args.cache_dir, verify=args.verify)
            print(f"Saved run:     {args.directory}")
            print(f"Scope:         {include}")
            print(f"Bundled:       {st.bundled}/{st.total} ({_format_bytes(st.bundled_bytes)})")
            print(f"Cache-only:    {st.cache_only}/{st.total} ({_format_bytes(st.cache_only_bytes)})")
            print(f"Missing:       {st.missing}/{st.total}")
            if st.external_missing:
                print(f"Missing inputs: {len(st.external_missing)} ({', '.join(st.external_missing[:5])})")
            if args.verify:
                print(f"Corrupted:     {len(st.corrupted)}")
            if st.missing:
                print(f"Missing objects: {', '.join(st.missing_objects[:10])}", file=sys.stderr)
            if st.corrupted:
                print(f"Corrupted objects: {', '.join(st.corrupted[:10])}", file=sys.stderr)
            return 1 if (st.missing or st.corrupted) else 0

    if args.command in ("hash", "cache", "exec", "exchange", "module", "catalog"):
        return cache_cli.dispatch(args, cache_type)
    return review_cli.dispatch(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
