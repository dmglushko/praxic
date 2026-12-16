"""One local command line. Only explicit writes create records."""

import argparse
import base64
import json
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
from .store import Error, Store, canonical, parse


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Error("usage", f"{message}. See {self.prog} --help")


def parser():
    app = Parser(
        prog="praxic", description="Capture computational evidence and check scoped claims."
    )
    app.add_argument("--version", action="version", version=__version__)
    app.add_argument("--root", type=Path, default=Path.cwd(), help="Project containing .praxic")
    app.add_argument("--study", default="default", help="Group new records under this name")
    app.add_argument("--json", action="store_true", help="Compact machine-readable JSON")
    commands = app.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text)

    command("init", "Create the local evidence store")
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
        if name == "impact":
            p.add_argument("--since", help="Compare against a saved verdict's inventory")
            p.add_argument(
                "--digest",
                action="store_true",
                help="Find all references to this exact file digest",
            )
        if name == "trace":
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


def dispatch(store, study, command, **args):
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
        result = dispatch(Store(args.pop("root")), **args)
        if command == "read":
            if not compact:
                sys.stdout.buffer.write(result["data"])
                return 0
            result["base64"] = base64.b64encode(result.pop("data")).decode("ascii")
        if command == "brief" and not compact:
            print(result["text"])
        elif compact:
            print(canonical(result).decode("utf-8"))
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        if command == "verify-lean":
            return int(result["status"] != "accepted")
        if command == "flow" and args["action"] == "run":
            return int(result["status"] != "succeeded")
        return int(command in ("run", "trial") and result["status"] != "succeeded")
    except (Error, OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        code = (
            exc.code
            if isinstance(exc, Error)
            else "io_error"
            if isinstance(exc, OSError)
            else "invalid_data"
        )
        print(json.dumps({"error": code, "message": str(exc)}), file=sys.stderr)
        return 2
