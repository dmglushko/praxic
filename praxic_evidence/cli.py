"""One local command line. Only explicit writes create records."""

import argparse
import base64
import subprocess
import sys
from pathlib import Path

from . import __version__, capture, json_codec, records, science_lean, workflow
from .policy import Policy
from .pool import cli as pool_cli
from .records import require
from .science import Science
from .store import Error, Store, canonical, digest, parse


class Parser(argparse.ArgumentParser):
    def error(self, message):
        error = Error("usage", f"{message}. See {self.prog} --help")
        if self.get_default("core"):
            error.operation = self.prog.split()[1]
        raise error


def parser():
    from .core_cli import register

    app = Parser(
        prog="praxic",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Capture computational evidence and check scientific findings.\n\n"
            "Check received evidence against an independent pin\n"
            "  praxic --root COPY verify ID --snapshot PIN\n"
            "  praxic --root COPY rebuild LOCAL --snapshot PIN\n\n"
            "Read a local finding without running code\n"
            "  praxic --root LOCAL --json review ID --snapshot PIN --include paths,legend\n\n"
            "Discover project operations and arguments\n"
            "  praxic api --describe verify"
        ),
    )
    app.add_argument("--version", action="version", version=__version__)
    app.add_argument("--root", type=Path, default=Path.cwd(), help="Project containing .praxic")
    app.add_argument("--study", default="default", help="Group new records under this name")
    app.add_argument("--json", action="store_true", help="Compact machine-readable JSON")
    commands = app.add_subparsers(dest="command", metavar="COMMAND", required=True)
    register(commands)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text)

    command("init", "Create the local evidence store or recover a journal")
    rebuild = command("rebuild", "Check a pinned inventory and rebuild indexes in a new project")
    rebuild.add_argument("destination", type=Path)
    rebuild.add_argument("--snapshot", required=True, help="Independently saved inventory digest")
    science = command("science", "Inspect scientific evidence and check Lean proofs")
    actions = science.add_subparsers(dest="action", required=True)
    catalog = actions.add_parser("catalog", help="Find scientific objects across the project")
    catalog.add_argument("--snapshot", help="Require this exact record inventory digest")
    for field in ("role", "status", "metric", "case-id", "experiment"):
        catalog.add_argument("--" + field, help=f"Match this {field} exactly")
    catalog.add_argument("--in-study", help="Restrict the catalog to this study")
    catalog.add_argument("--text", help="Find text in object descriptions, ignoring case")
    catalog.add_argument("--math", action="store_true", help="Include every Lean declaration")
    export_lean = actions.add_parser(
        "export-lean", help="Generate ordinary importable Lean modules"
    )
    export_lean.add_argument("directory", type=Path)
    export_lean.add_argument("--module", default="Praxic")
    export_lean.add_argument("--bind", action="append", required=True, metavar="NAME=ID")
    import_lean = actions.add_parser(
        "import-lean", help="Compile and inspect a trusted Lean project"
    )
    import_lean.add_argument("path", type=Path)
    import_lean.add_argument("--toolchain", type=Path, required=True)
    import_lean.add_argument(
        "--scope", help="Text or JSON object, defaults to the export's scope or study"
    )
    import_lean.add_argument("--target", action="append", default=[], metavar="DECL=ID")
    import_lean.add_argument("--reasoning", action="append", default=[], metavar="DECL=TEXT")
    agreement = actions.add_parser("link-result", help="Check agreement with a copied integer")
    agreement.add_argument("key", metavar="DECLARATION")
    agreement.add_argument("result", metavar="RESULT")
    for action, purpose in (
        ("accept", "Accept an assumption on trust"),
        ("support", "Accept an assumption on the strength of named evidence"),
        ("justify", "Attach an imported proof to a matching exported proposition"),
    ):
        change = actions.add_parser(action, help=purpose)
        change.add_argument("key")
        change.add_argument("--reason", required=True)
        if action == "support":
            change.add_argument("--evidence", action="append", required=True, metavar="ID")
        if action == "justify":
            change.add_argument("--proof", required=True, metavar="ID")
    file = actions.add_parser("file", help="Copy a file Result to a new file without running code")
    file.add_argument("key")
    file.add_argument("--output", type=Path, required=True)
    file.add_argument("--snapshot")
    export = actions.add_parser("export", help="Copy a conclusion and the entire project inventory")
    export.add_argument("key")
    export.add_argument("destination", type=Path, help="New directory for all records and blobs")
    export.add_argument("--snapshot", required=True, help="Expected record inventory digest")
    withdraw = actions.add_parser("withdraw", help="Record a withdrawal or supersession")
    withdraw.add_argument("key")
    withdraw.add_argument("--reason", required=True)
    withdraw.add_argument("--replacement", help="Record ID of the new version")
    withdraw.add_argument("--snapshot")
    configure = actions.add_parser(
        "configure", help="Derive a pool or local plan without executing it"
    )
    configure.add_argument("key", help="Existing plan ID")
    configure.add_argument("--jobs", type=int, help="Maximum concurrent stages (1 for serial)")
    configure.add_argument("--stage-seconds", type=int)
    configure.add_argument("--allocation-limit", type=int, help="Maximum concurrent pool workers")
    configure.add_argument(
        "--settings",
        type=Path,
        help="JSON object of pool settings: classes, partitions, slurm_memory, "
        "slurm_mpi, sharing and study limits",
    )
    configure.add_argument("--max-allocations", type=int, help="Lifetime pool job budget")
    configure.add_argument("--max-compute-seconds", type=int, help="Pool compute budget")
    configure.add_argument("--max-storage-bytes", type=int, help="Pool output budget")
    configure.add_argument(
        "--partition",
        action="append",
        metavar="CLASS=NAME",
        help="Slurm partition per worker class. Replaces the saved mapping.",
    )
    configure.add_argument("--slurm-memory", choices=["per_node", "per_cpu"])
    sharing = configure.add_mutually_exclusive_group()
    sharing.add_argument("--sharing", type=Path, help="Shared computation directory")
    sharing.add_argument("--no-sharing", action="store_true", help="Leave shared computation")
    configure.add_argument("--policy", type=Path, help="Replace the policy from versioned JSON")
    configure.add_argument("--cpus", type=int, nargs="+", help="Change the worker CPU mask")
    history = actions.add_parser("history", help="List submissions and attempts for a saved plan")
    history.add_argument("key")
    launch = actions.add_parser(
        "run", help="Execute trusted saved code or resume a named submission"
    )
    launch.add_argument("key")
    launch.add_argument("--run-id", required=True)
    launch.add_argument("--directory", type=Path, help="Queue directory for a saved pool")
    launch.add_argument("--timeout", type=int, default=600, help="Scheduler time limit in seconds")
    scenario = actions.add_parser("what-if", help="Preview loss of evidence without changing it")
    scenario.add_argument("keys", metavar="ID", nargs="*", help="Objects or evidence to omit")
    scenario.add_argument(
        "--digest", action="append", default=[], help="Omit all uses of these bytes"
    )
    scenario.add_argument("--snapshot")
    for action, purpose in (
        ("brief", "Read the finding, supporting evidence and related notes"),
        ("symbols", "Show a display formula with the case and metric behind each result"),
        ("status", "Inspect an object and its current proof paths"),
        ("trace", "Trace a statement to its premises and experiments"),
        ("impact", "Find downstream dependencies"),
        ("lean-source", "Read a declaration and its original Lean module"),
    ):
        query = actions.add_parser(action, help=purpose)
        query.add_argument("key")
        query.add_argument("--snapshot", help="Require this exact record inventory digest")
        if action in ("trace", "impact"):
            query.add_argument("--files", action="store_true", help="Include the file inventory")
        if action == "impact":
            query.add_argument(
                "--digest", action="store_true", help="Start at all uses of a file digest"
            )
    for action, purpose in (
        ("prove", "Prove a statement from ordered premises with one Lean term"),
        ("proof-source", "Show the Lean module prove would compile, without running Lean"),
    ):
        prove = actions.add_parser(action, help=purpose)
        prove.add_argument("key", metavar="STATEMENT")
        prove.add_argument(
            "--using", action="append", default=[], metavar="ID", help="Next premise, in order"
        )
        prove.add_argument("--proof", type=Path, required=True, help="File with the Lean term")
        if action == "prove":
            prove.add_argument("--toolchain", type=Path, required=True)
    replay = actions.add_parser("replay", help="Recheck saved Lean proofs without writing records")
    replay.add_argument("key", nargs="?", help="Statement ID or one saved proof ID")
    replay.add_argument(
        "--all", action="store_true", help="Audit every science proof in this project"
    )
    replay.add_argument("--toolchain", type=Path, required=True, help="Trusted Lean release root")
    replay.add_argument("--snapshot", help="Require this exact record inventory digest")
    replay.add_argument(
        "--max-proofs", type=int, help="Refuse a larger audit before executing Lean"
    )
    replay.add_argument("--timeout", type=int, help="Maximum seconds per Lean project build")
    replay.add_argument(
        "--require-supported", action="store_true", help="Also fail without current live support"
    )
    pool_cli.register(command("pool", "Plan, run and verify a native worker pool"))
    flows = command("flow", "Plan, run or resume a local workflow").add_subparsers(
        dest="action", required=True
    )
    for action, purpose in (
        ("plan", "Inspect known cache matches without writes"),
        ("run", "Run trusted steps or resume the same ID"),
    ):
        p = flows.add_parser(action, help=purpose)
        p.add_argument("plan", type=Path)
        p.add_argument("--run-id", required=action == "run")
    flows.add_parser("status", help="Inspect a recorded workflow").add_argument("run_id")
    p = command("run", "Capture an explicit command. Use -- /path/to/program ARG ...")
    p.add_argument("--cwd", type=Path, default=Path.cwd())
    p.add_argument("--code", action="append", default=[])
    p.add_argument("--input", dest="inputs", action="append", default=[])
    p.add_argument("--conditions", type=parse, help="JSON object describing the conditions")
    p.add_argument("--token", help="Unique submission token for safe resubmission")
    p.add_argument("--retry-of", help="Previous execution ID for a new attempt")
    p.add_argument("--timeout", type=float, help="Wall time limit in seconds")
    p.add_argument("argv", nargs=argparse.REMAINDER)
    command("import", "Copy an existing file into the store").add_argument("path", type=Path)
    p = command("note", "Record an observation, decision or hypothesis")
    p.add_argument("text")
    p.add_argument("--about", action="append", default=[])
    for name, field in (("object", "target"), ("dispose", "objection")):
        p = command(
            name, "Challenge a record" if name == "object" else "Record a trusted resolution"
        )
        p.add_argument(field)
        p.add_argument("--reason", required=True)

    p = command("list", "Find records in all studies")
    p.add_argument("--kind")
    p.add_argument("--in-study")
    command("show", "Show one record as saved").add_argument("key")
    p = command("read", "Stream verified artifact bytes to stdout, or Base64 with --json")
    p.add_argument("key")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument(
        "--diagnostic", action="store_true", help="Allow failed or partial stream logs"
    )
    modes.add_argument(
        "--blob",
        action="store_true",
        help="Read stored bytes by digest only, without an artifact check",
    )
    for name, purpose in (
        ("trace", "Trace an object to its premises and experiments"),
        ("impact", "Find downstream dependencies"),
    ):
        p = commands.add_parser(name, help=purpose, description=purpose)
        p.set_defaults(core=True)
        p.add_argument("key")
        p.add_argument("--snapshot", help="Require this exact record inventory digest")
        p.add_argument(
            "--files",
            action="store_true",
            help="Include paths, digests and availability of stored files",
        )
        if name == "impact":
            p.add_argument(
                "--digest",
                action="store_true",
                help="Find all references to this exact file digest",
            )
    return app


WRITES = {
    "run": capture.run,
    "import": capture.import_file,
    "note": records.note,
    "object": records.objection,
    "dispose": records.disposition,
}


def _pool_settings(args):
    """Collect pool settings from a JSON file and individual flags. None if absent."""
    pool = {}
    if args.get("settings"):
        pool = parse(args["settings"].read_bytes())
        require(isinstance(pool, dict), "Expected a JSON object of pool settings", "usage")
    flags = {
        "max_allocations": args.get("max_allocations"),
        "max_compute_seconds": args.get("max_compute_seconds"),
        "max_storage_bytes": args.get("max_storage_bytes"),
        "slurm_memory": args.get("slurm_memory"),
        "sharing": str(args["sharing"].absolute()) if args.get("sharing") else None,
        "partitions": _named(args["partition"]) if args.get("partition") else None,
    }
    for key, value in flags.items():
        if value is not None:
            require(key not in pool, f"{key} appears in both --settings and a flag", "usage")
            pool[key] = value
    if args.get("no_sharing"):
        require("sharing" not in pool, "sharing appears in both --settings and a flag", "usage")
        pool["sharing"] = None
    return pool or None


def _named(items):
    result = {}
    for item in items:
        name, _, value = item.partition("=")
        require(name and value and name not in result, "Use distinct NAME=VALUE pairs", "usage")
        result[name] = value
    return result


def dispatch(store, study, command, **args):
    if command == "science":
        graph = Science(store, study=study)
        action = args["action"]
        if action == "catalog":
            filters = ("snapshot", "role", "metric", "status", "case_id", "experiment", "text")
            return graph.catalog(
                study=args.get("in_study"),
                math=args.get("math", False),
                **{k: args.get(k) for k in filters},
            )
        if action == "export-lean":
            return graph.export_lean(args["directory"], _named(args["bind"]), module=args["module"])
        if action == "import-lean":
            scope = args["scope"]
            if scope and scope.lstrip().startswith("{"):
                scope = parse(scope)
            return graph.import_lean(
                args["path"],
                scope=scope,
                toolchain=args["toolchain"],
                targets=_named(args["target"]),
                reasoning=_named(args["reasoning"]),
            )
        if action == "what-if":
            return graph.what_if(*args["keys"], digests=args["digest"], snapshot=args["snapshot"])
        key = args["key"]
        if action == "link-result":
            return graph[graph.link_result(key, args["result"])]
        if action == "accept":
            return graph[graph.accept(key, reasoning=args["reason"])]
        if action == "support":
            return graph[graph.support(key, evidence=args["evidence"], reasoning=args["reason"])]
        if action == "justify":
            return graph[graph.justify(key, theorem=args["proof"], reasoning=args["reason"])]
        if action == "file":
            content = graph.read_file(key, snapshot=args["snapshot"])
            with args["output"].open("xb") as stream:
                stream.write(content)
            return {
                "id": key,
                "sha256": digest(content),
                "bytes": len(content),
                "output": str(args["output"]),
            }
        if action == "export":
            return graph.export(key, args["destination"], snapshot=args["snapshot"])
        if action == "withdraw":
            change = graph.retract(
                key,
                reason=args["reason"],
                replacement=args["replacement"],
                snapshot=args["snapshot"],
            )
            result = graph.status(key)
            return {
                "id": key,
                "change": change,
                "status": result["status"],
                "snapshot": result["snapshot"],
            }
        if action == "configure":
            plan = graph.open_experiment(key)
            policy = (
                Policy.load(args["policy"]) if args["policy"] else Policy(**plan.record["policy"])
            )
            if args["cpus"]:
                policy = policy.override(placement={**policy.placement, "cpus": args["cpus"]})
            saved = plan.configure(
                jobs=args["jobs"],
                stage_seconds=args["stage_seconds"],
                allocation_limit=args.get("allocation_limit"),
                policy=policy,
                pool=_pool_settings(args),
            )
            record = saved.record
            if record["engine"] == "native":
                from .pool.experiments import SETTINGS

                pool = {k: record["pool"][k] for k in SETTINGS if k in record["pool"]}
                engine = {"allocation_limit": pool["allocation_limit"], "pool": pool}
            else:
                engine = {"jobs": record["jobs"]}
            return {
                "id": saved.id,
                "engine": record["engine"],
                **engine,
                "policy": policy.digest,
            }
        if action == "history":
            return graph.open_experiment(key).history()
        if action == "run":
            plan = graph.open_experiment(key)
            from .bindings import launch_report

            return launch_report(
                plan, args["run_id"], timeout=args["timeout"], directory=args.get("directory")
            )
        if action in ("prove", "proof-source"):
            with args["proof"].open("rb") as source:
                raw = source.read(science_lean.LIMIT + 1)
            # Check the size in bytes, so a cut cannot split a UTF-8 character.
            require(len(raw) <= science_lean.LIMIT, "Supply a bounded Lean proof term")
            term = raw.decode()
            if action == "proof-source":
                return graph.proof_source(key, term, using=args["using"])
            return graph.prove(key, term, using=args["using"], toolchain=args["toolchain"])
        if action == "replay":
            require(
                bool(key) != args["all"], "Specify one statement or proof ID, or --all", "usage"
            )
            options = {
                k: args[k] for k in ("snapshot", "max_proofs", "timeout") if args.get(k) is not None
            }
            if args["all"]:
                require(
                    not args["require_supported"],
                    "Select one root for --require-supported",
                    "usage",
                )
                return graph.replay_all(toolchain=args["toolchain"], **options)
            return graph.replay(key, toolchain=args["toolchain"], **options)
        query = {
            "status": graph.status,
            "trace": graph.trace,
            "impact": graph.impact,
            "brief": graph.brief,
            "symbols": graph.symbols,
            "lean-source": graph.lean_source,
        }
        options = {"snapshot": args.get("snapshot")}
        if action in ("trace", "impact"):
            options["files"] = args["files"]
        if action == "impact":
            options["by_digest"] = args["digest"]
        return query[action](key, **options)
    if command == "pool":
        return pool_cli.run(store, study, **args)
    if command == "flow":
        action = {"plan": workflow.plan, "run": workflow.run, "status": workflow.status}
        return action[args.pop("action")](store, study, **args)
    if command == "rebuild":
        from .handoff import rebuild

        return rebuild(store, **args)
    if command == "init":
        store.root.mkdir(parents=True, exist_ok=True)
        store.init()
        return {"project": str(store.root), "schema": 1}
    if command == "run" and args["argv"][:1] == ["--"]:
        args["argv"] = args["argv"][1:]
    if command in WRITES:
        return WRITES[command](store, study, **args)
    if command == "list":
        results = []
        for row in store.scan(args["kind"]):
            if "kind" not in row:
                results.append(row)
                continue
            if args["in_study"] and row["study"] != args["in_study"]:
                continue
            results.append(
                {
                    k: row[k]
                    for k in (
                        "id",
                        "kind",
                        "study",
                        "status",
                        "text",
                        "case_id",
                        "metric",
                        "run_id",
                        "step",
                        "cache_name",
                        "scope",
                    )
                    if k in row
                }
            )
        return {"records": results}
    key = args["key"]
    if command == "read":
        if args["blob"]:
            return {"blob": key, "data": store.blob(key)}
        record = store.get(key)
        data = capture.read_artifact(store, record, diagnostic=args["diagnostic"])
        return {
            "id": key,
            "blob": record["blob"],
            "origin": record["origin"],
            "execution": record["execution"],
            "stream": record["stream"],
            "truncated": record["truncated"],
            "diagnostic": args["diagnostic"],
            "data": data,
        }
    if command == "show":
        return store.get(key)
    raise Error("usage", f"Unknown command {command}")


def _exit_code(command, args, result):
    if command == "science" and args["action"] == "prove":
        return {"accepted": 0, "rejected": 3}.get(result["status"], 4)
    if command == "science" and args["action"] == "replay":
        if not result["ok"]:
            return 4
        return 3 if args["require_supported"] and not result["live"]["supported"] else 0
    if command == "pool":
        return pool_cli.exit_code(args["action"], result)
    if command == "flow" and args["action"] == "run":
        return int(result["status"] != "succeeded")
    return int(command == "run" and result["status"] != "succeeded")


def main(argv=None):
    from .protocol import envelope, failure

    argv = sys.argv[1:] if argv is None else argv
    compact = "--json" in argv
    operation = None
    try:
        args = vars(parser().parse_args(argv))
        compact = args.pop("json")
        command = args["command"]
        if args.get("core"):
            from .core_cli import run

            return run(compact=compact, **args)
        operation = command + ("." + args["action"] if "action" in args else "")
        result = dispatch(Store(args.pop("root")), **args)
        status = _exit_code(command, args, result)
        if command == "read":
            if not compact:
                sys.stdout.buffer.write(result["data"])
                return 0
            result["base64"] = base64.b64encode(result.pop("data")).decode("ascii")
        if command == "science" and args["action"] == "brief" and not compact:
            from .research import render

            print(render(result))
        elif compact:
            causes = []
            if status:
                reason = (
                    "unsupported"
                    if status == 3
                    else "inconclusive"
                    if status == 4
                    else "execution_failed"
                )
                if status == 1 and (
                    result.get("status") in {"unknown_outcome", "pending", "needs_resume"}
                    or result.get("reason") == "unknown_outcome"
                ):
                    reason = "unknown_outcome"
                causes.append({"code": reason})
            print(canonical(envelope(operation, result, status, causes)).decode())
        else:
            print(json_codec.dumps(result, indent=2, ensure_ascii=False))
        return status
    except (
        Error,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        subprocess.TimeoutExpired,
    ) as exc:
        response = failure(exc, getattr(exc, "operation", operation))
        if compact or hasattr(exc, "operation"):
            print(canonical(response).decode())
            return response.exit_code
        code = (
            exc.code
            if isinstance(exc, Error)
            else "io_error"
            if isinstance(exc, OSError)
            else "invalid_data"
        )
        print(json_codec.dumps({"error": code, "message": str(exc)}), file=sys.stderr)
        return response.exit_code
