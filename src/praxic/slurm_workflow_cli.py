"""Opt-in Slurm workflow array commands."""

from __future__ import annotations

import json
from pathlib import Path

from .slurm_workflow import (
    collect_workflow,
    render_workflow,
    run_worker,
    workflow_status,
)


def register(subparsers):
    parser = subparsers.add_parser("cluster", help="Prepare and inspect typed workflow arrays on Slurm")
    commands = parser.add_subparsers(dest="cluster_cmd", required=True)
    render = commands.add_parser(
        "render", help="Write an array script and review manifest without submission",
        description="Supply the allocation and per-point budget here or through Praxic settings.",
    )
    render.add_argument("workflow", type=Path)
    render.add_argument("--cpus", type=int, help="CPUs per point")
    render.add_argument("--gpus", type=int, help="GPUs per point")
    render.add_argument("--max-concurrent", type=int, help="Maximum simultaneous array tasks [slurm.workers]")
    render.add_argument("--max-new-stage-executions", type=int, help="New requests allowed per point attempt")
    render.add_argument("--mem", help="Memory per point, e.g. 8G")
    render.add_argument("--time", help="Time per point, e.g. 01:00:00")
    render.add_argument("--partition")
    render.add_argument("--account")
    worker = commands.add_parser("worker", help="Execute one reviewed point with trusted modules")
    worker.add_argument("--index", type=int, required=True)
    worker.add_argument("--expect-manifest", help="Require a specific manifest SHA-256")
    status = commands.add_parser("status", help="Check task evidence without running modules")
    collect = commands.add_parser("collect", help="Save a verified complete run")
    for command in (render, collect):
        command.add_argument("--out", type=Path, required=True, metavar="NEW_DIR")
    for command in (worker, status, collect):
        command.add_argument("directory", type=Path)
    for command in (render, worker, status, collect):
        command.add_argument("--json", action="store_true")


def dispatch(args):
    if args.cluster_cmd == "render":
        result = render_workflow(
            args.workflow,
            out=args.out,
            cpus=args.cpus,
            mem=args.mem,
            time=args.time,
            gpus=args.gpus,
            partition=args.partition,
            account=args.account,
            max_concurrent=args.max_concurrent,
            max_new_stage_executions=args.max_new_stage_executions,
        )
    elif args.cluster_cmd == "worker":
        result = run_worker(args.directory, index=args.index, expect_manifest=args.expect_manifest)
    elif args.cluster_cmd == "status":
        result = workflow_status(args.directory)
    else:
        result = collect_workflow(args.directory, out=args.out)
    print(json.dumps(result, indent=None if args.json else 2))
    return int(result["status"] in ("changed", "incomplete"))
