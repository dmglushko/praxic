"""Command line for local experiment queues."""

import argparse
import json
import sys
from pathlib import Path

from .config import load_config
from .queue import plan_queue, queue_status, run_queue


def register(subparsers) -> None:
    parser = subparsers.add_parser("queue", help="Plan and run trusted local experiments")
    commands = parser.add_subparsers(dest="queue_cmd", required=True)
    plan = commands.add_parser("plan", help="Validate without importing experiments")
    run = commands.add_parser("run", help="Execute trusted scripts locally in the foreground")
    status = commands.add_parser("status", help="Read a queue output directory")
    for action in (plan, run, status):
        action.add_argument("--json", action="store_true", help="Print machine-readable output")
    for action in (plan, run):
        action.add_argument("plan", type=Path)
    run.add_argument("--out", type=Path, required=True, metavar="NEW_DIR")
    run.add_argument("--resume-from", type=Path, metavar="PREVIOUS_DIR")
    status.add_argument("directory", type=Path)


def dispatch(args: argparse.Namespace) -> int:
    try:
        if args.queue_cmd == "plan":
            data = plan_queue(args.plan, **load_config().queue_limits())
        elif args.queue_cmd == "run":
            data = run_queue(args.plan, args.out, resume_from=args.resume_from, **load_config().queue_limits())
        else:
            data = queue_status(args.directory)
        if args.json:
            print(json.dumps(data, indent=2))
        else:
            limits = data["limits"]
            print(f"Queue {data.get('state', 'plan')}  {limits['cores']} cores  "
                  f"{limits['memory_mb']} MiB  GPUs {limits['gpu_ids']}")
            for job in data["jobs"]:
                print(f"{job['id']}  {job.get('state', 'planned')}  "
                      f"{job['cores']} cores  {job['memory_mb']} MiB  {job['gpus']} GPUs  "
                      f"{job.get('reason', job['script'])}")
        return int(args.queue_cmd == "run" and data["state"] != "succeeded")
    except (ValueError, OSError, KeyError, TypeError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"queue: {exc}", file=sys.stderr)
        return 2
