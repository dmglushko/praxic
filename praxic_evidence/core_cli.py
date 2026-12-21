"""Praxic core command vocabulary. The API command also accepts every operation as JSON."""

import sys
import warnings
from pathlib import Path

from . import json_codec, research
from .assessment import SCHEMA
from .display import plain, support_label
from .project import Project
from .protocol import OPERATIONS, failure
from .records import require
from .store import canonical, parse


def register(commands):
    def command(name, help_text):
        parser = commands.add_parser(name, help=help_text, description=help_text)
        parser.set_defaults(core=True)
        return parser

    p = commands.add_parser(
        "api",
        help="Inspect project operations or submit a praxic/2 JSON request",
        description="Read one praxic/2 request from FILE or stdin. Operations include "
        + ", ".join(sorted(OPERATIONS)),
    )
    p.set_defaults(core=True)
    inputs = p.add_mutually_exclusive_group()
    inputs.add_argument("request", nargs="?", default="-")
    inputs.add_argument(
        "--describe",
        nargs="?",
        const="",
        metavar="OPERATION",
        help="List required arguments and defaults for one or all operations without executing them",
    )
    command("snapshot", "Read the inventory digest")
    p = command("find", "Find IDs, display names and declarations")
    p.add_argument("query", nargs="?", default="")
    p.add_argument("--kind")
    p.add_argument("--snapshot")
    for op, help_text in (
        ("review", "Inspect saved evidence without executing code"),
        (
            "verify",
            "Check a pinned finding, file Result, reading, selection or run. --toolchain executes trusted Lean sources",
        ),
    ):
        p = command(op, help_text)
        p.add_argument("root_id", metavar="ID")
        p.add_argument("--snapshot", required=op == "verify")
        p.add_argument(
            "--include", help="Comma-separated paths,legend,source,evidence or all", default=[]
        )
        p.add_argument("--target", help="Require this matched statement ID")
        p.add_argument("--refutes", help="Require proof of the exact negation of this statement ID")
        p.add_argument(
            "--require", choices=["supported", "fresh"] if op == "verify" else ["supported"]
        )
        p.add_argument("--also", action="append", default=[], metavar="ID")
        if op == "verify":
            p.add_argument("--toolchain", metavar="TOOLCHAIN")
            p.add_argument("--resolve", action="append", default=[], metavar="ID=PATH")
            p.add_argument("--audit-external", action="store_true")
            p.add_argument(
                "--handoff", action="store_true", help="Recompute the complete handoff index"
            )
            p.add_argument("--timeout", type=int)
            p.add_argument("--max-proofs", type=int)
    p = command(
        "pack", "Export the entire project including unrelated material and a derived review"
    )
    p.add_argument("root_id", metavar="ID")
    p.add_argument("destination")
    p.add_argument("--snapshot", required=True)
    for name, help_text in (
        ("preview-export", "Check transfer size, contents and metadata exposure"),
        ("export-evidence", "Write pinned files and selection sources to a fresh directory"),
        ("verify-export", "Compare a lightweight export with a pinned project"),
        ("verify-bundle", "Verify a self-contained bundle without a project"),
    ):
        p = command(name, help_text)
        if name == "export-evidence":
            p.add_argument("destination")
        if name.startswith("verify-"):
            p.add_argument("directory")
            p.add_argument("--require", choices=["supported"])
        else:
            p.add_argument(
                "--self-contained",
                action="store_true",
                help="Include all pinned records, even unrelated metadata, and linked blobs",
            )
        p.add_argument("roots", nargs="+", metavar="ID")
        p.add_argument("--snapshot", required=True)
    p = command("check-handoff", "Verify a complete package against independent IDs")
    p.add_argument("root_id", metavar="ID")
    p.add_argument("--snapshot", required=True)
    p = command("reproduce", "Run trusted saved code with fresh producers on a new local copy")
    p.add_argument("run")
    p.add_argument("destination")
    p.add_argument("--name", required=True)
    p.add_argument("--snapshot", required=True)
    p.add_argument("--selection", action="append", dest="selections", default=[])
    p.add_argument("--resolve", action="append", default=[], metavar="ID=PATH")
    for action, purpose in (
        ("retract", "Withdraw a version"),
        ("discredit", "Discredit an acquisition"),
    ):
        p = command(action, purpose)
        p.add_argument("root_id", metavar="ID")
        p.add_argument("--reason", required=True)
        p.add_argument("--snapshot")
        if action == "retract":
            p.add_argument("--replacement")
    p = command("preview-change", "Evaluate one exact correction without publishing it")
    p.add_argument("kind", choices=("retract", "discredit"))
    p.add_argument("root_id", metavar="ID")
    p.add_argument("--reason", required=True)
    p.add_argument("--replacement")
    p.add_argument("--snapshot", required=True)
    p = command("what-if", "Simulate omission of several IDs together")
    p.add_argument("withdraw", nargs="*")
    p.add_argument("--digest", action="append", dest="digests", default=[])
    p.add_argument("--snapshot")
    p = command("diff", "Compare keys, methods, units and readings")
    p.add_argument("before")
    p.add_argument("after")
    p.add_argument("--snapshot")
    p = command("capture", "Capture a distinct scoped file occurrence")
    p.add_argument("path")
    p.add_argument("--scope", required=True)
    p.add_argument("--key")
    p.add_argument("--origin", help="JSON origin description")
    p = command("launch", "Execute or resume a trusted saved plan")
    p.add_argument("root_id", metavar="PLAN")
    p.add_argument("--name", required=True)
    p.add_argument("--directory")
    p.add_argument("--timeout", type=int)
    p = command("run-outputs", "List run outputs and existing file bindings without writing")
    p.add_argument("run", metavar="RUN_ID")
    p.add_argument("--snapshot")
    p = command("select", "Record a set of readings using a JSON specification")
    p.add_argument("source")
    p.add_argument("--spec", required=True, help="File containing fields and optional case or csv")
    for name, purpose in (
        ("legend", "Explain a reading or selection"),
        ("provenance", "Trace a scoped file"),
    ):
        p = command(name, purpose)
        p.add_argument("root_id", metavar="ID")
        p.add_argument("--snapshot")
    p = command("lean", "Export bindings or compile and import trusted Lean source")
    actions = p.add_subparsers(dest="action", required=True)
    export = actions.add_parser("export")
    export.add_argument("directory")
    export.add_argument("--name", action="append", dest="names", default=[], metavar="ALIAS=ID")
    export.add_argument("--target", action="append", dest="targets", default=[], metavar="ALIAS=ID")
    export.add_argument("--module", default="Praxic")
    export.add_argument("--groups", help="JSON file of groups of aliases")
    load = actions.add_parser("import")
    load.add_argument("path")
    load.add_argument("--toolchain", required=True)
    load.set_defaults(core=True)
    export.set_defaults(core=True)
    load.add_argument("--scope")
    load.add_argument("--target", action="append", dest="targets", default=[], metavar="DECL=ID")
    load.add_argument("--record-failure", action="store_true")


def _request(command, args):
    from .cli import _named

    if command == "api":
        if args["describe"] is not None:
            return {
                "schema": SCHEMA,
                "operation": "describe",
                "args": {"operation": args["describe"] or None},
            }
        path = args["request"]
        return parse(sys.stdin.buffer.read() if path == "-" else Path(path).read_bytes())
    if command in {"trace", "impact"}:
        args["root"] = args.pop("key")
        if command == "impact":
            args["by_digest"] = args.pop("digest")
    if command == "lean":
        command = "lean.export" if args.pop("action") == "export" else "lean.import_project"
    if "root_id" in args:
        args["root"] = args.pop("root_id")
    if command == "preview-change":
        snapshot = args.pop("snapshot")
        args = {"snapshot": snapshot, "change": {k: v for k, v in args.items() if v is not None}}
    for name in ("resolve", "targets", "names"):
        if name in args:
            args[name] = _named(args[name])
    if args.get("groups"):
        args["groups"] = parse(Path(args["groups"]).read_bytes())
    if args.get("origin"):
        args["origin"] = parse(args["origin"])
    if "spec" in args:
        spec = parse(Path(args.pop("spec")).read_bytes())
        require(
            isinstance(spec, dict) and spec.keys() <= {"fields", "case", "csv", "expected_sha256"},
            "Invalid selection specification",
        )
        args.update(spec)
    return {
        "schema": SCHEMA,
        "operation": command.replace("-", "_"),
        "args": {k: v for k, v in args.items() if v is not None},
    }


# Bounds for the default summary. --json and --include return everything.
_FIELD_CHARS = 400
_PROPOSITION_LINES = 12
_PROPOSITION_CHARS = 1200
_INDENT = " " * len("Proposition  ")


def _bounded(text, limit):
    """Escape hidden characters and stop at a whole character within the limit."""
    shown, used = [], 0
    for count, char in enumerate(text):
        piece = plain(char)
        if used + len(piece) > limit:
            return "".join(shown), count
        shown.append(piece)
        used += len(piece)
    return "".join(shown), len(text)


def _field(value):
    text = value if isinstance(value, str) else plain(value)
    shown, consumed = _bounded(text, _FIELD_CHARS)
    rest = len(text) - consumed
    return shown + (f" ... ({rest} more characters, see --json)" if rest else "")


def _proposition(text):
    """Keep the formal statement readable on its own indented lines, within a fixed budget."""
    text = text.rstrip("\n")
    budget, consumed, shown = _PROPOSITION_CHARS, 0, []
    for line in text.split("\n", _PROPOSITION_LINES)[:_PROPOSITION_LINES]:
        if not budget:
            break
        part, used = _bounded(line, budget)
        if line and not used:
            break
        consumed += used + bool(shown)
        shown.append(part)
        budget -= len(part)
        if used < len(line):
            break
    rest = len(text) - consumed
    for number, line in enumerate(shown):
        print(("Proposition  " if number == 0 else _INDENT) + line)
    if rest:
        print(f"{_INDENT}... ({rest} more characters, see --json)")


def _short(item):
    if "integrity" in item and "kind" in item:
        print(
            f"{plain(item.kind)}  |  integrity {plain(item.integrity)}  |  "
            f"{plain(item.support)}  |  measurements {plain(item.measurements)}"
        )
        print(f"Root       {plain(item.root)}\nInventory  {plain(item.snapshot)}")
        if "reading" in item:
            print(f"Reading    {_field(item.reading.metric)} = {item.value}  from {item.source.id}")
        print(f"Checked {', '.join(item.checked)} ({item.evidence.verified_blobs} blobs).")
        print("Skipped Lean and numerical reproduction.")
        for entry in item.blockers:
            print(plain(entry.status), plain(entry.id), _field(entry.get("issue", "")))
        for ext in item.evidence.external:
            print(f"External {plain(ext.id)}  {plain(ext.status)}")
        for cause in item.causes:
            print(plain(cause.code), _field(cause.get("message", "")))
        return
    basis = {
        "recorded_receipts": "saved receipts",
        "fresh_lean_replay": "fresh Lean replay",
        "no_proofs": "no proofs to replay",
    }
    # The verdict comes from computed fields and always precedes supplied text.
    verdict = [
        support_label(item).capitalize(),
        basis.get(item.provenance) or plain(item.provenance),
        f"deduction {plain(item.deduction)}",
    ]
    if item.get("exit_code"):
        codes = ", ".join(dict.fromkeys(plain(cause.code) for cause in item.causes))
        verdict.append(f"exit {item.exit_code} ({codes})")
    print("  |  ".join(verdict))
    print(f"Claim      {_field(item.text)}")
    if item.get("proposition"):
        _proposition(item.proposition)
    print(f"Statement  {plain(item.target)}\nInventory  {plain(item.snapshot)}")
    if item.root != item.target and not any(p.proof == item.root for p in item.paths):
        print(f"Application  {plain(item.root)}")
    print(f"Scope      {_field(item.scope)}")
    if item.get("archived"):
        print(plain(research.archived_line(item.archived)))
    if item.get("display_name"):
        print(f"Resolved {_field(item.display_name)} to {plain(item.root)}")
    for path in item.paths:
        outcome = plain(path.get("fresh_outcome", path.outcome)).replace("_", " ")
        current = path.get("fresh_current", path.current)
        print(f"Proof      {plain(path.proof)}")
        print(f"           Lean project, {outcome}, {'live' if current else 'inactive'}")
        if path.blocked_by:
            print("    Blocked by " + ", ".join(map(plain, path.blocked_by)))
        if path.get("conditions"):
            print(f"    Conditions  {_field(path.conditions)}")
    for a in item.assumptions:
        trust = " (no acceptance recorded)" if a.legacy_trust else ""
        print(f"  {plain(a.status)} assumption{trust}  {_field(a.text)}  {plain(a.id)}")
    for entry in item.blockers:
        if "issue" in entry or entry.status in {"retracted", "superseded", "disputed"}:
            issue = _field(entry.get("issue", ""))
            print(f"  {plain(entry.status)}  {plain(entry.id)}  {issue}")
    skipped = {"lean": "Lean", "numerical_reproduction": "numerical reproduction"}
    checks = [f"{plain(item.evidence.verified_blobs)} blobs"]
    if "handoff" in item.checked:
        checks.append("the handoff index")
    print(
        f"Checked {' and '.join(checks)}. "
        f"Skipped {' and '.join(skipped.get(k) or plain(k) for k in item.not_run)}."
    )
    for entry in item.evidence.files:
        if entry.state != "verified":
            location = _field(entry.path or entry.role)
            print(f"  {plain(entry.state)}  {location}  {plain(entry.digest)}")
    if "requirement" in item.evidence:
        print(_field(item.evidence.requirement))
    for entry in item.evidence.external:
        print(f"  External {_field(entry.name)}  {plain(entry.status)}  {plain(entry.id)}")
    for additional in item.get("also", []):
        print()
        _short(additional)
    for cause in item.causes:
        print(plain(cause.code), _field(cause.get("message", "")))


def run(root, study, command, compact, **args):
    args.pop("core")
    expanded = args.get("include")
    try:
        request = _request(command, args)
        with warnings.catch_warnings():
            warnings.simplefilter("always", UserWarning)
            answer = Project(root, study=study).request(request)
    except (OSError, ValueError, TypeError) as exc:
        answer = failure(exc, command)
    if compact:
        print(canonical(answer).decode())
    elif command in {"review", "verify"} and answer.result and not expanded:
        item = answer.result
        item.update(exit_code=answer.exit_code, causes=answer.causes)
        _short(item)
    else:
        print(json_codec.dumps(answer, indent=2, ensure_ascii=False))
    return answer["exit_code"]
