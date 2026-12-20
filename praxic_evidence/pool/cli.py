"""Public commands for the project host, allocation workers and read-only clients."""

from pathlib import Path

from .. import dispatch
from ..policy import Policy
from ..records import nonempty, require
from ..store import parse
from . import Pool, Task, WorkerClass, prepare, slurm
from .journal import read


def register(parser):
    actions = parser.add_subparsers(dest="action", required=True)

    def spool(name, purpose):
        action = actions.add_parser(name, help=purpose, description=purpose)
        if name == "prepare":
            action.add_argument("plan", type=Path, help="Trusted JSON plan")
        action.add_argument("directory", type=Path, help="Shared pool directory")
        return action

    save = actions.add_parser("save", help="Save a reusable experiment from a pool plan")
    save.add_argument("plan", type=Path, help="Trusted JSON plan")
    save.add_argument("--text", required=True, help="Experiment description")
    save.add_argument("--scope", required=True, help="Scientific scope as text or a JSON object")
    saved = actions.add_parser("prepare-saved", help="Stage a saved native experiment")
    saved.add_argument("experiment", help="Saved plan ID")
    saved.add_argument("directory", type=Path, help="Shared pool directory")
    saved.add_argument("--run-id", required=True)
    spool("prepare", "Freeze tasks and source bytes on the evidence host")
    spool("plan", "Suggest placements and worker classes without launching work")
    spool("status", "Read the saved worker, task and allocation states")
    collect = spool("collect", "Verify the pool and its output bytes without running code")
    collect.add_argument("--expected", type=Path, help="File containing a JSON array of task IDs")

    worker = spool("worker", "Run one long-lived allocation worker")
    worker.add_argument("--class", dest="worker_class", required=True, metavar="NAME")
    worker.add_argument("--seconds", type=int, help="Shorten the worker's walltime")
    local = spool("local", "Run trusted tasks using disjoint local allocations")
    local.add_argument("--memory", type=int, help="Total local memory budget in MiB")
    local.add_argument("--timeout", type=int, help="Local launcher deadline in seconds")
    local.add_argument(
        "--class",
        dest="workers",
        action="append",
        metavar="NAME",
        help="Repeat once per desired worker in the first round",
    )
    for action in (worker, local):
        action.add_argument("--cpus", type=int, nargs="+", help="Allowed Linux CPU IDs")
        action.add_argument("--devices", nargs="+", help="Assigned CUDA indices or UUIDs")

    spool("recover", "Accept durable outcomes and release lost workers without launching work")
    spool("sync", "Refresh Slurm job records and recover ended workers without submitting jobs")
    retry = spool("retry", "Authorize a new attempt after investigating an unknown outcome")
    retry.add_argument("task")
    retry.add_argument("--reason", required=True)
    publish = spool("publish", "Import a checked snapshot on the evidence host")
    publish.add_argument("--partial", action="store_true", help="Publish completed branches now")
    cancel = spool("cancel", "Stop new work, drain active workers and withdraw queued jobs")
    cancel.add_argument("--reason", required=True)
    cancel.add_argument("--force", action="store_true", help="Also interrupt running commands")
    extend = spool("extend", "Increase the lifetime allocation budget")
    extend.add_argument("--max-allocations", type=int, required=True)
    extend.add_argument("--reason", required=True)
    actions.add_parser("inspect", help="Check a published run offline").add_argument("run_id")

    submit = spool("submit", "Reconcile Slurm jobs and request workers under the allocation cap")
    submit.add_argument("--follow", action="store_true", help="Replenish jobs up to the budget")
    submit.add_argument(
        "--poll-seconds", type=float, default=15, help="Follow interval (default 15)"
    )
    reconcile = spool("reconcile", "Record the investigated outcome of an ambiguous sbatch call")
    reconcile.add_argument("name", help="Unique job name shown by status")
    result = reconcile.add_mutually_exclusive_group(required=True)
    result.add_argument("--job-id", type=int, help="The job accepted by Slurm")
    result.add_argument("--not-submitted", action="store_true", help="Confirm no job was accepted")
    reconcile.add_argument("--reason", required=True)


def _options(plan, *, save=False):
    options = parse(read(plan))
    require(
        isinstance(options, dict)
        and (save or "run_id" in options)
        and {"allocation_limit", "tasks", "classes"} <= options.keys()
        and isinstance(options["tasks"], list)
        and all(isinstance(t, dict) for t in options["tasks"])
        and isinstance(options["classes"], list)
        and isinstance(options.get("partitions", {}), dict)
        and all(isinstance(options.get(k, []), list) for k in ("sources", "runtimes")),
        "Expected a pool plan with allocation_limit, tasks, classes and a run_id to submit",
        "invalid_plan",
    )
    options["tasks"] = [Task.load(t) for t in options["tasks"]]
    options["classes"] = [WorkerClass(**c) for c in options["classes"]]
    options["policy"] = Policy(**options.get("policy", {}))
    if options.get("expand") is not None:
        options["expand"] = plan.parent / options["expand"]
    return options


def _prepared(pool):
    return {"submission": pool.submission, "directory": str(pool.directory), "plan": pool.plan()}


def run(store, study, action, **args):
    if action in ("save", "prepare-saved"):
        from ..science import Science

        science = Science(store, study=study)
        if action == "prepare-saved":
            saved = science.open_experiment(args["experiment"])
            return _prepared(saved.prepare_pool(args["run_id"], directory=args["directory"]))
        plan = args["plan"]
        options = _options(plan, save=True)
        options.pop("run_id", None)
        scope = args["scope"]
        if scope.lstrip().startswith("{"):
            scope = parse(scope.encode())
        saved = science.pool_plan(args["text"], cwd=plan.parent, scope=scope, **options)
        return {"id": saved.id, "engine": "native", "study": study}
    if action == "prepare":
        plan = args["plan"]
        pool = prepare(store, study, cwd=plan.parent, directory=args["directory"], **_options(plan))
        return _prepared(pool)
    if action == "inspect":
        return dispatch.inspect_run(store, args["run_id"])
    pool = Pool(args.pop("directory"))
    if action == "publish":
        return pool.publish(store, **args)
    if action == "collect":
        expected = args["expected"]
        if expected is not None:
            expected = parse(read(expected))
            require(
                isinstance(expected, list) and all(nonempty(t) for t in expected),
                "Expected a JSON array of task IDs",
                "invalid_inventory",
            )
        return pool.collect(expected)
    if action == "submit":
        return slurm.submit(pool, **args)
    if action == "sync":
        return slurm.sync(pool)
    if action == "reconcile":
        return slurm.reconcile(pool, args["name"], job_id=args["job_id"], reason=args["reason"])
    if action == "retry":
        pool.retry(args["task"], reason=args["reason"])
        return pool.status()
    if action == "recover":
        pool.recover()
        return pool.status()
    commands = {
        "cancel": pool.cancel,
        "extend": pool.extend,
        "local": pool.run_local,
        "worker": pool.worker,
        "status": pool.status,
        "plan": pool.plan,
    }
    return commands[action](**args)


def exit_code(action, result):
    if action == "worker":
        return int(result["state"] != "exited")
    if action == "local":
        return int(result["status"] != "succeeded")
    if action == "submit":
        return int(
            result["reason"] not in ("submitted", "waiting", "complete")
            or (result["complete"] and result["status"] != "succeeded")
        )
    return 0
