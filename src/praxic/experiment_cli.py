"""Command-line entry point for experiment scripts, shared by laptop runs and Slurm jobs.

An experiment script ends with::

    if __name__ == "__main__":
        raise SystemExit(experiment_main(pipeline))

and then accepts:

    python3 sweep.py                       # run every branch here
    python3 sweep.py --cores 8 [--lazy]    # in parallel, at most 8 cores busy (see run_experiment(cores=))
    python3 sweep.py --count               # dry run: how many branches, how many stage runs needed
                                           # (with PRAXIC_PLAN_JSON=FILE also a JSON plan, see plan_preview.py)
    python3 sweep.py --warmup              # run only the first branch (fills shared early steps)
    python3 sweep.py --collect --out DIR   # gather the cached results of every branch into one saved run

Pool mode (see `pool.py`):

    python3 sweep.py --pool-plan RUN_ID --workers 4 [--workers 1@gpu:gpus=2]
    python3 sweep.py --pool-worker RUN_ID [--worker-class NAME] [--time-limit 04:00:00]
    python3 sweep.py --pool-collect RUN_ID --out DIR
    python3 sweep.py --pool-resume RUN_ID [--force]
    python3 sweep.py --pool-status RUN_ID

Every mode also takes `--select NAME=LABEL` (repeatable; only branches whose choice NAME has one
of the given labels, several names must all match).

The script can set the defaults of these options in Python, e.g.
`experiment_main(pipeline, resources={"time": "00:30:00"}, cores=8, workers=6, lazy=True)`; a flag
given on the command line wins. `--show-settings [--resources ...] [--workers ...]` prints the
resolved resources and worker count without running anything.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import warnings
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ._cli_parser import ArgumentParser
from .bundle import BUNDLE_INCLUDES, format_bytes
from .cache import Cache
from .config import load_config
from .driver import (
    CacheMissError,
    RunContext,
    _validate_local_options,
    run_experiment,
)
from .plan_preview import PLAN_ENV, build_plan, observe_stage_calls, write_plan
from .report import ExperimentReport
from .python_stages import CHILD_ENV as PYTHON_STAGE_CHILD_ENV

__all__ = ["experiment_main", "parse_select"]

DEFAULT_WORKERS = 4

EXIT_OK = 0
EXIT_BRANCH_FAILED = 1
EXIT_COLLECT_REFUSED = 2
EXIT_USAGE = 2
EXIT_POOL_INCOMPLETE = 3

def parse_cores(text: str) -> int:
    """Parse a positive core count."""
    stripped = text.strip()
    if not (stripped.isascii() and stripped.isdigit()) or int(stripped) < 1:
        raise argparse.ArgumentTypeError(f"expected a positive number of cores, got {text!r}")
    return int(stripped)


def parse_select(text: str) -> tuple[str, str]:
    """Parse `"NAME=LABEL"` into `(NAME, LABEL)`."""
    name, sep, label = text.partition("=")
    if not sep or not name.strip():
        raise argparse.ArgumentTypeError(f"expected NAME=LABEL such as mesh=fine, got {text!r}")
    return name.strip(), label


def _selection(pairs: Sequence[tuple[str, str]] | None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for name, label in pairs or ():
        out.setdefault(name, []).append(label)
    return out


def _build_parser(prog: str | None) -> argparse.ArgumentParser:
    parser = ArgumentParser(prog=prog, description="Run this experiment (see praxic.experiment_cli).")
    mode = parser.add_mutually_exclusive_group()
    parser.add_argument("--config", type=Path, help="Override the project settings file")
    parser.add_argument("--cache-dir", "--cache", type=Path, metavar="DIR",
                        help="Override the default cache directory for a local experiment")
    parser.add_argument("--json", action="store_true", help="print a JSON plan (--count) or local execution summary")
    parser.add_argument("--max-branches", type=int, help="cap a local run or count and mark the evidence partial")
    mode.add_argument("--count", action="store_true", help="dry run: report branch count and stage runs needed")
    mode.add_argument("--warmup", action="store_true", help="run only the first branch, to fill shared early steps")
    mode.add_argument("--collect", action="store_true", help="gather the cached results of every branch and save them")
    mode.add_argument(
        "--show-settings",
        action="store_true",
        help="print the resolved resources and workers (`setting KEY=VALUE` lines); runs nothing",
    )
    mode.add_argument("--pool-plan", metavar="RUN_ID", help="plan a pool run (a submission script does this): discover, size, write the manifest")
    mode.add_argument("--pool-worker", metavar="RUN_ID", help="be one worker of pool run RUN_ID")
    mode.add_argument("--pool-collect", metavar="RUN_ID", help="collect a finished pool run into --out (the collect job)")
    mode.add_argument("--pool-resume", metavar="RUN_ID", help="prepare an unfinished pool run for fresh workers")
    mode.add_argument("--pool-status", metavar="RUN_ID", help="show the workers, branches and tasks of a pool run")
    parser.add_argument(
        "--select",
        type=parse_select,
        action="append",
        metavar="NAME=LABEL",
        help="only branches whose compare(NAME) chose LABEL (repeat: same NAME = any of, different = all of)",
    )
    parser.add_argument(
        "--cores",
        type=parse_cores,
        metavar="N",
        help="run branches in parallel on this machine with at most N cores busy [the script's "
        "cores=, else 1]; inside a Slurm job at most the job's CPUs; not with --count, --warmup, "
        "--collect or the pool flags",
    )
    parser.add_argument(
        "--lazy",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="run every branch inside run.lazy(): independent stage calls of one branch run side by side "
        "[the script's lazy=, else off]",
    )
    pool = parser.add_argument_group("pool mode")
    pool.add_argument(
        "--workers",
        action="append",
        metavar="N[@PARTITION][:gpus=G,cpus=C,mem=M]",
        help="with --pool-plan (or --show-settings): worker jobs, repeatable for several classes "
        "[the script's workers=, else 4]",
    )
    pool.add_argument("--worker-cpus", type=parse_cores, metavar="C", help="with --pool-plan: cores per worker job [1]")
    pool.add_argument("--worker-mem", metavar="M", help="with --pool-plan: memory per worker job, e.g. 64G")
    pool.add_argument("--worker-class", metavar="NAME", help="with --pool-worker: this worker's class")
    pool.add_argument("--time-limit", metavar="T", help="with --pool-worker: the job's time limit (drains before it)")
    pool.add_argument("--idle-exit", type=float, metavar="S", help="with --pool-plan: idle workers exit after S seconds [600]")
    pool.add_argument("--continue-on-error", action="store_true", help="with --pool-plan: a failed branch doesn't stop the pool")
    pool.add_argument("--force", action="store_true", help="with --pool-resume: even if workers still look alive")
    parser.add_argument(
        "--resources",
        metavar="K=V,...",
        help="with --show-settings: default resources (cpus, time, mem-per-cpu, mem) over the script's "
        "resources=, key by key; a submission script sizes the pool workers from them",
    )
    parser.add_argument("--out", type=Path, help="save the run here (required with --collect)")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing saved run in --out")
    parser.add_argument(
        "--bundle",
        nargs="?",
        const="outputs",
        choices=BUNDLE_INCLUDES,
        default=None,
        help="with --out: link or copy artifacts into <out>/objects/ (outputs [default] or stages)",
    )
    parser.add_argument(
        "--allow-recompute",
        action="store_true",
        help="with --collect: run stages that are missing from the cache instead of refusing",
    )
    return parser


def _print_summary(report: ExperimentReport, label: str) -> None:
    failed = [b for b in report.branches if not b.ok]
    print(
        f"[{label}] branches: {len(report.branches)}, failed: {len(failed)}, "
        f"stage runs: {report.cache_misses} executed, {report.cache_hits} cached, {report.reused} reused, "
        f"{report.total_wall_time_s:.1f} s"
    )
    for b in failed:
        print(f"[{label}] branch {b.index} {b.choice_labels} failed: {b.error}", file=sys.stderr)


@dataclass(frozen=True)
class _Defaults:
    """The execution defaults an experiment script passes to `experiment_main`, validated."""

    resources: dict[str, Any]
    stage_resources: dict[str, dict[str, Any]]
    cores: int
    exclusive_stages: frozenset[str]
    workers: list[str]
    lazy: bool


def _validate_defaults(
    *,
    resources: Mapping[str, Any] | None,
    stage_resources: Mapping[str, Mapping[str, Any]] | None,
    cores: int = 1,
    exclusive_stages: Collection[str] | None = None,
    workers: int | str | Sequence[str] = DEFAULT_WORKERS,
    lazy: bool = False,
) -> _Defaults:
    from .pool import parse_worker_class

    if not isinstance(lazy, bool):
        raise ValueError(f"experiment_main: lazy must be True or False, got {lazy!r}")
    if isinstance(workers, bool):
        raise ValueError(f"experiment_main: workers must be a count such as 6 or specs such as ['6@cpu'], got {workers!r}")
    worker_specs = [str(workers)] if isinstance(workers, (int, str)) else [str(w) for w in workers]
    if not worker_specs:
        raise ValueError("experiment_main: workers must not be empty")
    for i, spec in enumerate(worker_specs):
        try:
            parse_worker_class(spec, index=i)
        except ValueError as exc:
            raise ValueError(f"experiment_main: {exc}") from None
    cores, norm_resources, per_stage, exclusive = _validate_local_options(
        cores=cores,
        resources=resources,
        stage_resources=stage_resources,
        exclusive_stages=exclusive_stages,
        where="experiment_main",
    )
    return _Defaults(
        resources=norm_resources,
        stage_resources=per_stage,
        cores=cores,
        exclusive_stages=exclusive,
        workers=worker_specs,
        lazy=lazy,
    )


def experiment_main(
    pipeline_fn: Callable[..., Any],
    *,
    argv: Sequence[str] | None = None,
    cache: Cache | None = None,
    prog: str | None = None,
    plan_env: str = PLAN_ENV,
    resume_hint: Callable[[str, str], str] | None = None,
    resources: Mapping[str, Any] | None = None,
    stage_resources: Mapping[str, Mapping[str, Any]] | None = None,
    cores: int = 1,
    exclusive_stages: Collection[str] | None = None,
    workers: int | str | Sequence[str] = DEFAULT_WORKERS,
    lazy: bool = False,
    **run_kwargs: Any,
) -> int:
    """Parse the command line, run `pipeline_fn` accordingly, and return a process exit code.

    The keyword arguments after `prog` are the script's execution defaults; the matching command
    line flag wins over each (`--resources` key by key):

    - `resources`: cpus, time, mem_per_cpu, mem, isolate and gpus of every stage call: the cores
      a stage holds (`cpus`), a memory contract (`mem`, or an explicit `mem_per_cpu` of
      `stage_resources`/`run_stage`), its NUMA isolation and GPUs. On the cluster the
      experiment-wide `cpus`/`time`/`mem_per_cpu` size the pool workers.
    - `stage_resources`: per stage name, resources over `resources` (below a call's own
      `run_stage(..., resources=)`).
    - `cores`, `exclusive_stages`: a plain `python3 sweep.py` runs its branches in parallel with
      at most `cores` cores busy, each stage holding its cpus from `resources` /
      `stage_resources` / `run_stage(..., resources=)` (`--cores` wins). Inside a Slurm job the
      script's `cores` is ignored and `--cores` may not exceed the job's CPUs; a pool worker
      always uses every CPU of its job, and `exclusive_stages` apply there too.
    - `workers`: the pool's worker jobs, a count (`6`) or class specs (`["6@cpu",
      "1@gpu:gpus=2"]`); `--workers` wins. Auto-capped to what the branches need.
    - `lazy`: run every branch inside `run.lazy()` (`--lazy` wins).

    The other `run_kwargs` go to `run_experiment` (e.g. `repeats=`, `stage_cache_modes=`,
    `continue_on_error=`); the mode flags override `select`, `dry_run`, `max_branches` and, for
    `--collect`, the cache modes.

    Exit codes: 0 success; 1 some branch failed (or a pool worker saw an abort); 2 `--collect`
    refused because stages are missing (or a usage error); 3 `--pool-collect` found the pool run
    unfinished (it prints how to resume it).

    Inside the process of a `@python_stage` function defined in this script it returns 0 at
    once, so loading the script to call that function doesn't start the experiment again.
    """
    if os.environ.get(PYTHON_STAGE_CHILD_ENV):
        return 0
    defaults = _validate_defaults(
        resources=resources,
        stage_resources=stage_resources,
        cores=cores,
        exclusive_stages=exclusive_stages,
        workers=workers,
        lazy=lazy,
    )
    for key in ("select", "dry_run", "probe_cache", "max_branches", "require_cached", "force_cache_mode", "lazy"):
        if key in run_kwargs:
            raise TypeError(f"experiment_main sets {key!r} from the command line; don't pass it")
    args = _build_parser(prog).parse_args(argv)

    def usage_error(message: str) -> int:
        if args.json:
            print(json.dumps({"status": "error", "error": message}))
        else:
            print(message, file=sys.stderr)
        return EXIT_USAGE

    pool_modes = [flag for flag, on in (
        ("--pool-plan", args.pool_plan), ("--pool-worker", args.pool_worker), ("--pool-collect", args.pool_collect),
        ("--pool-resume", args.pool_resume), ("--pool-status", args.pool_status),
    ) if on]
    # Applications with their own cache namespace retain their original
    # defaults unless they explicitly opt in with --config.
    cache_type = run_kwargs.get("context_type", RunContext).cache_type
    config = None
    if args.config is not None or (cache_type is Cache and (cache is None or type(cache) is Cache)):
        try:
            config = load_config(project=args.config)
            if args.cores is not None:
                config.cores(args.cores)
            if not (pool_modes or args.show_settings or args.collect):
                options = config.experiment_options()
                defaults = replace(defaults, cores=config.cores(fallback=defaults.cores),
                                   lazy=options.pop("lazy", defaults.lazy))
                limit = options.pop("max_branches", None)
                if args.max_branches is None and not args.warmup:
                    args.max_branches = limit
                run_kwargs.update(options)
                if args.bundle is None and config.get("cache.bundle") in ("outputs", "stages"):
                    args.bundle = config.get("cache.bundle")
        except (ValueError, OSError) as exc:
            if args.json:
                print(json.dumps({"status": "error", "error": str(exc)}))
            else:
                print(f"Configuration error: {exc}", file=sys.stderr)
            return EXIT_USAGE
    args.settings = config
    lazy_on = defaults.lazy if args.lazy is None else bool(args.lazy)
    if args.cache_dir is not None and (cache is not None or cache_type is not Cache or pool_modes or args.show_settings):
        return usage_error("--cache-dir requires a local experiment using the default cache")
    if args.json and (pool_modes or args.show_settings or args.collect):
        return usage_error("--json is for local plans and runs")
    if args.max_branches is not None:
        if args.max_branches < 1 or pool_modes or args.show_settings or args.collect or args.warmup:
            return usage_error("--max-branches needs a positive limit with a plain run or --count")
        run_kwargs["max_branches"] = args.max_branches
    if args.cores is not None:
        cluster = [flag for flag, on in (
            ("--count", args.count), ("--warmup", args.warmup),
            ("--collect", args.collect), ("--show-settings", args.show_settings),
        ) if on] + pool_modes
        if not cluster and os.environ.get("SLURM_ARRAY_TASK_ID"):
            cluster = ["a Slurm array task"]
        elif not cluster and args.cores > 1 and os.environ.get("SLURM_JOB_ID") and args.cores > _job_cpus():
            cluster = [f"more cores than this Slurm job has ({_job_cpus()}; use pool mode to run on more)"]
        if cluster:
            return usage_error(f"--cores is for a plain run; it doesn't go with {', '.join(cluster)}")
    pool_only = [flag for flag, on in (
        ("--workers", args.workers), ("--worker-cpus", args.worker_cpus), ("--worker-mem", args.worker_mem),
        ("--idle-exit", args.idle_exit), ("--continue-on-error", args.continue_on_error or None),
    ) if on is not None and on is not False]
    if pool_only and not args.pool_plan and not (args.show_settings and pool_only == ["--workers"]):
        return usage_error(f"{', '.join(pool_only)} go with --pool-plan")
    if (args.worker_class or args.time_limit) and not args.pool_worker:
        return usage_error("--worker-class and --time-limit go with --pool-worker")
    if args.force and not args.pool_resume:
        return usage_error("--force goes with --pool-resume")
    if args.show_settings:
        return _show_settings(args, defaults, lazy_on)
    if cache is None:
        try:
            if (args.cache_dir is not None and args.out is not None
                    and args.cache_dir.resolve().is_relative_to(args.out.resolve())):
                return usage_error("--cache-dir must be outside --out")
            cache = config.open_cache(args.cache_dir) if cache_type is Cache and config is not None else cache_type()
        except (OSError, ValueError, RuntimeError) as exc:
            if args.json:
                print(json.dumps({"status": "error", "error": str(exc)}))
            else:
                print(f"Cannot open cache: {exc}", file=sys.stderr)
            return EXIT_USAGE
    if pool_modes:
        return _pool_command(pipeline_fn, args, defaults, cache, run_kwargs, lazy_on, resume_hint)
    if args.collect and args.out is None:
        print("--collect needs --out DIR", file=sys.stderr)
        return EXIT_COLLECT_REFUSED
    selection = _selection(args.select)
    if selection:
        run_kwargs["select"] = selection

    if args.resources is not None:
        return usage_error("--resources goes with --show-settings (the script's resources= apply to a run)")

    try:
        return _local_command(pipeline_fn, args, defaults, cache, run_kwargs, selection, lazy_on, plan_env)
    except Exception as exc:
        if not args.json:
            raise
        # A failed command may have no report, for example when execution stops at the first error.
        print(json.dumps({"status": "error", "error": str(exc)}))
        return EXIT_BRANCH_FAILED


def _local_command(
    pipeline_fn: Callable[..., Any],
    args: argparse.Namespace,
    defaults: _Defaults,
    cache: Cache,
    run_kwargs: dict[str, Any],
    selection: Mapping[str, Any],
    lazy_on: bool,
    plan_env: str,
) -> int:
    # Keep diagnostic prints from the user's experiment off the JSON stream.
    def run_local(**options: Any) -> ExperimentReport:
        with contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext():
            return run_experiment(pipeline_fn, cache=cache, **options)

    if args.count:
        plan_path = os.environ.get(plan_env) or None
        if plan_path is not None:
            # The file exists only when this count finished: never leave an older plan behind.
            try:
                Path(plan_path).unlink(missing_ok=True)
            except OSError:
                pass
        with observe_stage_calls() as calls:
            report = run_local(dry_run=True, probe_cache=True, **run_kwargs)
        if plan_path is not None or args.json:
            plan = build_plan(
                report, cache=cache, calls=calls, resources=defaults.resources,
                stage_resources=defaults.stage_resources, exclusive_stages=defaults.exclusive_stages,
            )
            if plan_path is not None:
                try:
                    write_plan(plan_path, plan)
                except (OSError, ValueError, TypeError) as exc:
                    print(f"warning: could not write the {plan_env} plan to {plan_path}: {exc}", file=sys.stderr)
            if args.json:
                print(json.dumps(plan, indent=2, allow_nan=False))
                return EXIT_OK
        print(
            f"{report.cache_misses} stage runs needed, {report.cache_hits} already cached, "
            f"{report.reused} shared between branches"
        )
        stopped = [b for b in report.branches if b.dry_run_stopped is not None]
        if stopped:
            print(
                f"note: {len(stopped)} branch(es) stopped during dry run at a stage-output read "
                f"({stopped[0].dry_run_stopped}); later stage calls and compare()s are not counted"
            )
        print(f"branches: {len(report.branches)}")  # machine-readable; a submission script reads this line
        return EXIT_OK

    if (args.settings is not None and args.settings.get("machine.max_cores") is not None
            and (not args.collect or args.allow_recompute)):
        run_kwargs.update(_enforce_cores=True, resources=defaults.resources,
                          stage_resources=defaults.stage_resources)
    if args.collect:
        return _collect(pipeline_fn, args, cache, run_kwargs, selection, label="collect")
    if args.warmup:
        report = run_local(max_branches=1, **run_kwargs)
        label = "warmup"
    else:
        # A plain run: the script's `cores` applies, except inside a Slurm job, whose allocation
        # it could overrun (an explicit --cores up to the job's CPUs is fine).
        if args.cores is not None:
            local_cores = args.cores
        else:
            in_slurm = os.environ.get("SLURM_JOB_ID") or os.environ.get("SLURM_ARRAY_TASK_ID")
            local_cores = 1 if in_slurm else defaults.cores
        run_kwargs.update(
            cores=local_cores,
            resources=defaults.resources,
            stage_resources=defaults.stage_resources,
            exclusive_stages=defaults.exclusive_stages,
            lazy=lazy_on,
        )
        report = run_local(**run_kwargs)
        label = "run"
    if args.settings is not None:
        report.configuration = args.settings.experiment_record(
            run_kwargs, cores=run_kwargs.get("cores", 1), bundle=args.bundle or "link",
            verify_hashes=cache.verify_hashes,
        )
        if args.warmup:
            report.configuration["execution"]["max_branches"] = 1
    return _finish(report, label, args, selection)


def _collect(
    pipeline_fn: Callable[..., Any],
    args: argparse.Namespace,
    cache: Cache,
    run_kwargs: dict[str, Any],
    selection: Mapping[str, Any],
    *,
    label: str,
    tolerate_failures: bool = False,
) -> int:
    """Gather every branch from the cache (read-only) and save it to `--out`. Refuses when a
    stage is missing, unless `--allow-recompute`; with `tolerate_failures` (a pool run with
    `continue_on_error`) a branch whose stages are missing is reported as failed instead."""
    collect_kwargs = dict(run_kwargs, cache_mode="read_only", stage_cache_modes={}, force_cache_mode="read_only")
    if not args.allow_recompute:
        # Enforce cache hits at the point of use (under one lease) so a concurrent eviction
        # between a dry-run check and the real pass can never execute a stage.
        collect_kwargs["continue_on_error"] = tolerate_failures
        try:
            report = run_experiment(pipeline_fn, cache=cache, require_cached=True, **collect_kwargs)
        except CacheMissError as miss:
            check = run_experiment(pipeline_fn, cache=cache, dry_run=True, **collect_kwargs)
            missing = [(b.index, s.stage) for b in check.branches for s in b.stages if s.executed]
            if missing:
                shown = ", ".join(f"branch {i}: {stage}" for i, stage in missing[:10])
                more = f" (and {len(missing) - 10} more)" if len(missing) > 10 else ""
                detail = f"{len(missing)} stage runs are not in the cache ({shown}{more})"
            else:
                detail = f"stage '{miss.stage_name}' missed the cache during collection"
            print(
                f"Refusing to collect: {detail}. "
                "Did a worker or task fail, or run with a different build? Resume the run, or pass "
                "--allow-recompute to compute them here.",
                file=sys.stderr,
            )
            return EXIT_COLLECT_REFUSED
    else:
        report = run_experiment(pipeline_fn, cache=cache, **collect_kwargs)
    return _finish(report, label, args, selection)


def _finish(report: ExperimentReport, label: str, args: argparse.Namespace, selection: Mapping[str, Any]) -> int:
    if not args.json:
        print(report.format_table())
        _print_summary(report, label)
    bundle_failed = False
    saved = None
    summary = None
    if args.out is not None:
        partial = bool(selection)
        bundle_mode = "link_or_copy" if args.bundle is not None else "link"
        bundle_include = args.bundle if args.bundle is not None else "outputs"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            saved = report.save(
                args.out,
                overwrite=args.overwrite,
                allow_partial=partial,
                bundle=bundle_mode,
                include=bundle_include,
            )
        summary = report._last_bundle_summary
        if not args.json:
            print(f"[{label}] saved to {saved}")
        if summary is not None and not args.json:
            if summary.copied:
                print(
                    f"[{label}] bundled {summary.copied} copied ({format_bytes(summary.copied_bytes)})"
                    f"{f', {summary.linked} linked' if summary.linked else ''}"
                )
            elif summary.left_in_cache > 0:
                where = str(report.cache_root) if report.cache_root is not None else "the cache"
                print(
                    f"[{label}] {summary.left_in_cache} result file(s) ({format_bytes(summary.left_in_cache_bytes)}) "
                    f"are only in {where}; keep them with: python3 -m praxic run bundle {saved}"
                )
            if args.bundle is not None and summary.missing > 0:
                print(
                    f"[{label}] error: {summary.missing} artifact(s) missing while bundling: "
                    f"{', '.join(summary.missing_objects[:10])}",
                    file=sys.stderr,
                )
                bundle_failed = True
    failed = [b.index for b in report.branches if not b.ok]
    if args.json:
        bundle_failed = bool(args.bundle is not None and summary and summary.missing)
        limited = bool(selection) or report.branch_limit is not None
        status = "failed" if failed or bundle_failed else "partial" if limited or not report.branches else "complete"
        print(json.dumps({
            "format": "praxic-execution-summary", "version": 1, "status": status, "mode": label,
            "branches": len(report.branches), "branch_limit": report.branch_limit, "failed": failed,
            "executed": report.cache_misses, "cached": report.cache_hits, "reused": report.reused,
            "wall_time_s": report.total_wall_time_s, "warning_count": len(report.warnings),
            "report": str(saved / "report.json") if saved is not None else None,
            "bundle": None if summary is None else {
                "linked": summary.linked, "copied": summary.copied, "cache_only": summary.left_in_cache,
                "missing": summary.missing,
            },
        }, indent=2, allow_nan=False))
    return EXIT_BRANCH_FAILED if (bundle_failed or failed) else EXIT_OK


def _cli_resources(args: argparse.Namespace, defaults: _Defaults) -> dict[str, Any]:
    """The script's `resources` with `--resources` over them, key by key."""
    from .resources import parse_resources

    return {**defaults.resources, **(parse_resources(args.resources, where="--resources") if args.resources else {})}


def _job_cpus() -> int:
    """CPUs of this Slurm job: `SLURM_CPUS_PER_TASK`, else the CPUs this process may run on."""
    try:
        n = int(os.environ.get("SLURM_CPUS_PER_TASK", ""))
        if n > 0:
            return n
    except ValueError:
        pass
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def _show_settings(args: argparse.Namespace, defaults: _Defaults, lazy_on: bool) -> int:
    """Print the resolved execution settings for a submission script, without creating a cache or
    running the pipeline. Only `--resources`, `--workers` and `--lazy` may be combined with it."""
    from .pool import parse_worker_class
    from .resources import DEFAULT_RESOURCES, merge_resources

    extra = [
        flag for flag, value in (
            ("--select", args.select), ("--out", args.out), ("--overwrite", args.overwrite or None),
            ("--bundle", args.bundle), ("--allow-recompute", args.allow_recompute or None),
            ("--cores", args.cores),
        ) if value is not None
    ]
    if extra:
        print(f"--show-settings takes only --resources, --workers and --lazy, not {', '.join(extra)}", file=sys.stderr)
        return EXIT_USAGE
    try:
        res = merge_resources(DEFAULT_RESOURCES, _cli_resources(args, defaults))
        specs = args.workers if args.workers else defaults.workers
        classes = [parse_worker_class(spec, index=i) for i, spec in enumerate(specs)]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return EXIT_USAGE
    # Machine-readable; a submission script reads these lines.
    print(f"setting cpus={res['cpus']}")
    print(f"setting time={res['time']}")
    print(f"setting mem_per_cpu={res.get('mem_per_cpu', '')}")
    print(f"setting mem={res.get('mem', '')}")
    print(f"setting workers={sum(c.count for c in classes)}")
    print(f"setting worker_specs={' '.join(specs)}")
    print(f"setting lazy={'1' if lazy_on else '0'}")
    return EXIT_OK


def _pool_command(
    pipeline_fn: Callable[..., Any],
    args: argparse.Namespace,
    defaults: _Defaults,
    cache: Cache,
    run_kwargs: dict[str, Any],
    lazy_on: bool,
    resume_hint: Callable[[str, str], str] | None,
) -> int:
    """`--pool-plan`, `--pool-worker`, `--pool-collect`, `--pool-resume` and `--pool-status`."""
    from . import pool as _pool
    from .resources import time_seconds

    if args.resources is not None:
        print("the pool flags don't go with --resources", file=sys.stderr)
        return EXIT_USAGE
    selection = _selection(args.select)
    if args.pool_status:
        try:
            st = _pool.pool_status(cache, args.pool_status)
        except (ValueError, RuntimeError) as exc:
            print(exc, file=sys.stderr)
            return EXIT_USAGE
        print(f"pool {st['run_id']}: {'complete' if st['complete'] else 'aborted' if st['aborted'] else 'running or unfinished'}")
        print(f"  branches: {st['branches']}")
        print(f"  tasks:    {st['tasks']}")
        for w in st["workers"]:
            age = w["heartbeat_age_s"]
            print(f"  worker {w['wid']} [{w['cls']}]: {'exited' if w['exited'] else 'draining' if w['draining'] else 'up'}"
                  f"{'' if age is None else f', heartbeat {age:.0f} s ago'}")
        if st["aborted"]:
            print(f"  abort: {st['aborted']}")
        return EXIT_OK
    if args.pool_resume:
        try:
            info = _pool.resume_pool(cache, args.pool_resume, force=args.force)
            manifest = _pool.read_manifest(_pool.PoolPaths(cache.root, args.pool_resume))
        except (ValueError, RuntimeError) as exc:
            print(exc, file=sys.stderr)
            return EXIT_USAGE
        print(f"[pool] resuming {info['run_id']}: {len(info['dead_workers'])} old worker(s), "
              f"{info['claims_removed']} claim(s) cleared"
              f"{', abort moved to ' + info['abort_moved_to'] if info['abort_moved_to'] else ''}")
        _print_pool_classes(info["run_id"], [_pool.WorkerClass.from_json(c) for c in manifest["workers"]])
        return EXIT_OK
    if args.pool_plan:
        if selection:
            run_kwargs = dict(run_kwargs)
        try:
            specs = args.workers if args.workers else defaults.workers
            classes = [_pool.parse_worker_class(spec, index=i) for i, spec in enumerate(specs)]
            if args.worker_mem is not None:
                from .memory import parse_memory_size

                parse_memory_size(args.worker_mem)
            plan = _pool.plan_pool(
                pipeline_fn,
                cache=cache,
                script=sys.argv[0] if sys.argv and sys.argv[0] else "experiment.py",
                workers=classes,
                run_id=args.pool_plan,
                select=selection or None,
                lazy=lazy_on,
                continue_on_error=bool(args.continue_on_error or run_kwargs.get("continue_on_error")),
                resources=defaults.resources,
                stage_resources=defaults.stage_resources,
                exclusive_stages=sorted(defaults.exclusive_stages),
                worker_cpus=args.worker_cpus,
                worker_mem=args.worker_mem,
                idle_exit_s=args.idle_exit,
                run_options=run_kwargs,
            )
        except ValueError as exc:
            print(f"pool plan refused: {exc}", file=sys.stderr)
            return EXIT_USAGE
        capped = "" if plan.needed is None or plan.total_workers >= plan.requested else (
            f" (capped from {plan.requested}: the branches can keep {plan.needed} busy)")
        trunc = f", {plan.truncated} found further while running" if plan.truncated else ""
        print(f"[pool] {plan.branches} branch(es){trunc}; {plan.total_workers} worker(s){capped}")
        if args.worker_cpus and args.worker_cpus < plan.max_stage_cpus:
            print(f"[pool] warning: a stage asks for {plan.max_stage_cpus} cpus but workers get {args.worker_cpus}; "
                  "it runs on all of a worker's cores instead", file=sys.stderr)
        print(f"pool-stage-cpus {plan.max_stage_cpus}")  # machine-readable; a submission script sizes workers by it
        _print_pool_classes(plan.run_id, plan.workers)
        return EXIT_OK
    if args.pool_worker:
        time_limit = None
        if args.time_limit:
            try:
                time_limit = float(time_seconds(args.time_limit)) or None
            except ValueError as exc:
                print(exc, file=sys.stderr)
                return EXIT_USAGE
        try:
            worker = _pool.PoolWorker(
                pipeline_fn, cache=cache, run_id=args.pool_worker, worker_class=args.worker_class,
                time_limit_s=time_limit, run_options=run_kwargs,
            )
        except (ValueError, RuntimeError) as exc:
            print(exc, file=sys.stderr)
            return EXIT_USAGE
        return worker.run()
    # --pool-collect
    if args.out is None:
        print("--pool-collect needs --out DIR", file=sys.stderr)
        return EXIT_COLLECT_REFUSED
    try:
        manifest = _pool.read_manifest(_pool.PoolPaths(cache.root, args.pool_collect))
        ok, why = _pool.collect_status(cache, args.pool_collect)
    except (ValueError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        return EXIT_USAGE
    if not ok:
        script = manifest.get("script") or "EXPERIMENT.py"
        print(f"[collect] not collecting: {why}", file=sys.stderr)
        hint = (resume_hint(script, args.pool_collect) if resume_hint else
                f"run {script} --pool-resume {args.pool_collect} before restarting workers")
        print(f"[collect] {hint}", file=sys.stderr)
        return EXIT_POOL_INCOMPLETE
    sel = manifest.get("select") or {}
    if sel:
        run_kwargs = dict(run_kwargs, select=sel)
    return _collect(pipeline_fn, args, cache, run_kwargs, sel, label="collect",
                    tolerate_failures=bool(manifest.get("continue_on_error")))


def _print_pool_classes(run_id: str, classes: Sequence[Any]) -> None:
    print(f"pool-run-id {run_id}")  # machine-readable; a submission script reads these lines
    for c in classes:
        print(f"pool-class {c.name}|{c.count}|{c.partition or '-'}|{c.cpus or '-'}|{c.mem or '-'}|{c.gpus or 0}")
