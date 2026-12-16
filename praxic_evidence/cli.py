"""One local command line. Only explicit writes create records."""

import argparse
import json
import sys
from pathlib import Path

from . import __version__, capture, measurements, records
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

    p = command("list", "Find records in all studies")
    p.add_argument("--kind")
    p.add_argument("--in-study")
    command("show", "Show one record as saved").add_argument("key")
    for name, purpose in (
        ("use", "Assess a claim"),
        ("save", "Save an immutable assessment"),
        ("impact", "Find downstream claims"),
        ("trace", "Trace a claim to its sources"),
    ):
        p = command(name, purpose)
        p.add_argument("key")
        p.add_argument("--at", help="Evaluate against a saved verdict's inventory")
        if name == "impact":
            p.add_argument("--since", help="Compare against a saved verdict's inventory")
    return app


WRITES = {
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
                    )
                    if k in row
                }
            )
        return {"records": results}
    key = args["key"]
    if command == "show":
        return store.get(key)
    view = View(store, args["at"])
    if command == "trace":
        return view.walk(key)
    evaluator = Evaluator(view)
    if command == "impact":
        before = Evaluator(View(store, args["since"])) if args["since"] else None
        return evaluator.impact(key, before)
    if command == "save":
        return evaluator.save(key)
    return evaluator.use(key)


def main(argv=None):
    try:
        args = vars(parser().parse_args(argv))
        compact = args.pop("json")
        command = args["command"]
        result = dispatch(Store(args.pop("root")), **args)
        if compact:
            print(canonical(result).decode("utf-8"))
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        return int(command == "run" and result["status"] != "succeeded")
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
