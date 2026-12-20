"""Small external executable shared by all the workflow evaluation adapters."""

import argparse
import hashlib
import json
import os
import time
from pathlib import Path


def _write_marker(marker: Path, payload: dict) -> None:
    tmp = marker.with_name(f".{marker.name}.tmp")
    tmp.write_text(json.dumps(payload))
    os.replace(tmp, marker)


def main(journal):
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--seed", required=True)
    parser.add_argument("--delay", type=int, required=True)
    parser.add_argument("--parent", type=Path, action="append", default=[])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--info-out", type=Path)
    parser.add_argument("--fail", action="store_true")
    parser.add_argument("--pid-file", type=Path)
    parser.add_argument("--wait-for", type=Path)
    args = parser.parse_args()

    pid = os.getpid()
    start = time.monotonic_ns()
    affinity = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
    marker = journal / f"{args.name}.{pid}.{start}"
    _write_marker(
        marker,
        {
            "name": args.name,
            "start": start,
            "end": None,
            "status": "started",
            "pid": pid,
            "affinity": affinity,
        },
    )
    if args.pid_file:
        tmp_pid = args.pid_file.with_name(f".{args.pid_file.name}.{pid}.tmp")
        tmp_pid.write_text(str(pid))
        os.replace(tmp_pid, args.pid_file)

    value = hashlib.sha256(f"{args.name}:{args.seed}".encode())
    for path in args.parent:
        value.update(path.read_bytes())
    time.sleep(args.delay / 1000)
    if args.wait_for:
        deadline = time.monotonic() + 30
        while not args.wait_for.exists():
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Fixture did not release {args.wait_for}")
            time.sleep(0.01)

    if args.fail:
        _write_marker(
            marker,
            {
                "name": args.name,
                "start": start,
                "end": time.monotonic_ns(),
                "status": "failed",
                "pid": pid,
                "affinity": affinity,
            },
        )
        raise SystemExit(1)

    args.out.write_bytes(value.digest())
    if args.info_out:
        args.info_out.write_text("{}")
    _write_marker(
        marker,
        {
            "name": args.name,
            "start": start,
            "end": time.monotonic_ns(),
            "status": "ok",
            "pid": pid,
            "affinity": affinity,
        },
    )
