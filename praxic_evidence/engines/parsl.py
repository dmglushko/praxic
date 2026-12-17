"""Run a trusted Praxic command graph with Parsl on one host."""

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from . import Plan, read_plan


def _worker(argv: tuple[str, ...], *_parents: None) -> None:
    # Keep argv out of exceptions recorded in Parsl's log.
    try:
        result = subprocess.run(argv, check=False)
    except OSError as exc:
        raise RuntimeError(f"could not start worker ({exc.strerror})") from None
    if result.returncode:
        raise RuntimeError(f"worker returned {result.returncode}")


def _execute(plan, executor, app, **options):
    import parsl
    from parsl.dataflow.memoization import BasicMemoizer
    from parsl.logconfigs.file import FileLogging

    config = parsl.Config(
        executors=[executor],
        memoizer=BasicMemoizer(memoize=False),
        retries=0,
        usage_tracking=0,
        initialize_logging=FileLogging(level=logging.INFO),
        **options,
    )
    with parsl.DataFlowKernel(config) as kernel:
        submit = parsl.python_app(app, data_flow_kernel=kernel, cache=False)
        futures = {}
        for node in plan.nodes:
            # Parsl's default resolver sees each future as a separate positional argument.
            futures[node.id] = submit(node.argv, *(futures[parent] for parent in node.deps))

        # Drain every branch, including native dependency failures, before shutdown.
        failed = False
        for name, future in futures.items():
            error = future.exception()
            if error is not None:
                print(
                    f"Parsl task {future.tid} ({name}) {future.task_status()}: {error}",
                    file=sys.stderr,
                )
                failed = True
        if failed:
            return None, futures

        receipt = {
            "engine": "parsl",
            "version": parsl.__version__,
            "run_id": kernel.run_id,
            "executor": executor.label,
            "jobs": plan.jobs,
            "log": f"{Path(kernel.run_dir).name}/parsl.log",
            "nodes": {
                name: {"task_id": future.tid, "status": future.task_status()}
                for name, future in futures.items()
            },
        }
    return receipt, futures


def run(plan: Plan) -> int:
    import parsl

    executor = parsl.ThreadPoolExecutor(max_threads=plan.jobs)
    receipt, _ = _execute(plan, executor, _worker, run_dir=str(plan.run_dir))
    return _finish(plan, receipt)


def _finish(plan, receipt):
    if receipt is None:
        return 1

    (plan.run_dir / "engine.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        plan = read_plan(args.plan)
        if "PRAXIC_PARSL_SLURM" in os.environ:
            from .parsl_slurm import run_fixture

            return run_fixture(plan)
        return run(plan)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    except ModuleNotFoundError as exc:
        parser.error(f"missing module {exc.name!r}, install the optional Parsl environment")


if __name__ == "__main__":
    raise SystemExit(main())
