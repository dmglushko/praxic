"""Command line for local experiment queues."""

import argparse
import json
import sys
from pathlib import Path

from .queue import plan_queue, queue_status, request_queue_control, run_queue
from .queue_resources import pool_status


def register(subparsers) -> None:
    parser = subparsers.add_parser("queue", help="Plan and run trusted local experiments")
    commands = parser.add_subparsers(dest="queue_cmd", required=True)
    plan = commands.add_parser("plan", help="Validate without importing experiments")
    run = commands.add_parser("run", help="Execute trusted scripts and workflows locally in the foreground")
    status = commands.add_parser("status", help="Read a queue output directory")
    resources = commands.add_parser("resources", help="Inspect a shared local resource pool")
    controls = [
        commands.add_parser("pause", help="Hold new attempts while running jobs finish"),
        commands.add_parser("continue", help="Allow new attempts again"),
        commands.add_parser("cancel", help="Stop running and pending jobs"),
    ]
    for action in (plan, run, status, resources, *controls):
        action.add_argument("--json", action="store_true", help="Print machine-readable output")
    for action in (plan, run):
        action.add_argument("plan", type=Path)
        action.add_argument("--resource-pool", metavar="DIR", help="Share local reservations across queues")
    run.add_argument("--out", type=Path, required=True, metavar="NEW_DIR")
    run.add_argument("--expect-plan", metavar="SHA256", help="Require confirmation_sha256 from queue plan --json")
    run.add_argument("--resume-from", type=Path, metavar="PREVIOUS_DIR")
    for action in (status, resources, *controls):
        action.add_argument("directory", type=Path)


def dispatch(args: argparse.Namespace) -> int:
    try:
        if args.queue_cmd == "plan":
            data = plan_queue(args.plan, resource_pool=args.resource_pool)
        elif args.queue_cmd == "run":
            data = run_queue(args.plan, args.out, resume_from=args.resume_from, expected_plan=args.expect_plan,
                             resource_pool=args.resource_pool)
        elif args.queue_cmd == "resources":
            data = pool_status(args.directory)
        elif args.queue_cmd == "status":
            data = queue_status(args.directory)
        else:
            data = request_queue_control(args.directory, args.queue_cmd)
        if args.json:
            print(json.dumps(data, indent=2))
        elif args.queue_cmd == "resources":
            print(f"Resource pool {data['resource_pool']}")
            for key in ("capacity", "available"):
                entry = data[key]
                print(f"{key}  CPUs {entry['cpu_ids']}  {entry['memory_mb']} MiB  GPUs {entry['gpu_ids']}")
            for item in data["allocations"]:
                print(f"{item['out']}  {item['id']} attempt {item['attempt']}  CPUs {item['cpu_ids']}  "
                      f"{item['memory_mb']} MiB  GPUs {item['gpu_ids']}")
        elif "action" in data:
            print(f"Requested {data['action']} (queue was {data['state']})")
        else:
            limits = data["limits"]
            print(f"Queue {data.get('state', 'plan')}  {limits['cores']} cores  "
                  f"{limits['memory_mb']} MiB  GPUs {limits['gpu_ids']}")
            if "resource_pool" in data:
                cpus = f"  CPUs {data['cpu_ids']}" if "cpu_ids" in data else ""
                print(f"Resource pool {data['resource_pool']}{cpus}")
            for job in data["jobs"]:
                kind = "workflow" if "workflow" in job else "script"
                reason = f"  {job['reason']}" if "reason" in job else ""
                print(f"{job['id']}  {job.get('state', 'planned')}  "
                      f"{job['cores']} cores  {job['memory_mb']} MiB  {job['gpus']} GPUs  "
                      f"{kind} {job[kind]}{reason}")
        return int(args.queue_cmd == "run" and data["state"] != "succeeded")
    except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"queue: {exc}", file=sys.stderr)
        return 2
