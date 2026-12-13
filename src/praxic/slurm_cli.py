"""Write a new Slurm script directory without running the experiment."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import load_config
from .slurm import render_slurm


def register(subparsers) -> None:
    parser = subparsers.add_parser("slurm", help="Prepare Slurm pool scripts")
    commands = parser.add_subparsers(dest="slurm_cmd", required=True)
    render = commands.add_parser("render", help="Write editable scripts without submitting jobs")
    render.add_argument("script", type=Path, help="Python experiment using experiment_main")
    render.add_argument("--out", type=Path, required=True, metavar="NEW_DIR")
    render.add_argument("--cache-dir", type=Path, help="Shared Praxic cache")
    render.add_argument("--run-id", required=True, help="Fresh pool identifier")
    render.add_argument("--workers", type=int, help="Maximum array size")
    render.add_argument("--cpus", type=int, help="CPUs per worker")
    render.add_argument("--mem", help="Memory per job, e.g. 8G")
    render.add_argument("--time", help="Slurm time limit per job, e.g. 04:00:00")
    render.add_argument("--gpus", type=int, help="GPUs per worker")
    render.add_argument("--account")
    render.add_argument("--partition")
    render.add_argument("--python", default=sys.executable, help="Shared Python interpreter [current]")


def dispatch(args: argparse.Namespace) -> int:
    if not args.script.is_file():
        raise ValueError(f"experiment script not found: {args.script}")
    settings = load_config()
    if args.cache_dir is None:
        path = settings.get("machine.slurm_cache_dir")
        if not path:
            raise ValueError("Supply --cache-dir or set machine.slurm_cache_dir to a shared path")
        args.cache_dir = Path(path).expanduser()
    for key in ("workers", "cpus", "gpus", "mem", "time"):
        if getattr(args, key) is None:
            value = settings.get(f"slurm.{key}")
            if value is None:
                raise ValueError(f"Supply --{key} or set slurm.{key} in your configuration")
            setattr(args, key, value)
    files = render_slurm(
        args.script, work_dir=Path.cwd(), cache_dir=args.cache_dir, run_id=args.run_id,
        workers=args.workers, cpus=args.cpus, mem=args.mem, time=args.time,
        gpus=args.gpus, account=args.account or settings.get("machine.account"),
        partition=args.partition or settings.get("machine.partition"), python=args.python,
    )
    try:
        args.out.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        raise ValueError(f"refusing to overwrite {args.out}") from None
    for name, source in files.items():
        path = args.out / name
        with path.open("x", encoding="utf-8") as stream:
            stream.write(source)
        path.chmod(0o700)
    print(f"Review the scripts in {args.out} before running launch.sh submit.")
    return 0
