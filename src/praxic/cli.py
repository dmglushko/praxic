"""Command-line interface for planning, running and reviewing experiments."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from difflib import get_close_matches
from pathlib import Path

from ._cli_parser import ArgumentParser, check_version, version_text
from .bundle import bundle_saved_run, format_bytes, saved_run_status
from .cache import Cache
from .explain import explain


def _commands():
    from . import (
        approvals_cli, doctor_cli, impact_cli, project_cli, project_runtime, queue_cli, slurm_cli,
        slurm_workflow_cli, starter_cli, update_cli, web_studio, workflow_cli, workspace_cli,
    )

    return {
        "approval": approvals_cli,
        "cluster": slurm_workflow_cli,
        "doctor": doctor_cli,
        "install": update_cli,
        "init": project_runtime,
        "studio": web_studio,
        "update": update_cli,
        "impact": impact_cli,
        "new": starter_cli,
        "project": project_cli,
        "queue": queue_cli,
        "slurm": slurm_cli,
        "workflow": workflow_cli,
        "workspace": workspace_cli,
    }


def _format_bytes(num: int) -> str:
    return format_bytes(num)


_GROUPS = {
    "Plan and run experiments": {
        "plan": "Estimate new work for a trusted script",
        "run": "Launch a script or check and bundle saved results",
        "exec": "Run one executable with caching",
        "queue": "Plan and run local experiments",
        "slurm": "Prepare Slurm pool scripts",
    },
    "Build and share workflows": {
        "new": "Create a runnable scientific project",
        "starter": "Share working starters in a local library",
        "module": "Create, check and run researcher modules",
        "conformance": "Test a module against reference cases",
        "approval": "Prepare and check bounded workflow jobs for an agent",
        "cluster": "Prepare and inspect typed workflow arrays on Slurm",
        "workflow": "Validate, plan or run a graph of modules",
        "catalog": "Share and pin module packs offline",
        "project": "Share a workflow and its files offline",
        "impact": "Check the effects of workflow, input or code changes",
    },
    "Inspect and reproduce results": {
        "inspect": "Trace outputs and dependencies in a saved run",
        "explain": "Explain cache decisions",
        "measurements": "Audit timing evidence",
        "verify": "Check a run against a JSON protocol",
        "replay": "Package and reproduce a trusted experiment",
    },
    "Compare and report findings": {
        "compare": "Pair branches across runs",
        "review": "Compare cost and quality under a budget",
        "uncertainty": "Summarize paired differences across replications",
        "table": "Export or check a CSV with provenance",
        "figure": "Draw a verified table and trace each point to its source",
        "cite": "Share or check a single saved result",
        "study": "Record research notes and check evidence",
        "preset": "Inspect and copy review templates",
    },
    "Manage files and cache": {
        "workspace": "Find local projects, studies, queues and evidence",
        "cache": "Inspect or clean the stage cache",
        "exchange": "Transfer trusted cached results offline",
        "hash": "Compute BLAKE3 file digests",
    },
    "Set up Praxic": {
        "init": "Bind a trusted project to an isolated runtime",
        "studio": "Open local web Studio",
        "install": "Create a project environment with Praxic",
        "update": "Update this environment from GitHub main",
        "doctor": "Check installation, hardware and cache access",
        "config": "Inspect, edit and share settings",
        "configure": "Edit settings or a workflow in Studio",
    },
}


def _guide() -> str:
    lines = []
    for title, commands in _GROUPS.items():
        lines.append(title + ":")
        lines.extend(f"  {name:15} {summary}" for name, summary in commands.items())
        lines.append("")
    return "\n".join(lines) + """
Examples:
  %(prog)s new demo --preset optimization
  %(prog)s plan experiment.py
  %(prog)s run experiment.py --out runs/first
  %(prog)s run status runs/first
  %(prog)s inspect runs/first

Use %(prog)s COMMAND --help for details."""


class _Parser(ArgumentParser):
    commands: dict[str, argparse.ArgumentParser]

    def parse_known_args(self, args=None, namespace=None):
        argv = list(sys.argv[1:] if args is None else args)
        # Only the first token after run can select a saved-run operation.
        if len(argv) >= 2 and argv[0] == "run" and argv[1] in {"status", "bundle"}:
            return _saved_runs(self.prog).parse_known_args(argv[1:], namespace)
        if argv and not argv[0].startswith("-") and argv[0] not in self.commands:
            matches = get_close_matches(argv[0], self.commands, n=1, cutoff=0.7)
            hint = f" Did you mean {matches[0]!r}?" if matches else ""
            self.error(f"unknown command {argv[0]!r}.{hint} Try '{self.prog} --help'.")
        return super().parse_known_args(argv, namespace)


def build_parser(*, cache_type: type[Cache] = Cache, prog: str = "praxic") -> argparse.ArgumentParser:
    from . import _replay_cli, cache_cli, config_cli, launch_cli, review_cli, starter_cli

    parser = _Parser(
        prog=prog, usage="%(prog)s [-h] [--version] COMMAND ...",
        description="Build, run and review computational experiments.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=_guide(),
    )
    parser.add_argument("--version", action="version", version=version_text(prog, "praxic"))
    sub = parser.add_subparsers(prog=prog, dest="command", required=True, metavar="COMMAND",
                                parser_class=ArgumentParser, help=argparse.SUPPRESS)
    parser.commands = sub.choices

    cache_cli.register(sub, cache_type)
    review_cli.register(sub)
    _replay_cli.register(sub)
    config_cli.register(sub)
    starter_cli.register_library(sub)
    for command in dict.fromkeys(_commands().values()):
        command.register(sub)

    explain_p = sub.add_parser("explain", help="Explain cache decisions from a saved report")
    explain_p.add_argument("run", type=Path)
    explain_p.add_argument("--against", type=Path, help="Earlier run to compare requests and outputs with")
    explain_p.add_argument("--json", action="store_true")

    launch_cli.register(sub, saved_runs=True)
    return parser


def _saved_runs(prog: str) -> argparse.ArgumentParser:
    parser = ArgumentParser(prog=f"{prog} run")
    parser.set_defaults(command="run")
    run_sub = parser.add_subparsers(dest="run_cmd", required=True)

    bundle_p = run_sub.add_parser(
        "bundle",
        help="Hard-link or copy a saved run's artifacts into <dir>/objects/ so it survives cache clean or /scratch purge",
    )
    bundle_p.add_argument("directory", type=Path, help="Saved run directory (or path to report.json)")
    bundle_p.add_argument("--link-only", action="store_true", help="Only hard-link; do not copy across filesystems")
    bundle_p.add_argument("--stages", action="store_true", help="Also bundle intermediate stage outputs (not just final outputs)")
    cache_help = "Look for unbundled objects only here (default: this machine's configured cache)"
    bundle_p.add_argument("--cache-dir", "--cache", default=None, help=cache_help)

    status_p = run_sub.add_parser("status", help="Report whether a saved run's artifacts are bundled, in cache only, or missing")
    status_p.add_argument("directory", type=Path, help="Saved run directory (or path to report.json)")
    status_p.add_argument("--verify", action="store_true", help="Verify BLAKE3 digests of all present artifacts")
    status_p.add_argument("--stages", action="store_true", help="Also check intermediate stage outputs")
    status_p.add_argument("--cache-dir", "--cache", default=None, help=cache_help)
    for command in (status_p, bundle_p):
        command.add_argument("--json", action="store_true", help="Print artifact counts and issues as JSON")

    return parser


def main(argv: list[str] | None = None, *, cache_type: type[Cache] = Cache, prog: str = "praxic") -> int:
    check_version(argv, prog, "praxic")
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
    from . import _replay_cli, cache_cli, config_cli, launch_cli, review_cli, starter_cli

    if args.command == "plan" or (args.command == "run" and hasattr(args, "script")):
        return launch_cli.dispatch(args)
    if args.command in {"config", "configure"}:
        return config_cli.dispatch(args)
    if args.command == "preset" and args.action == "init" and args.preset is None:
        from .config import load_config
        args.preset = load_config().get("preset")
    if args.command == "starter":
        return starter_cli.dispatch_library(args)
    commands = _commands()
    if args.command in commands:
        return commands[args.command].dispatch(args)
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
        from .config import load_config

        cache_dir = args.cache_dir if args.cache_dir is not None else load_config().cache_path()
        include = "stages" if args.stages else "outputs"
        if args.run_cmd == "bundle":
            mode = "link" if args.link_only else "link_or_copy"
            summary = bundle_saved_run(args.directory, mode=mode, include=include, cache_dir=cache_dir)
            if args.json:
                status = "missing" if summary.missing else "cache_only" if summary.left_in_cache else "bundled"
                print(json.dumps({"status": status, "scope": include, **asdict(summary)}))
                return int(bool(summary.missing))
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
            st = saved_run_status(args.directory, include=include, cache_dir=cache_dir, verify=args.verify)
            if args.json:
                status = ("corrupted" if st.corrupted else "missing" if st.missing
                          else "cache_only" if st.cache_only else "bundled")
                print(json.dumps({"status": status, "scope": include, "verify": args.verify, **asdict(st)}))
                return int(bool(st.missing or st.corrupted))
            print(f"Saved run:     {args.directory}")
            print(f"Scope:         {include}")
            print(f"Bundled:       {st.bundled}/{st.total} ({_format_bytes(st.bundled_bytes)})")
            print(f"Cache-only:    {st.cache_only}/{st.total} ({_format_bytes(st.cache_only_bytes)})")
            print(f"Missing:       {st.missing}/{st.total}")
            if st.external_missing:
                print(f"Missing inputs: {len(st.external_missing)} ({', '.join(st.external_missing[:5])})")
            if args.verify or st.corrupted:
                print(f"Corrupted:     {len(st.corrupted)}")
            if st.missing:
                print(f"Missing objects: {', '.join(st.missing_objects[:10])}", file=sys.stderr)
            if st.corrupted:
                print(f"Corrupted objects: {', '.join(st.corrupted[:10])}", file=sys.stderr)
            return 1 if (st.missing or st.corrupted) else 0

    if args.command == "conformance":
        from .driver import _sigterm_as_exit
        with _sigterm_as_exit():
            return cache_cli.dispatch(args, cache_type)
    if args.command in ("hash", "cache", "exec", "exchange", "module", "catalog"):
        return cache_cli.dispatch(args, cache_type)
    return review_cli.dispatch(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
