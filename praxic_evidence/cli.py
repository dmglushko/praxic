"""One local command line. Only explicit writes create records."""

import argparse
import base64
import json
import subprocess
import sys
from pathlib import Path

from . import (
    __version__,
    benchmark,
    brief,
    capture,
    formal,
    lineage,
    measurements,
    records,
    targets,
    workflow,
)
from .evaluate import Evaluator
from .graph import View
from .policy import Policy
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
            "Capture computational evidence and check scoped claims.\n\n"
            "Read a finding without running code\n"
            "  praxic --root COPY review ID --snapshot PIN\n"
            "  praxic --root COPY --json review ID --snapshot PIN --include paths,legend\n\n"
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

    command("init", "Create the local evidence store")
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
        "configure", help="Save a local plan from an existing plan without executing it"
    )
    configure.add_argument("key", help="Existing plan ID")
    configure.add_argument("--jobs", type=int, help="Maximum concurrent stages (1 for serial)")
    configure.add_argument("--stage-seconds", type=int)
    configure.add_argument("--policy", type=Path, help="Replace the policy from versioned JSON")
    configure.add_argument("--cpus", type=int, nargs="+", help="Change the worker CPU mask")
    history = actions.add_parser("history", help="List submissions and attempts for a saved plan")
    history.add_argument("key")
    launch = actions.add_parser(
        "run", help="Execute trusted saved code or resume a named submission"
    )
    launch.add_argument("key")
    launch.add_argument("--run-id", required=True)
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
        ("inputs", "Inspect a fixed Lean challenge and its direct premises"),
        ("lean-source", "Read a declaration and its original Lean module"),
    ):
        query = actions.add_parser(action, help=purpose)
        query.add_argument("key")
        if action != "inputs":
            query.add_argument("--snapshot", help="Require this exact record inventory digest")
        if action in ("trace", "impact"):
            query.add_argument("--files", action="store_true", help="Include the file inventory")
        if action == "impact":
            query.add_argument(
                "--digest", action="store_true", help="Start at all uses of a file digest"
            )
    check = actions.add_parser("check", help="Check a Lean proof term against a fixed binding")
    check.add_argument("key")
    check.add_argument("--proof", type=Path, required=True)
    check.add_argument("--toolchain", type=Path, required=True)
    replay = actions.add_parser("replay", help="Recheck saved proof terms without writing records")
    replay.add_argument("key", nargs="?", help="Statement ID or one saved proof ID")
    replay.add_argument(
        "--all", action="store_true", help="Audit every science proof in this project"
    )
    replay.add_argument("--toolchain", type=Path, required=True, help="Trusted Lean release root")
    replay.add_argument("--snapshot", help="Require this exact record inventory digest")
    replay.add_argument(
        "--max-proofs", type=int, help="Refuse a larger audit before executing Lean"
    )
    replay.add_argument("--timeout", type=int, help="Maximum seconds per Lean comparison")
    replay.add_argument(
        "--require-supported", action="store_true", help="Also fail without current live support"
    )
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
    p = command("measure", "Extract an integer at a JSON pointer or declare a trusted value")
    for flag in ("subject", "case", "unit", "date"):
        p.add_argument("--" + flag, required=True)
    p.add_argument("--artifact")
    p.add_argument("--pointer")
    p.add_argument("--value", type=int)
    for name in ("assume", "audit"):
        p = command(
            name,
            "Record a scoped error bound"
            if name == "assume"
            else "Record a correction or challenge by subject and effective dates",
        )
        for flag in ("subject", "unit", "reason"):
            p.add_argument("--" + flag, required=True)
        for flag in ("case", "since", "until"):
            p.add_argument("--" + flag)
        p.add_argument("--bound", type=int, required=name == "assume")
        if name == "audit":
            p.add_argument("--uncertain", action="store_true")
    p = command("claim", "Claim absolute error at most a specified limit")
    p.add_argument("measurement")
    p.add_argument("--limit", type=int, required=True)
    p = command("equals", "Check an exact observed value")
    p.add_argument("measurement")
    p.add_argument("value", type=int)
    p = command("all", "Require every named claim")
    p.add_argument("claims", nargs="+")
    p = command("justify", "Apply the triangle inequality to a bounded reference")
    p.add_argument("claim")
    p.add_argument("--reference", required=True)
    p.add_argument("--assumption", required=True)
    for name, field in (("object", "target"), ("dispose", "objection")):
        p = command(
            name, "Challenge a record" if name == "object" else "Record a trusted resolution"
        )
        p.add_argument(field)
        p.add_argument("--reason", required=True)

    p = command("target", "Pin a comparison plan and the programs it declares")
    p.add_argument("plan", type=Path)
    p.add_argument("--supersedes")
    p = command("approve", "Record local approval of an immutable target and the visible snapshot")
    p.add_argument("target")
    p.add_argument("--reason", required=True)
    for name in ("trial", "reuse"):
        p = command(
            name,
            "Run one trusted pinned command"
            if name == "trial"
            else "Record explicit reuse of a previous output",
        )
        p.add_argument("target")
        p.add_argument("--method", choices=benchmark.METHODS, required=True)
        p.add_argument("--case", required=True)
        p.add_argument("--rep", type=int, required=True)
        p.add_argument("--approval")
        if name == "trial":
            p.add_argument("--token")
            p.add_argument("--retry-of")
        else:
            p.add_argument("--artifact", required=True)
            p.add_argument("--reason", required=True)
    p = command("exclude", "Account for a failed execution and its successful retry")
    p.add_argument("execution")
    p.add_argument("--replacement", required=True)
    p.add_argument("--reason", required=True)
    p = command("inventory", "Pin a separate list of expected attempts and reuses")
    p.add_argument("target")
    p.add_argument("file", type=Path)
    p.add_argument("--source", required=True)
    p = command("compare", "Claim a fixed ratio of sums of process elapsed times")
    p.add_argument("target")
    p.add_argument("--approval")
    p.add_argument("--inventory")
    p.add_argument("--scope", choices=("recorded", "fresh"), default="fresh")
    p = command("lean-target", "Seal one or more sufficient calibration arguments for Lean")
    p.add_argument("arguments", nargs="+", help="Justification IDs, one per claim")
    p.add_argument("--reason", required=True)
    command("lean-inputs", "Inspect a sealed table, challenge and default proof").add_argument(
        "key"
    )
    p = command("verify-lean", "Explicitly verify and record a proof in an isolated Lean build")
    p.add_argument("target")
    p.add_argument("--toolchain", type=Path, required=True, help="Trusted Lean 4.37.0 release root")
    p.add_argument("--table", type=Path, help="Exact JSON array of case and premise mappings")
    p.add_argument("--solution", type=Path, help="Alternate Solution.lean")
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
        ("use", "Assess a claim"),
        ("brief", "Summarize a claim and next checks"),
        ("save", "Save an immutable assessment"),
        ("impact", "Find downstream claims"),
        ("trace", "Trace a claim to its sources"),
    ):
        p = command(name, purpose)
        p.add_argument("key")
        p.add_argument("--at", help="Evaluate against a saved verdict's inventory")
        if name in {"impact", "trace"}:
            p.add_argument("--snapshot", help="Select the scientific graph at this inventory pin")
        if name == "impact":
            p.add_argument("--since", help="Compare against a saved verdict's inventory")
            p.add_argument(
                "--digest",
                action="store_true",
                help="Find all references to this exact file digest",
            )
        if name in {"impact", "trace"}:
            p.add_argument(
                "--files",
                action="store_true",
                help="Include paths, digests and availability of stored files",
            )
    return app


WRITES = {
    "lean-target": formal.bind,
    "verify-lean": formal.verify,
    "target": targets.target,
    "approve": targets.approve,
    "trial": targets.trial,
    "reuse": benchmark.reuse,
    "exclude": benchmark.exclude,
    "inventory": benchmark.inventory,
    "compare": benchmark.compare,
    "run": capture.run,
    "import": capture.import_file,
    "measure": measurements.measure,
    "note": records.note,
    "claim": records.claim,
    "equals": records.equals,
    "all": records.conjunction,
    "justify": records.justify,
    "object": records.objection,
    "dispose": records.disposition,
}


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
                policy=policy,
            )
            record = saved.record
            return {
                "id": saved.id,
                "engine": record["engine"],
                "jobs": record["jobs"],
                "policy": policy.digest,
            }
        if action == "history":
            return graph.open_experiment(key).history()
        if action == "run":
            plan = graph.open_experiment(key)
            run = plan.run(args["run_id"], timeout=args["timeout"])
            return plan.report(run)
        if action == "check":
            with args["proof"].open("rb") as source:
                term = source.read(1024 * 1024 + 1)
            return graph.check(key, term.decode(), toolchain=args["toolchain"])
        if action == "inputs":
            return graph.inputs(key)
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
    if command == "flow":
        action = {"plan": workflow.plan, "run": workflow.run, "status": workflow.status}
        return action[args.pop("action")](store, study, **args)
    if command == "init":
        store.root.mkdir(parents=True, exist_ok=True)
        store.init()
        return {"project": str(store.root), "schema": 1}
    if command == "run" and args["argv"][:1] == ["--"]:
        args["argv"] = args["argv"][1:]
    if command in WRITES:
        return WRITES[command](store, study, **args)
    if command in ("assume", "audit"):
        kind = "assumption" if command == "assume" else "audit"
        return records.scope_record(store, study, kind, **args)
    if command == "list":
        results = []
        for key in store.ids():
            try:
                row = store.get(key)
            except Error as exc:
                results.append({"id": key, "error": exc.code})
                continue
            if args["kind"] and row["kind"] != args["kind"]:
                continue
            if args["in_study"] and row["study"] != args["in_study"]:
                continue
            if row["kind"] == "verdict":
                assessment = row.get("assessment")
                if (
                    not isinstance(assessment, dict)
                    or not {"id", "status", "snapshot", "visible_records"} <= assessment.keys()
                ):
                    results.append({"id": key, "error": "corrupt"})
                    continue
                row = {
                    **row,
                    "claim": assessment["id"],
                    "status": assessment["status"],
                    "snapshot": assessment["snapshot"],
                    "visible_records": assessment["visible_records"],
                }
            results.append(
                {
                    k: row[k]
                    for k in (
                        "id",
                        "kind",
                        "study",
                        "predicate",
                        "case",
                        "subject",
                        "status",
                        "text",
                        "run_id",
                        "step",
                        "cache_name",
                        "scope",
                        "claim",
                        "snapshot",
                        "visible_records",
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
    if command == "lean-inputs":
        return formal.inputs(store, key)
    if command == "show":
        return store.get(key)
    view = View(store, args["at"])
    if command == "trace":
        return lineage.describe(view, view.walk(key), files=args["files"])
    evaluator = Evaluator(view)
    if command == "impact":
        before = Evaluator(View(store, args["since"])) if args["since"] else None
        return evaluator.impact(key, before, by_digest=args["digest"])
    if command == "save":
        return evaluator.save(key)
    assessment = evaluator.use(key)
    if command == "brief":
        return {
            "text": brief.render(assessment),
            "id": key,
            "status": assessment["status"],
            "snapshot": view.snapshot,
        }
    return assessment


def main(argv=None):
    try:
        args = vars(parser().parse_args(argv))
        compact = args.pop("json")
        command = args["command"]
        if (command in {"trace", "impact"} and args.get("snapshot") is not None) or (
            command == "impact" and args.get("files")
        ):
            args["core"] = True
        if args.get("core"):
            from .core_cli import run

            return run(compact=compact, **args)
        result = dispatch(Store(args.pop("root")), **args)
        if command == "read":
            if not compact:
                sys.stdout.buffer.write(result["data"])
                return 0
            result["base64"] = base64.b64encode(result.pop("data")).decode("ascii")
        if command == "science" and args["action"] == "brief" and not compact:
            from .research import render

            print(render(result))
        elif command == "brief" and not compact:
            print(result["text"])
        elif compact:
            print(canonical(result).decode("utf-8"))
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        if command == "verify-lean" or (command == "science" and args["action"] == "check"):
            return int(result["status"] != "accepted")
        if command == "science" and args["action"] == "replay":
            return int(
                not result["ok"] or (args["require_supported"] and not result["live"]["supported"])
            )
        if command == "flow" and args["action"] == "run":
            return int(result["status"] != "succeeded")
        return int(command in ("run", "trial") and result["status"] != "succeeded")
    except (
        Error,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RecursionError,
        subprocess.TimeoutExpired,
    ) as exc:
        if hasattr(exc, "operation"):
            from .protocol import failure

            print(canonical(failure(exc, exc.operation)).decode())
            return 2
        code = (
            exc.code
            if isinstance(exc, Error)
            else "io_error"
            if isinstance(exc, OSError)
            else "invalid_data"
        )
        print(json.dumps({"error": code, "message": str(exc)}), file=sys.stderr)
        return 2
