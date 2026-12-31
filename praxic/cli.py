"""The command line. Prints short text, or JSON with ``--json``."""

import argparse
import json
import os
import signal
import sys
import traceback
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import __version__, sweep, text
from .graph.changes import DamagedChange
from .store import Error
from .study import Text, damaged_report, open_study

PAIRS = """NAME=DATA uses existing data. NAME:=JSON makes new data, e.g. 'device:="RTX 3050"'"""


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
                given = Text(given)
        found[name] = given
    return found


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        raise Error(f"{text!r} is not JSON. Quote texts twice, like '\"text\"'") from None


def _chosen(a):
    if a.select and len(a.select) > 1:
        raise Error("Give --select once. Combine conditions with 'and' or 'or'")
    return {"select": a.select[0] if a.select else None, "include_hidden": a.include_hidden}


def _worker(value):
    example = "Use --worker cores=4,gpus=1 or a JSON object with quoted keys. Values with commas need JSON"
    if value.lstrip().startswith("{"):
        try:
            return json.loads(value)
        except ValueError:
            raise Error(example) from None
    options = {}
    for pair in value.split(","):
        key, mark, raw = pair.partition("=")
        if not mark or not key or not raw or key in options:
            raise Error(example)
        if key in ("cores", "memory", "nodes", "gpus", "minutes", "jobs") and raw.isdecimal():
            raw = int(raw)
        options[key] = raw
    return options


def _files(items):
    """``a`` stands for ``a=a``, and ``a=`` for no file."""
    return {k: (v if mark else k) or None for k, mark, v in (i.partition("=") for i in items or ())}


def _outputs(items):
    """Keep automatic names distinct from an explicit -o x=x."""
    return {k: v if mark else None for k, mark, v in (i.partition("=") for i in items)}


def _amounts(items):
    return {k: int(v) if v.isdigit() else v for k, v in _pairs(items, values=False).items()}


def _place(a):
    """What ``ignore`` and ``depend`` are about."""
    if a.given and a.always:
        raise Error("Use --given or --always, not both")
    given = {k: v or None for k, _, v in (i.partition("=") for i in a.given or ())}
    return {"template": a.template, "operation": a.operation, "outputs": a.output,
            "given": given or ({} if a.always else None), "preview": a.preview}


class _Command(argparse.ArgumentParser):
    """Takes options between names. Python 3.11 refuses ``save out --check a`` without this."""

    _nested = False

    def parse_known_args(self, args=None, namespace=None):
        if self._nested:
            return super().parse_known_args(args, namespace)
        self._nested = True
        try:
            return self.parse_known_intermixed_args(args, namespace)
        finally:
            self._nested = False


def _announce(pool, seconds, waits):
    """``waits`` has the operations that this pool needs, and the batches that compute them."""
    try:
        if waits:
            listed = ", ".join(f"{name} in batch {batch}" for name, batch in waits.items())
            print(f"Pool {pool} waits for {listed}. Commands that need it start as soon as it is there.",
                  file=sys.stderr, flush=True)
        if seconds:
            print(f"Pool {pool} will wait {seconds} s for additions after work finishes.",
                  file=sys.stderr, flush=True)
    except BrokenPipeError:
        pass  # Keep the worker alive if the reader leaves.


def _tell(line):
    try:
        print(line, file=sys.stderr, flush=True)
    except BrokenPipeError:
        pass  # The study goes on without a reader.


def _allocation(a):
    """The job options that ``submit`` and ``follow`` share."""
    names = ("jobs", "minutes", "cores", "memory", "gpus", "nodes", "partition", "account", "qos",
             "constraint", "python", "extra")
    return {**{name: getattr(a, name) for name in names},
            "workers": [_worker(w) for w in a.worker] if a.worker else None}


def _parser():
    parser = argparse.ArgumentParser(
        prog="praxic", allow_abbrev=False, description="One graph of data and operations for computational research."
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--root", default=".", help="directory of the study")
    parser.add_argument("--json", action="store_true", help="print everything, as JSON")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND",
                                     parser_class=_Command)

    def add(name, call, help, *arguments):
        sub = commands.add_parser(name, allow_abbrev=False, help=help, description=help)
        for flags, options in arguments:
            sub.add_argument(*flags, **options)
        sub.set_defaults(call=call)
        return sub

    def arg(*flags, **options):
        return flags, options

    name = arg("name")
    names = arg("names", nargs="*", help="data or operations, by default everything")
    about = arg("--about", help="a note for readers")
    every = arg("--include-hidden", action="store_true", help="also data that a tag hides by default")
    choose = (arg("--select", "-s", action="append", metavar="CONDITION",
                  help="data by tag and state instead of by name, as one quoted text like "
                       "'final and stale'. See the guide"), every)
    maybe = arg("name", nargs="?")
    levels = arg("--levels", type=int, help="stop after this many operations")

    add("guide", None, "Print the guide. Start here")
    add("init", None, "Create a study in this directory")
    add("status", lambda s, a: s.status(include_hidden=a.include_hidden),
        "Say where the study stands and what to do next", every)
    add("file", lambda s, a: s.file(a.name, a.path, about=a.about),
        "Declare an existing file, or say where it is now", name, arg("path", nargs="?"), about)
    add("value", lambda s, a: s.value(a.name, _json(a.value), about=a.about),
        "Declare data with these contents, given as JSON. Praxic keeps the file", name, arg("value"), about)
    add("claim", lambda s, a: s.claim(a.name, a.text, lean=a.lean, about=a.about),
        "State a claim. It is an assumption until something supports it",
        name, arg("text"), arg("--lean", help="the same statement in Lean"), about)
    add("template", lambda s, a: s.template(
            a.name, a.run, outputs=_outputs(a.output), inputs=_files(a.input),
            resources=_amounts(a.resource), env=a.env or (), about=a.about or "",
            chooses=a.chooses, limit=a.limit),
        "Describe how to run something",
        name, arg("run", help="command without a shell. Quote literal operators like '>' inside it. "
                                "Use {input:path} for in-input, {input:value} for contents, and "
                                "{output} for out-output. See plan for the actual names. "
                                "{input:path=NAME} sets the name of the file, {input:path:own} keeps and counts its own"),
        arg("--output", "-o", action="append", required=True, metavar="NAME[=FILE]"),
        arg("--input", "-i", action="append", metavar="NAME=[FILE]",
            help="an input the command does not name, and what its file is called"),
        arg("--resource", "-r", action="append", metavar="KEY=AMOUNT",
            help="cores, memory (MiB), gpus, nodes, ranks or seconds. An input can give the amount"),
        arg("--env", action="append", metavar="NAME",
            help="save this variable's current value in the template. Never use for secrets"),
        arg("--chooses", metavar="OUTPUT",
            help="this output is a JSON list of the steps to do next. Praxic declares them and goes on"),
        arg("--limit", type=int, metavar="STEPS",
            help="how many steps may follow from one declared decision, by default 100"),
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
    where = (arg("input"), arg("--template"), arg("--operation"),
             arg("--output", "-o", action="append", help="only for this output"))
    made_for = (arg("--given", action="append", metavar="INPUT=DATA",
                    help="what the claim was made for, usually the program. If it changes, "
                         "the claim stops counting until you confirm it"),
                arg("--always", action="store_true", help="the claim holds whatever the other inputs are"),
                arg("--preview", action="store_true", help="change nothing, show which results it reaches"))
    add("ignore", lambda s, a: s.ignore(a.input, because=a.because, **_place(a)),
        "Say that outputs do not depend on an input, for a template or one operation",
        *where, arg("--because", required=True, metavar="CLAIM"), *made_for)
    add("depend", lambda s, a: s.depend(a.input, because=a.because, **_place(a)),
        "Say that outputs do depend on an input, as they do by default",
        *where, arg("--because", metavar="CLAIM", help="a claim that vouches for the input"), *made_for)
    add("inherit", lambda s, a: s.inherit(a.input, operation=a.operation, outputs=a.output),
        "Let the template decide again about an input of an operation",
        arg("input"), arg("--operation", required=True), where[-1])
    add("map", lambda s, a: s.map(a.name),
        "Show which output depends on which input, for an operation, a result or a template", name)
    add("judge", lambda s, a: s.judge(a.claim, a.text, lean=a.lean, reasoning=a.reasoning,
                                      evidence=a.evidence, who=a.who),
        "Conclude a claim from evidence",
        arg("claim"), arg("text", nargs="?"), arg("--reasoning", required=True),
        arg("--evidence", "-e", action="append", required=True), arg("--who", required=True),
        arg("--lean", help="the claim in Lean"))
    add("confirm", lambda s, a: s.confirm(a.claim, who=a.who),
        "Say that a claim still holds after its evidence or program changed",
        arg("claim"), arg("--who", help="who judged. Needed if the claim comes from a judgment"))
    add("withdraw", lambda s, a: s.withdraw(a.name, a.reason, **_chosen(a)),
        "Take back data or a claim, and see what loses support", maybe, arg("reason"), *choose)
    add("restore", lambda s, a: s.restore(a.name, **_chosen(a)), "Undo a withdrawal", maybe, *choose)
    tag = arg("tag")
    add("tag", lambda s, a: s.tag(a.tag, *a.names, hide=a.hide, about=a.about, **_chosen(a)),
        "Mark data in your own words. This never changes a result or its freshness", tag,
        arg("names", nargs="*", help="data, or operations for all their results"), *choose,
        arg("--hide", action="store_true", default=None, help="leave data with this tag out of views by default"),
        arg("--show", dest="hide", action="store_false", help="undo --hide"), about)
    add("untag", lambda s, a: s.untag(a.tag, *a.names, **_chosen(a)),
        "Take a tag off data", tag, arg("names", nargs="*"), *choose)
    add("tags", lambda s, a: s.tags(), "List all tags")
    add("remove", _remove,
        "Remove data or an operation, a template or a tag", maybe, *choose,
        arg("--template", action="store_true",
            help="a template. Operations that use it keep it, but it gets no new ones"),
        arg("--tag", action="store_true", help="forget a tag. The data stay"),
        arg("--cascade", action="store_true", help="also everything that needs it"))
    fresh = arg("--fresh", action="store_true", help=(
        "requires names. Rerun their producers even if current. Each command refreshes all outputs, "
        "which can trigger downstream work. Current ancestors remain reusable"))
    add("plan", lambda s, a: s.plan(*a.names, fresh=a.fresh, **_chosen(a)),
        "Show what would run, without running it", names, *choose, fresh)
    idle = arg("--idle-seconds", type=int, default=0, help="wait for additions after finishing work")
    add("run", lambda s, a: s.run(*a.names, fresh=a.fresh, cores=a.cores, memory=a.memory,
                                  idle_seconds=a.idle_seconds, _announce=_announce, **_chosen(a)),
        "Bring results up to date. Named ones also get deleted bytes back", names, *choose, idle, fresh,
        arg("--cores", type=int), arg("--memory", type=int, help="MiB"))
    allocation = (
        arg("--machine", default="slurm", help="installed machine adapter (default slurm)"),
        arg("--worker", action="append", metavar="OPTIONS",
            help="repeat for different job sizes, e.g. --worker cores=4,gpus=1 or JSON"),
        arg("--jobs", type=int), arg("--minutes", type=int),
        *(arg(f"--{k}", type=int) for k in ("cores", "gpus", "nodes")),
        arg("--memory", type=int, help="MiB per node (largest request, otherwise 2048 per CPU)"),
        *(arg(f"--{k}") for k in ("partition", "account", "qos", "constraint")),
        arg("--python", help="interpreter on the nodes"),
        arg("--extra", action="append", help="another machine option, like --extra=--exclusive"))
    add("submit", lambda s, a: s.submit(
            *a.names, fresh=a.fresh, dry_run=a.dry_run, idle_seconds=a.idle_seconds, machine=a.machine, **_chosen(a), **_allocation(a)),
        "Bring results up to date on a machine", names, *choose, idle,
        arg("--dry-run", action="store_true", help="preview allocation and submission arguments from collected results. Real submission collects first"),
        fresh, *allocation)
    add("follow", lambda s, a: s.follow(
            *a.names, every=a.every, idle_seconds=a.idle_seconds, _tell=_tell, machine=a.machine, **_chosen(a), **_allocation(a)),
        "Run on a machine and stay until no decision asks for more. Start it again if it dies", names, *choose,
        arg("--every", type=float, default=30, metavar="SECONDS", help="how often to look at the jobs"),
        arg("--idle-seconds", type=int, default=120, help="how long the jobs wait for the next steps"),
        *allocation)
    add("add", lambda s, a: s.add(a.pool, *a.names, fresh=a.fresh, **_chosen(a)),
        "Give an existing worker pool more work", arg("pool"), arg("names", nargs="*"), *choose, fresh)
    add("close", lambda s, a: s.close_pool(a.pool), "Finish accepted work and stop waiting", arg("pool"))
    add("collect", lambda s, a: s.collect(a.batch, confirm_ended=a.confirm_ended, set_aside=a.set_aside),
        "Import results. Exit 1 while work remains or if anything failed",
        arg("batch", nargs="?", help="one batch, including a previously collected one"),
        arg("--confirm-ended", action="store_true",
            help="only after verifying all work stopped. Can archive a live pool or release a missing pool's ID"),
        arg("--set-aside", action="store_true",
            help="the same for a pool that cannot be collected. Moves its files away and imports nothing"))
    add("cancel", lambda s, a: s.cancel(a.batch), "Stop submitted work", arg("batch"))
    add("take-over", lambda s, a: s.take_over(a.claim),
        "Let others change pools again after a process or its machine was lost. Only after verifying that it stopped",
        arg("claim", help="the claim that Praxic named when it refused a change"))
    add("check", lambda s, a: s.check(*a.names, levels=a.levels, **_chosen(a)),
        "Say which results are up to date, and why not. Exits with 1 if any is not, also a hidden one",
        names, *choose, levels)
    add("trace", lambda s, a: s.trace(a.name, levels=a.levels, exclude_hidden=a.exclude_hidden, **_chosen(a)),
        "Show what a result rests on", maybe, *choose, levels,
        arg("--exclude-hidden", action="store_true",
            help="leave out what a tag hides, unless it has a problem, and say how much"))
    add("affects", lambda s, a: s.affects(a.name, levels=a.levels, **_chosen(a)),
        "Show what a change would affect", maybe, *choose, levels)
    add("compare", lambda s, a: s.compare(a.a, a.b),
        "Show where two results come from different inputs", arg("a"), arg("b"))
    add("assumptions", lambda s, a: s.assumptions(), "List all assumptions of the study")
    show = add("show", lambda s, a: s.show(a.name, kind=a.kind),
               "Show data, an operation or a template", name)
    kinds = show.add_mutually_exclusive_group()
    for kind in ("operation", "template"):
        kinds.add_argument("--" + kind, dest="kind", action="store_const", const=kind, help=f"only the {kind}")
    add("list", _list, "List declarations or tabulate a sweep", *choose,
        arg("--table", metavar="TEMPLATE", help="one row per operation of this template"),
        arg("--field", action="append", metavar="OUTPUT:/pointer",
            help="extract this JSON field in the table. Repeat for more columns"),
        arg("--csv", action="store_true", help="print the table as CSV. Notes go to stderr"))
    add("read", lambda s, a: s.read(a.name), "Print the bytes of data", name)
    add("path", lambda s, a: {"path": s.path(a.name)},
        "Print where the bytes of a result are, to read a part of a large file", name)
    add("save", _save,
        "Write results as ordinary files", arg("folder"),
        arg("names", nargs="*", metavar="DATA[=FILE]", help="by default all results"), *choose,
        arg("--check", action="store_true", help="write nothing, compare the files that are there"))
    add("import", lambda s, a: s.import_study(a.folder, a.prefix, discard_changes=a.discard_changes),
        "Copy another study into this one, with PREFIX/ before every name",
        arg("folder"), arg("prefix"),
        arg("--discard-changes", action="store_true", help="replace PREFIX/ with their version, removing your "
            "edits and additions. A part keeps earlier imports of names it omits"))
    add("extract", lambda s, a: s.extract(a.folder, a.names or None, **_chosen(a)),
        "Write results with everything they rest on as a study of their own",
        arg("folder", help="a new folder"),
        arg("names", nargs="*", help="data or operations, by default the whole study"), *choose)
    add("verify", lambda s, a: s.verify(), "Check stored copies and say what the study does not hold")
    add("drop", lambda s, a: s.drop(*a.names, **_chosen(a)), "Delete the bytes of results but keep their place",
        arg("names", nargs="*"), *choose)
    add("history", lambda s, a: s.history(a.name, limit=a.limit, remove=a.remove),
        "Inspect collected runs, logs and files by step or result name", maybe,
        arg("--limit", type=int, metavar="BYTES", help="set the study budget and drop excess files now"),
        arg("--remove", type=int, metavar="RUN", help="forget one run listed in history"))
    add("clean", lambda s, a: s.clean(), "Release unbound runs from reuse and apply the history budget")
    add("export", lambda s, a: s.lean_export(
            a.folder, _pairs(a.names, values=False), imports=a.imports or (), fields=a.field or ()),
        "Write results and claims as a Lean module", arg("folder"),
        arg("names", nargs="+", metavar="LEAN_NAME=DATA"),
        arg("--field", action="append", metavar="LEAN_NAME",
            help="read DATA:/pointer as a JSON field even if it is also a data name"),
        arg("--import", dest="imports", action="append", metavar="MODULE",
            help="a module that the Lean form of a claim uses"))
    add("prove", lambda s, a: s.lean_check(a.folder, proves=_pairs(a.proves, values=False)),
        "Check a Lean project and record what its theorems used", arg("folder"),
        arg("--proves", action="append", metavar="THEOREM=CLAIM"))
    add("view", _view, "Write the graph as an HTML page", arg("path", nargs="?", default="graph.html"), *choose)
    return parser


def _list(study, a):
    if a.table is None:
        if a.field or a.csv:
            raise Error("Choose a template for the table with --table NAME")
        return study.listing(**_chosen(a))
    if a.json and a.csv:
        raise Error("Choose --json or --csv")
    table = study.table(a.table, fields=a.field or (), **_chosen(a))
    return sweep.strict_json(table) if a.json else table


def _remove(study, a):
    if not (a.template or a.tag):
        return study.remove(a.name, cascade=a.cascade, **_chosen(a))
    if a.template and a.tag or a.name is None or a.select:
        raise Error("Name one template or one tag to remove")
    return (study.remove_template if a.template else study.remove_tag)(a.name)


def _save(study, a):
    """A bare name keeps the data name. An explicit file takes a single result."""
    with study.looking():
        files = {}
        for item in a.names:
            if "=" in item:
                files.update(_files([item]))
            else:
                files.update((n, n) for n in study._results(item))
        return study.save(a.folder, files or None, check=a.check, **_chosen(a))


def _view(study, a):
    from . import view

    shown = view.model(study, **_chosen(a))
    Path(a.path).write_text(view.render(study, shown))
    return {"page": str(Path(a.path).resolve()), **{k: shown[k] for k in ("selected", "hidden") if k in shown}}


def _unhappy(args, result):
    """Whether a script should stop here."""
    match args.command:
        case "run" | "follow":
            return not result["succeeded"] or bool(result.get("elsewhere"))
        case "submit" | "add":
            return any(result.get(key) for key in ("unreached", "not_followed", "not_chosen"))
        case "collect":
            return any(not r["succeeded"] for r in result.values())
        case "check":
            return not result["current"]
        case "verify":
            return not (result["data_complete"])
        case "save":
            return bool(result["differ"] or result["missing"] or result.get("nothing_checked"))
    return False


@contextmanager
def _output(standalone):
    """Only the standalone CLI owns the descriptors Python flushes at exit."""
    if not standalone:
        yield
        return
    try:
        try:
            yield
        finally:
            # argparse can exit with buffered help waiting to be written.
            sys.stdout.flush()
            sys.stderr.flush()
    except BrokenPipeError:
        # A second failed flush at shutdown would print a warning and exit 120.
        with open(os.devnull, "wb") as sink:
            for stream in (sys.stdout, sys.stderr):
                os.dup2(sink.fileno(), stream.fileno())
        raise SystemExit(128 + signal.SIGPIPE) from None


def main(argv=None):
    with _output(argv is None):
        args = _parser().parse_args(argv)
        if args.command == "guide":
            print(Path(__file__).with_name("guide.md").read_text(), end="")
            return 0
    standalone = argv is None
    try:
        with ExitStack() as opened:
            return _answer(args, opened, standalone=standalone)
    except BrokenPipeError:
        raise
    except OSError as exc:
        with _output(standalone):
            print(json.dumps({"error": str(exc)}) if args.json else f"Error: {exc}", file=sys.stderr)
    except Exception:
        with _output(standalone):
            traceback.print_exc()
    return 2  # Python would exit with 1, which stands for an answer here.


def _answer(args, opened, *, standalone):
    """The study stays open until its report is out, to record which failures reached the caller."""
    batches = None
    try:
        read_only = args.command in ("status", "plan", "check", "list", "show", "tags", "verify", "extract") or (
            args.command == "submit" and args.dry_run or
            args.command == "history" and args.limit is None and args.remove is None)
        try:
            study = opened.enter_context(open_study(args.root, create=args.command == "init", read_only=read_only))
        except DamagedChange as exc:
            if args.command != "verify":
                raise
            result = damaged_report(exc)
        else:
            batches, study.batches.defer = study.batches, True
            result = {"study": str(study.root)} if args.command == "init" else args.call(study, args)
        code = int(_unhappy(args, result))
    except Error as exc:
        with _output(standalone):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False) if args.json
                  else f"Error: {exc}", file=sys.stderr, flush=True)
        code = 2
    except KeyboardInterrupt:
        return 130
    else:
        with _output(standalone):
            if args.command == "read":
                sys.stdout.buffer.write(result)
            elif args.command == "list" and args.csv:
                for warning in result.get("warnings", []):
                    print(f"Warning: {warning}", file=sys.stderr)
                for line in text.notes(result):
                    print(line, file=sys.stderr)
                text.csv_table(result, sys.stdout)
                sys.stdout.flush()
            elif args.command == "list" and args.json and args.field:
                print(sweep.json_text(result), flush=True)
            else:
                options = {"levels": args.levels} if args.command == "trace" else {}
                print(json.dumps(result, indent=2, ensure_ascii=False) if args.json
                      else text.render(args.command, result, **options), flush=True)
    if batches:
        try:
            batches.acknowledge()
        except (Error, OSError) as exc:
            print(f"Warning: these failures will be reported again ({exc})", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
