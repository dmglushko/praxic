"""The command line. Prints short text, or JSON with ``--json``."""

import argparse
import json
import sys
from pathlib import Path

from . import __version__, text
from .store import Error
from .study import open_study

PAIRS = "NAME=DATA uses existing data, NAME:=JSON a new value"


def _pairs(items, *, values=True):
    """``a=b`` names data. ``a:=8`` is the JSON value 8."""
    found = {}
    for item in items or ():
        name, mark, given = item.partition("=")
        if not mark:
            raise Error(f"Expected NAME=... instead of {item!r}")
        if values and name.endswith(":"):
            name = name[:-1]
            given = _json(given)
            if isinstance(given, str):
                raise Error(f"{name}: declare a text with 'praxic value' and use its name")
        found[name] = given
    return found


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        raise Error(f"{text!r} is not JSON. Quote texts twice, like '\"text\"'") from None


def _files(items):
    """``a`` stands for ``a=a``, and ``a=`` for no file."""
    return {k: (v if mark else k) or None for k, mark, v in (i.partition("=") for i in items or ())}


def _amounts(items):
    return {k: int(v) if v.isdigit() else v for k, v in _pairs(items, values=False).items()}


def _parser():
    parser = argparse.ArgumentParser(
        prog="praxic", description="One graph of data and operations for computational research."
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--root", default=".", help="directory of the study")
    parser.add_argument("--json", action="store_true", help="print everything, as JSON")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name, call, help, *arguments):
        sub = commands.add_parser(name, help=help, description=help)
        for flags, options in arguments:
            sub.add_argument(*flags, **options)
        sub.set_defaults(call=call)

    def arg(*flags, **options):
        return flags, options

    name = arg("name")
    names = arg("names", nargs="*", help="data, by default everything")
    about = arg("--about", help="a note for readers")
    levels = arg("--levels", type=int, help="stop after this many operations")

    add("guide", None, "Print the guide. Start here")
    add("init", None, "Create a study in this directory")
    add("status", lambda s, a: s.status(), "Say where the study stands and what to do next")
    add("file", lambda s, a: s.file(a.name, a.path, about=a.about),
        "Declare an existing file", name, arg("path", nargs="?"), about)
    add("value", lambda s, a: s.value(a.name, _json(a.value), about=a.about),
        "Declare a JSON value", name, arg("value"), about)
    add("claim", lambda s, a: s.claim(a.name, a.text, lean=a.lean, about=a.about),
        "State a claim. It is an assumption until something supports it",
        name, arg("text"), arg("--lean", help="the same statement in Lean"), about)
    add("template", lambda s, a: s.template(
            a.name, a.run, outputs=_files(a.output), inputs=_files(a.input),
            resources=_amounts(a.resource), about=a.about or ""),
        "Describe how to run something",
        name, arg("run", help="the command, with {input} and {output} in braces"),
        arg("--output", "-o", action="append", required=True, metavar="NAME[=FILE]"),
        arg("--input", "-i", action="append", metavar="NAME=[FILE]",
            help="an input the command does not name, or its file name"),
        arg("--resource", "-r", action="append", metavar="KEY=AMOUNT",
            help="cores, memory (MiB), gpus, nodes, ranks or seconds. An input can give the amount"),
        about)
    add("use", lambda s, a: s.use(a.template, name=a.name, inputs=_pairs(a.input),
                                  outputs=_pairs(a.output, values=False)),
        "Create an operation from a template",
        arg("template"), arg("--name"),
        arg("--input", "-i", action="append", metavar="NAME=DATA", help=PAIRS),
        arg("--output", "-o", action="append", metavar="NAME=DATA"))
    add("clone", lambda s, a: s.clone(a.operation, a.name, inputs=_pairs(a.input),
                                      outputs=_pairs(a.output, values=False)),
        "Repeat an operation with some inputs replaced",
        arg("operation"), arg("name", nargs="?"),
        arg("--input", "-i", action="append", metavar="NAME=DATA", help=PAIRS),
        arg("--output", "-o", action="append", metavar="NAME=DATA"))
    add("cover", lambda s, a: s.cover(a.claim, a.input, template=a.template, operation=a.operation,
                                      outputs=a.output, ignore=a.ignore),
        "Let a claim stand in for an input when tracing",
        arg("claim"), arg("input"), arg("--template"), arg("--operation"),
        arg("--output", "-o", action="append", help="only for this output"),
        arg("--ignore", action="store_true", help="the input cannot affect the output"))
    add("judge", lambda s, a: s.judge(a.claim, a.text, lean=a.lean, reasoning=a.reasoning,
                                      evidence=a.evidence, who=a.who),
        "Conclude a claim from evidence",
        arg("claim"), arg("text", nargs="?"), arg("--reasoning", required=True),
        arg("--evidence", "-e", action="append", required=True), arg("--who", required=True),
        arg("--lean", help="the claim in Lean"))
    add("confirm", lambda s, a: s.confirm(a.claim, who=a.who),
        "Judge again after the evidence changed", arg("claim"), arg("--who", required=True))
    add("withdraw", lambda s, a: s.withdraw(a.name, a.reason),
        "Take back data or a claim, and see what loses support", name, arg("reason"))
    add("restore", lambda s, a: s.restore(a.name), "Undo a withdrawal", name)
    add("remove", lambda s, a: s.remove(a.name, cascade=a.cascade),
        "Remove data or an operation", name,
        arg("--cascade", action="store_true", help="also everything that needs it"))
    add("plan", _plan, "Show what would run, without running it", names)
    add("run", lambda s, a: s.run(*a.names, fresh=a.fresh, cores=a.cores, memory=a.memory),
        "Bring results up to date", names,
        arg("--fresh", action="store_true", help="do not reuse a result for these"),
        arg("--cores", type=int), arg("--memory", type=int, help="MiB"))
    add("submit", lambda s, a: s.submit(
            *a.names, jobs=a.jobs, minutes=a.minutes, cores=a.cores, memory=a.memory, gpus=a.gpus,
            nodes=a.nodes, partition=a.partition, account=a.account, qos=a.qos,
            constraint=a.constraint, python=a.python, extra=a.extra or ()),
        "Bring results up to date on Slurm", names,
        arg("--jobs", type=int, default=1), arg("--minutes", type=int, default=60),
        *(arg(f"--{k}", type=int) for k in ("cores", "memory", "gpus", "nodes")),
        *(arg(f"--{k}") for k in ("partition", "account", "qos", "constraint")),
        arg("--python", help="interpreter on the nodes"),
        arg("--extra", action="append", help="another sbatch option, like --extra=--exclusive"))
    add("collect", lambda s, a: s.collect(), "Import finished results of submitted work")
    add("cancel", lambda s, a: s.cancel(a.batch), "Stop submitted work", arg("batch"))
    add("check", lambda s, a: s.check(*a.names, levels=a.levels),
        "Say which results are up to date, and why not", names, levels)
    add("trace", lambda s, a: s.trace(a.name, levels=a.levels),
        "Show what a result rests on", name, levels)
    add("affects", lambda s, a: s.affects(a.name), "Show what a change would affect", name)
    add("compare", lambda s, a: s.compare(a.a, a.b),
        "Show where two results come from different inputs", arg("a"), arg("b"))
    add("assumptions", lambda s, a: s.assumptions(), "List all assumptions of the study")
    add("show", lambda s, a: s.show(a.name), "Show data, an operation or a template", name)
    add("list", lambda s, a: s.listing(), "List everything declared")
    add("read", _read, "Print the bytes of data", name)
    add("verify", lambda s, a: s.verify(), "Check that all stored copies are intact")
    add("drop", lambda s, a: s.drop(a.name), "Delete the bytes of a result but keep its place", name)
    add("clean", lambda s, a: s.clean(), "Forget cached runs that no result comes from")
    add("export", lambda s, a: s.lean_export(
            a.folder, _pairs(a.names, values=False), imports=a.imports or ()),
        "Write results and claims as a Lean module", arg("folder"),
        arg("names", nargs="+", metavar="LEAN_NAME=DATA"),
        arg("--import", dest="imports", action="append", metavar="MODULE",
            help="a module that the Lean form of a claim uses"))
    add("prove", lambda s, a: s.lean_check(a.folder, proves=_pairs(a.proves, values=False)),
        "Check a Lean project and record what its theorems used", arg("folder"),
        arg("--proves", action="append", metavar="THEOREM=CLAIM"))
    add("view", _view, "Write the graph as an HTML page", arg("path", nargs="?", default="graph.html"))
    return parser


def _plan(study, a):
    # Reuse is recorded even here. It is true whether or not anything runs.
    plan = study.plan(*a.names)
    return {"run": [op["name"] for op in plan["run"]], "reused": sorted(plan["reused"])}


def _read(study, a):
    sys.stdout.buffer.write(study.read(a.name))


def _view(study, a):
    from .view import page

    Path(a.path).write_text(page(study))
    return {"page": str(Path(a.path).resolve())}


def main(argv=None):
    args = _parser().parse_args(argv)
    if args.command == "guide":
        print(Path(__file__).with_name("guide.md").read_text(), end="")
        return 0
    try:
        with open_study(args.root, create=args.command == "init") as study:
            if args.command == "init":
                result = {"study": str(study.root)}
            else:
                result = args.call(study, args)
        if args.command != "read":
            print(json.dumps(result, indent=2, ensure_ascii=False) if args.json
                  else text.render(args.command, result))
        failed = isinstance(result, dict) and (result.get("failed") or result.get("blocked"))
        damaged = args.command == "verify" and not result["intact"]
        return 1 if (args.command == "run" and failed) or damaged else 0
    except Error as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False) if args.json
              else f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
