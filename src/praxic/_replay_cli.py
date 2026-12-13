"""Command-line entry points for packing and executing a replay."""

import argparse
import json
from pathlib import Path

from .config import load_config


def register(sub) -> None:
    replay = sub.add_parser("replay", help="Package and reproduce a trusted experiment in Linux namespaces")
    actions = replay.add_subparsers(dest="action", required=True)
    pack = actions.add_parser("pack", help="Copy a baseline report, checks and explicit project files")
    pack.add_argument("baseline", type=Path)
    pack.add_argument("--out", type=Path, required=True, help="New package directory")
    pack.add_argument("--script", type=Path, required=True, help="Experiment script under --root")
    pack.add_argument("--protocol", type=Path, required=True, help="Verification protocol")
    pack.add_argument("--root", type=Path, default=Path("."), help="Project root for --script and --input")
    pack.add_argument("--input", type=Path, action="append", default=[], help="Another project file to include")
    check = actions.add_parser("check", help="Check all declared files without executing code")
    run = actions.add_parser("run", help="Recompute a package with Bubblewrap, then compare and verify")
    for action in (check, run):
        action.add_argument("package", type=Path)
        action.add_argument("--expect-sha256", help="Expected SHA-256 of manifest.json from a trusted source")
    run.add_argument("--out", type=Path, required=True, help="New directory for evidence, logs and reproduced run")
    run.add_argument("--timeout", type=float, help="Wall time limit in seconds (default 120)")
    run.add_argument("--memory-mb", type=int, help="Address space per process in MiB")
    run.add_argument("--scratch-mb", type=int, help="Scratch filesystem and individual file limit in MiB")
    run.add_argument("--cores", type=int, help="CPU affinity and local runner core budget")
    run.add_argument("--atol", type=float, default=0, help="Absolute tolerance for output comparison")
    run.add_argument("--rtol", type=float, default=0, help="Relative tolerance for output comparison")
    for action in (pack, check, run):
        action.add_argument("--json", action="store_true")


def dispatch(args: argparse.Namespace) -> int:
    from .replay import check_replay, pack_replay, run_replay

    if args.action == "pack":
        result = pack_replay(args.baseline, args.out, script=args.script, protocol=args.protocol,
                             root=args.root, inputs=args.input)
    elif args.action == "check":
        result = check_replay(args.package, expected_sha256=args.expect_sha256)
    else:
        settings = load_config()
        result = run_replay(
            args.package, args.out, expected_sha256=args.expect_sha256,
            timeout_s=args.timeout if args.timeout is not None else settings.get("replay.timeout_s"),
            memory_mb=args.memory_mb if args.memory_mb is not None else settings.get("replay.memory_mb"),
            scratch_mb=args.scratch_mb if args.scratch_mb is not None else settings.get("replay.scratch_mb"),
            cores=settings.cores(args.cores, replay=True), atol=args.atol, rtol=args.rtol,
        )
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    elif args.action == "run":
        print(f"{result['status'].upper()}  {args.out / 'evidence.json'}")
        print(f"  Baseline checks  {result['baseline_verification']['status']}")
        if result["verification"]:
            print(f"  Replay checks    {result['verification']['status']}")
        if result["comparison"]:
            comparison = result["comparison"]
            print(f"  Outputs          {comparison['status']}  ({len(comparison['changes'])} changes)")
        for issue in result["issues"]:
            print(f"  {issue}")
    else:
        print(f"READY  {result['script']}  {len(result['files'])} project file(s)")
        print(f"  Baseline checks  {result['baseline_status']}")
        print(f"  Manifest SHA-256  {result['manifest_sha256']}")
    return {"ready": 0, "pass": 0, "fail": 1, "incomplete": 3}[result["status"]]
