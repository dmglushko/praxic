"""Declare work, run what is needed, and reuse what was already computed."""

import json
import os
import re
import secrets
import shlex
import shutil
import time
from contextlib import contextmanager
from functools import partial, wraps
from graphlib import TopologicalSorter
from pathlib import PurePosixPath
from typing import NamedTuple

from . import choices, history, lean, parts, sweep, unattended
from .graph import (
    AWAITING,
    FINE,
    NOT_RUN,
    OUT_OF_DATE,
    REVIEW,
    TEMPLATE,
    UNCHOSEN,
    UNFOLLOWED,
    UNSUPPORTED,
    WITHDRAWN,
    Aim,
    Graph,
    Links,
    NeedsClaim,
    change,
    check_name,
    consistent,
    exact,
    on_latest,
    split,
)
from .graph.changes import DamagedChange
from .graph.records import ATTEMPTS, _again
from .store import (
    Blobs,
    Error,
    Unclear,
    argument,
    block,
    copy_file,
    digest,
    dumps,
    hash_file,
    report_read_errors,
)
from .twins import Known, Twins, share
from .twins import key as same_inputs
from .workflow import engine, failures, machines, slurm, submission, supplies
from .workflow.batches import Batches, Commands, Outdated, summarize
from .workflow.pools import submitter

_HOLE = engine.HOLE
_PLAIN = re.compile(r"[\w.+@%=,:][\w.+@%=,:-]*")
_RESOURCES = {"cores": 1, "memory": 0, "gpus": 0, "nodes": 1, "ranks": 1, "seconds": 3600}
_LONGEST = 86400  # seconds between two looks of ``follow``
_SHELL_OPERATORS = {"&&", "||", ";", "|", "|&", "&", "&>", "&>>"}
_REDIRECTION = re.compile(r"[0-9]*(?:>|>>|<|<<|<<<|<<-|<>|>\||[<>]&(?:[0-9]+|-)?)")


class _Unprepared(Error):
    """One command cannot be prepared, which says nothing about the others."""

    def __init__(self, message, operation):
        super().__init__(message)
        self.operation = operation


@contextmanager
def _preparing(op):
    try:
        yield
    except (Error, FileNotFoundError, PermissionError) as exc:
        raise _Unprepared(str(exc), op["name"]) from exc


def open_study(root=".", *, create=False, read_only=False):
    return Study(root, create=create, read_only=read_only)


def damaged_report(exc):
    """What verify can tell when a damaged change prevents reading the graph."""
    return {"intact": False, "data_complete": False, "lacks": [str(exc)], "checked": 0, "deleted": [],
            "damaged": [{"data": f"change {exc.path.name}", "copy": str(exc.path)}],
            "sources": {}, "missing_sources": {}, "missing_logs": [], "missing_commands": [],
            "installed_programs": {}, "unchecked_proofs": {}}


def _arguments(command):
    """Split like shlex.split, preserving the distinction between > and '>'."""
    if not isinstance(command, str):
        return list(command)
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    argv = []
    while True:
        start = lexer.instream.tell()
        try:
            word = lexer.get_token()
        except ValueError as exc:
            raise Error(f"Invalid command: {exc}") from None
        if word is None:
            return argv
        operator = word in _SHELL_OPERATORS or _REDIRECTION.fullmatch(word)
        if operator and command[start:lexer.instream.tell()].strip(lexer.whitespace) == word:
            raise Error(f"No shell interprets {word!r} in a template. Use a script or "
                        """bash -c 'cat "$1" > "$2"' bash {src:path} {out}. """
                        f"For a literal argument quote '{word}' in the template or pass a list in Python")
        argv.append(word)


def _check_idle(seconds):
    if type(seconds) is not int or seconds < 0:
        raise Error("idle_seconds must be a nonnegative whole number")


def _check_amount(key, amount):
    least = 0 if key in ("memory", "gpus") else 1
    if type(amount) is not int or amount < least:
        raise Error(f"{key} must be a whole number from {least}, not {amount!r}")


def _is_file_name(name):
    path = PurePosixPath(name)
    return bool(name) and not path.is_absolute() and ".." not in path.parts and str(path) == name


def _file_name(name):
    if not _is_file_name(name):
        raise Error(f"Invalid file name {name!r}. Use a relative path without '..'")
    return name


def _slot(ports, port):
    """The template's input behind a port: ``parts/a`` belongs to the folder ``parts/``."""
    folder = port.partition("/")[0] + "/"
    return port if port in ports or folder not in ports else folder


def _keep_apart(names):
    """Refuse {port: file name} if one file would replace another, or lie inside it."""
    owner = {}
    for port, file in names.items():
        if (other := owner.setdefault(_file_name(file), port)) != port:
            raise Error(f"{other!r} and {port!r} would both be the file {file!r}. "
                        "Give one of them another name in the template, like {input:path=NAME}")
        if any(len(os.fsencode(part)) > 255 for part in PurePosixPath(file).parts):
            raise Error(f"A name in work path {file!r} for {port!r} exceeds 255 bytes. "
                        "Choose a shorter file name in the template")
    for file, port in owner.items():
        for parent in PurePosixPath(file).parents:
            if other := owner.get(str(parent)):
                raise Error(f"{port!r} would be the file {file!r}, inside {other!r}. "
                            "Give one of them another name in the template")


def _with_suffix(name, suffix):
    return name if name.endswith(suffix) else name + suffix


class Text(str):
    """A literal string even where an input would normally name existing data."""


class Irrelevant:
    """An input that ``use`` gets together with the reason why it does not matter."""

    def __init__(self, source, because, given, outputs):
        self.source = _again(source)
        self.because = because
        self.given = _again(given)
        self.outputs = _again(outputs)


def irrelevant(source, *, because, given, outputs=None):
    """Mark an input that never matters, to plug it into many operations.

    This only saves typing. ``use`` writes an ordinary statement for that
    operation, like ``ignore`` does, and drops it when you plug in something else.
    """
    return Irrelevant(source, because, given, outputs)


def _batch_change(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        return self._look_first(lambda: method(self, *args, **kwargs))
    return locked


@consistent
class Study(Graph):
    """The Python interface. See Study.public_methods for the supported calls.

    Other attributes, including records, bind and producer, are implementation
    details shared with the graph and workflow code.
    """

    public_methods = (
        "edit", "close", "file", "value", "claim", "template", "use", "clone",
        "ignore", "depend", "inherit", "map", "judge", "confirm", "withdraw", "restore",
        "remove", "remove_template", "tag", "untag", "tags", "remove_tag", "plan", "run", "submit", "follow", "add", "close_pool",
        "collect", "cancel", "take_over",
        "status", "check", "trace", "affects", "compare", "assumptions", "show",
        "listing", "table", "names", "operations", "templates", "template_spec", "read", "path",
        "save", "import_study", "extract", "verify", "history", "drop", "clean", "lean_export", "lean_check",
    )

    WORDS = (*Graph.WORDS, "failed", "blocked", "pending", "queued", "running", AWAITING)

    def __init__(self, root, *, create=False, read_only=False):
        super().__init__(root, create=create, read_only=read_only)
        self.batches = Batches(self.home, self.records)
        self.logs = Blobs(self.home / "logs")  # of runs that were copied from another study

    def _check_edit(self):
        if not self.batches.locked:
            self.batches.check_format()

    # Execute ----------------------------------------------------------------

    @change
    def template(self, name, command, *, outputs, inputs=None, resources=None, env=(), about="",
                 chooses=None, limit=None):
        """Describe how to run something, without saying on what.

        ``command`` is what you would type in a terminal, with ``{name}`` for
        each output. For each input, say how the command gets it:

        ``{name:path}``       a file called ``in-name``. Only its contents count
        ``{name:path=FILE}``  a file called FILE. Only its contents count
        ``{name:path:own}``   a file with its own name, which counts too
        ``{name:value}``      the contents as text

        No shell interprets the command. Quote literal shell operators in
        a string or pass a list of arguments. ``env`` names environment variables
        to capture now, or maps names to values. Their values are public
        parts of the template and count for reuse.

        ``outputs`` lists the outputs, or sets names with ``{output: file name}``.
        An automatic ``{result}`` is called ``out-result``. An output the command
        does not mention keeps its literal name. Templates that already have bare
        names keep them when declared again. See ``plan()`` for the actual files.
        ``inputs`` maps extra input names to files, as
        ``{input: file name}``. Give None instead of a file name for an input
        that only tells runs apart, like a repetition. The command never sees it.

        An input whose name ends in a slash, like ``parts/``, is a folder of
        any number of files. The command sees the folder's name.

        ``chooses`` names an output that says what to do next, as a JSON list
        of steps such as ``{"use": "solve", "name": "solve-80", "inputs": {"code":
        "solver.py"}, "values": {"panels": 80}, "outputs": {"solution": "solution-80"}}``.
        Praxic declares them, and ``run`` and ``follow`` go on with them. ``limit``
        is how many steps may follow from one decision that you declared, by default 100.
        """
        check_name(name)
        argv = _arguments(command)
        if not argv:
            raise Error("Empty command")
        outputs = dict(outputs) if isinstance(outputs, dict) else dict.fromkeys(outputs)
        if not outputs:
            raise Error("An operation needs at least one output")
        previous = self.records.data.get(TEMPLATE + name)
        ports, files, automatic = self._parameters(argv, outputs, self._spec(previous) if previous else {})
        example = 'inputs={"versions": None, "helper": "helper.py"}'
        for port, file in self._input_mapping(inputs, example).items():
            if file is not None and not isinstance(file, str):
                raise Error(f"Template input {port!r} needs a file name or None, for example {example}")
            if port in ports:
                raise Error(f"The command already names {port!r}, so leave it out here. To choose what its "
                            f"file is called, write {{{port}:path=NAME}} in the command")
            ports[port] = "path" if file else "hidden"
            if file:
                files[port] = file.rstrip("/") if port.endswith("/") else file
        for port in (*ports, *outputs):
            check_name(port)
            if "/" in port[:-1] or port in outputs and "/" in port:
                raise Error(f"Invalid name {port!r}. Only a folder of inputs has a slash, at its end")
            if owner := automatic.get(port.rstrip("/")):
                hint = f"-o {owner}=NAME" if owner in outputs else f"{{{owner}:path=NAME}}"
                raise Error(f"The automatic file name for {owner!r} matches another port {port!r}. "
                            f"Choose an explicit file name with {hint}")
        if both := ports.keys() & outputs.keys():
            raise Error(f"Both an input and an output: {', '.join(sorted(both))}")
        _keep_apart({**outputs, **files})
        resources = dict(resources or {})
        for key, amount in resources.items():
            if key not in _RESOURCES:
                raise Error(f"Unknown resource {key!r}. Use {', '.join(_RESOURCES)}")
            if not isinstance(amount, str):
                _check_amount(key, amount)
            elif amount not in ports or amount.endswith("/"):
                raise Error(f"{key} takes its amount from an unknown input {amount!r}")
        environment = engine.environment(env)
        if chooses is not None and chooses not in outputs:
            raise Error(f"There is no output {chooses!r} that could choose. It has {', '.join(outputs)}")
        if limit is not None and (chooses is None or type(limit) is not int or limit < 1):
            raise Error("limit is a whole number from 1, for a template with an output that chooses")
        with self.edit():
            for op in self._other_ports({TEMPLATE + name: (ports, outputs)}):
                raise Error(f"{op['name']!r} uses other inputs or outputs of {name!r}. "
                            "Use a new template name and new output names to keep the existing results. "
                            "If you set --name, choose a new operation name too.")
            spec = {"argv": argv, "inputs": ports, "files": files, "outputs": outputs, "resources": resources}
            if environment:
                spec["env"] = environment
            if chooses is not None:
                spec |= {"chooses": chooses, **({"limit": limit} if limit else {})}
            if previous and (scope := self._spec(previous).get("scope")):
                spec["scope"] = scope  # A later decision still declares steps in the imported study.
            # Unsorted, because the order of the inputs is the order of the map.
            self.records.put_data(TEMPLATE + name, kind="template", command=json.dumps(spec),
                                  about=about)
            self._drop_rules(TEMPLATE + name, ports, outputs)
        return name

    def _other_ports(self, templates):
        """The operations that do not fit their template, if that would have these {name: (inputs, outputs)}."""
        for op in self.operations("execute"):
            if op["does"] in templates:
                ports, outputs = templates[op["does"]]
                if {_slot(ports, p) for p in op["inputs"]} != ports.keys() or not op["outputs"].keys() <= outputs.keys():
                    yield op

    def _require_ports(self, templates):
        """An import can change a template that operations from here or from an earlier import still use."""
        specs = {name: self._spec(self.records.data[name]) for name in templates}
        misfits = {}
        for op in self._other_ports({name: (spec["inputs"], spec["outputs"]) for name, spec in specs.items()}):
            misfits.setdefault(op["does"], []).append(repr(op["name"]))
        for template, ops in misfits.items():
            raise Error(f"The template {template.removeprefix(TEMPLATE)!r} changed, here or there, and does not fit "
                        f"{', '.join(ops)}. Nothing was imported. Import a version that has these operations too, or "
                        "remove all of them here first")

    @staticmethod
    def _parameters(argv, outputs, old):
        """Resolve file arguments once, so the recipe and worker see the same names."""
        ports, files, automatic = {}, {}, {}

        def default_name(port, *, output=False):
            # Templates from before the prefixes keep bare names. Renaming the
            # files would put every result made with them out of date.
            previous = old.get("outputs" if output else "files", {})
            if port.endswith("/") or previous.get(port) == port:
                return port
            file = ("out-" if output else "in-") + port
            automatic[file] = port
            return file

        for i, part in enumerate(argv):
            for hole in _HOLE.findall(part):
                port, _, way = hole.partition(":")
                way, named, file = way.partition("=")
                if port in outputs:
                    if way or named:
                        raise Error(f"An output is always a file. Write {{{port}}}")
                    if outputs[port] is None:
                        outputs[port] = default_name(port, output=True)
                    continue
                if way not in ("path", "path:own", "value") or named and (way != "path" or not file):
                    raise Error(f"{{{hole}}} does not say how to pass this input. Write {{{port}:path}} for a "
                                f"file, {{{port}:path=NAME}} to choose what it is called, {{{port}:path:own}} to "
                                f"keep and count its own name, or {{{port}:value}} for the contents. "
                                "If the command creates it, list it as an output")
                way = "own" if way == "path:own" else way
                if way == "own" and port.endswith("/"):
                    raise Error(f"{port!r} is a folder and has no name of its own. Its files have, "
                                "and you give them when you use the template")
                if way == "value" and port.endswith("/"):
                    raise Error(f"The folder {port!r} cannot be a value")
                if way == "value" and i == 0:
                    raise Error(f"The program cannot be a value. Start it with: env {{{hole}}} ...")
                if way == "path" and not named:
                    file = default_name(port)
                file = file.rstrip("/") if way == "path" else None
                if ports.setdefault(port, way) != way or files.setdefault(port, file) != file:
                    raise Error(f"{port!r} is passed in two ways. Write it the same everywhere")
        for port, file in outputs.items():
            if file is None:  # no placeholder, so the program supplies this name
                outputs[port] = port
        return ports, {port: file for port, file in files.items() if file}, automatic

    @change
    def use(self, template, *, inputs=None, outputs=None, name=None):
        """Create a real operation: this template, on this data, producing that data.

        Strings in ``inputs`` name existing data. Use ``Text("RTX 3050")`` for
        literal text. Other JSON values such as ``{"threads": 8}`` work
        directly. An output left out
        is called ``operation.output``. Using the same name again replaces
        the inputs, which puts the old results out of date.

        Fill a folder with ``{"parts/": {"a.csv": data, ...}}``, or one by one
        as ``parts/a.csv``. These file names count as part of the input.

        Any input can be marked with ``irrelevant``.
        """
        return self._use(template, inputs=inputs, outputs=outputs, name=name)

    def _use(self, template, *, inputs=None, outputs=None, name=None, chosen=None):
        """``chosen`` is the decision that asked for this step."""
        spec, marks = self.template_spec(template), {}
        inputs = _unmark(self._unfold(spec, _unmark(self._input_mapping(inputs), marks)), marks)
        outputs = dict(outputs or {})
        if name is None:
            if not outputs:
                raise Error("Give the operation a name, or name its outputs")
            name = f"{template}:{next(iter(outputs.values()))}"
        slots = {_slot(spec["inputs"], p) for p in inputs}
        if missing := spec["inputs"].keys() - slots:
            raise Error(f"{template!r} also needs {', '.join(sorted(missing))}")
        if extra := (slots - spec["inputs"].keys()) | (outputs.keys() - spec["outputs"].keys()):
            raise Error(f"{template!r} has no {', '.join(sorted(extra))}")
        old = self.records.ops.get(name)
        if spec.get("deleted") and not (old and old["does"] == TEMPLATE + template):
            raise Error(f"{template!r} was removed, so it gets no new operations. Declare it again first")
        with self.edit():
            prev = self.records.ops.get(name)
            inline = []
            for port, source in inputs.items():
                if isinstance(source, str) and not isinstance(source, Text):
                    inputs[port] = self._result(source)
                else:
                    key = f"{name}.{port}"
                    row = self._find(key)
                    if row and not (prev and port in prev.get("inline", ()) and prev["inputs"][port] == key
                                    and row["kind"] == "file" and row["content"]):
                        raise Error(f"{key!r} already exists. Use {port}={key} to share it, "
                                    "or choose a different operation name")
                    inputs[port] = self.value(key, source)
                    inline.append(port)
                self._check_source(template, spec, port, self.data(inputs[port]))
            made, before = {}, {d: self.records.tags_of(d) for d in prev["outputs"].values()} if prev else {}
            for port in spec["outputs"]:
                made[port] = outputs.get(port, f"{name}.{port}")
                if self._find(made[port]) is None:
                    self._put(made[port], "file")
                elif self.data(made[port])["kind"] != "file":
                    raise Error(f"{made[port]!r} is not a file, so {template!r} cannot produce it")
            op = self._connect(name, TEMPLATE + template, inputs, made, inline=inline, chosen=chosen)
            for port in (prev or {}).get("inline", ()):
                if port not in inline:
                    self._forget_value(prev["inputs"][port], prev)
            self._write_marks(name, marks)
            if prev is None or prev["inputs"] != inputs or prev["outputs"] != made or prev.get("chosen") != chosen:
                # Values of a chosen step rest on the decision, so they can close a circle too.
                self._require_acyclic([*made.values(), *(inputs[p] for p in inline if chosen)])
            self._layout(op, spec)
            lost = {d: tags for d, tags in before.items() if tags and self._find(d) is None}
        return {"operation": name, "inputs": inputs, "outputs": made, **({"tags_lost": lost} if lost else {})}

    def _forget_value(self, value, before):
        """An operation does not use a value any more that was written for it, as it was ``before``."""
        given = any(value in rule["given"].values() for rule in self.records.rules.values())
        if not self.records.users.get(value) and not given:
            self.records.drop_data(value)
        elif "chosen" in before:  # as independent data it would no longer rest on the decision
            raise Error(f"{value!r} was written in {before['name']!r}, which would not contain it any more, "
                        f"but {', '.join(sorted(self.records.users[value])) or 'a claim'} would still use it")

    def _write_marks(self, name, marks):
        """Turn marked inputs into rules of this operation, and drop those of earlier marks."""
        for one in self.records.rules_of(name):
            if one["marked"] == 1:
                self.records.put_rule(id=one["id"], marked=2)
        for port, mark in marks.items():
            self._write(0, port, mark.because, mark.given, None, name, mark.outputs, marked=1)
        for one in self.records.rules_of(name):
            if one["marked"] == 2:
                self.records.drop_rule(one["id"])

    @staticmethod
    def _unfold(spec, inputs):
        """Give every member of a folder a port of its own."""
        found = {}
        for port, source in inputs.items():
            if not (port.endswith("/") and port in spec["inputs"]):
                found[port] = source
                continue
            if not isinstance(source, dict) or not source:
                raise Error(f"{port!r} is a folder. Name each of its files, like {port}a.csv=DATA")
            found |= {port + key: data for key, data in source.items()}
        for port in found:
            if "/" in port:
                _file_name(port)
        return found

    def _layout(self, op, spec):
        """The file name each ``{name}`` of a path stands for, and {port: file name}."""
        files = self.file_names(op)
        own = {p: files[p] for p, way in spec["inputs"].items() if way == "own"}
        for port, file in own.items():
            if file is None:
                data = op["inputs"][port]
                raise Error(f"{port!r} should keep its own file name, but {data!r} has none, because Praxic "
                            f"keeps it. Write {{{port}:path}} or {{{port}:path=NAME}} in {op['does'].removeprefix(TEMPLATE)!r}")
            if not _PLAIN.fullmatch(file):
                raise Error(f"In {op['name']!r}, {port!r} is called {file!r}, which a shell or program "
                            f"could misread. Write {{{port}:path}} or {{{port}:path=NAME}} in the template")
        names = {**spec["outputs"], **spec["files"], **own}
        _keep_apart(names)
        # Folder members are known only at use time. Check them separately
        # because each must live inside its declared folder.
        _keep_apart({port: file for port, file in files.items() if "/" in port})
        return names, files

    @change
    def clone(self, operation, name=None, *, inputs=None, outputs=None):
        """Use the same template again, with some inputs replaced.

        What the operation says about its inputs is copied too, except where
        the clone already says something itself.
        """
        op = self._operation(operation)
        if op["kind"] != "execute":
            raise Error(f"{operation!r} is a {op['kind']}. Only commands can be cloned")
        given = dict(self._input_mapping(inputs))
        for port, row in self.inputs(op).items():
            if port not in given and _slot(given, port) == port:
                given[port] = row["name"]
                if port in op.get("inline", ()) and row["kind"] == "file" and row["content"]:
                    # The clone owns a copy of the exact contents, including literal text.
                    given[port] = Text(self.read(row["name"]).decode())
        with self.edit():
            made = self.use(op["does"].removeprefix(TEMPLATE), name=name, inputs=given, outputs=outputs)
            new = self._operation(made["operation"])
            own = {(one["output"], one["input"]) for one in self.records.rules_of(new["name"])}
            for one in self.records.rules_of(operation):
                # A mark belongs to the input, so it goes when that is replaced.
                replaced = any(p == one["input"] or _slot((), p) == one["input"] for p in inputs or ())
                if (one["output"], one["input"]) not in own and not (one["marked"] and replaced):
                    self.records.put_rule(**{**one, "id": None, "owner": new["name"]})
            self._drop_rules(new["name"], new["inputs"], new["outputs"])
        return made

    def _check_source(self, template, spec, port, row):
        """Refuse at once what cannot work. Later contents are checked before they are used."""
        made = row["kind"] != "claim" and not row["path"] and not row["content"]
        for key, amount in spec["resources"].items():
            if amount == port:
                if made:
                    raise Error(f"{template!r} takes {key} from {port!r}, so it cannot wait for a result")
                self._read_amount(key, row)
        if spec["inputs"].get(port) == "value" and not made:
            if row["path"] and not (self.root / row["path"]).is_file():
                return
            argument(self.read(row["name"]), row["name"])

    # Judgment ---------------------------------------------------------------

    def judge(self, claim, text=None, *, reasoning, evidence, who, lean=None):
        """Record that someone concluded a claim from evidence, and why.

        The reasoning is an input like any other. Nothing produces it, so
        tracing the claim ends there. Repeating the call changes nothing. If
        the evidence or the claim changed since, look at it again and call
        ``confirm``. Other words than those judged before are a new judgment.
        """
        for label, given in (("reasoning", reasoning), ("name of who judged", who)):
            if not isinstance(given, str) or not given.strip():
                raise Error(f"A judgment needs the {label}")
        evidence = [evidence] if isinstance(evidence, str) else list(evidence)
        seen = self._words(claim, text, lean), self._digests(self._targets(evidence))
        if problem := self._judge(claim, text, reasoning, evidence, lean, who, seen):
            raise problem
        return {"claim": claim, "evidence_kept_exact": sorted(self._own_evidence(claim)), **self._outcome(claim)}

    @change
    def _judge(self, claim, text, reasoning, evidence, lean, who, seen):
        """Declare and judge in one step, so nobody else's words can get in between.

        ``seen`` is what the caller could look at. Nobody judges anything else.
        Returns why the evidence allows no judgment yet. The declaration still counts then.
        If evidence must run first, that run treats it as evidence and does not rely on the claim.
        """
        if seen != (self._words(claim, text, lean), self._digests(self._targets(evidence))):
            raise _changed(claim)
        before, op = self._declare_judgment(claim, text, reasoning, evidence, lean)
        if (before
                and before["facts"].get("who") == who
                and before["inputs"].keys() == op["inputs"].keys()
                and before["inputs"]["reasoning"] == digest(reasoning)
                and self._repeats(claim, before, text, lean)):
            return None
        try:
            self._record_judgment(self._operation(op["name"]), claim, who)
        except Error as exc:
            if self.records.overtaken():
                raise  # Then this starts again.
            return exc
        self._require_seen(claim, seen[1])
        return None

    def _declare_judgment(self, claim, text, reasoning, evidence, lean):
        """The run that supported the claim before, and the operation now."""
        name = f"judge:{claim}"
        if text is not None or self._find(claim) is None:
            self.claim(claim, text, lean=lean)
        row = self.data(claim)
        if row["kind"] != "claim":
            raise Error(f"{claim!r} is a {row['kind']}, not a claim")
        if lean is not None and row["lean"] != lean:
            self.records.put_data(claim, lean=lean)
        why = self.value(f"{claim}.reasoning", reasoning)
        old = self.producer(claim)
        prev = self.records.ops.get(name)
        before = old and self.run_of(claim)
        inputs = {"reasoning": why}
        for item in self._targets(evidence):
            # A leading colon cannot occur in a data name.
            inputs[":evidence" if item == "reasoning" else item] = item
        if prev and prev["inputs"].get("reasoning") == why and set(prev["inputs"].values()) == set(inputs.values()):
            inputs = prev["inputs"]  # an imported judgment keeps the names of its inputs
        outputs = {"claim": claim}
        op = self._connect(name, "judgment", inputs, outputs)
        if prev is None or prev["inputs"] != inputs or prev["outputs"] != outputs:
            self._require_acyclic([claim])
        return before, op

    def _repeats(self, claim, before, text, lean):
        """Whether the caller gives no words that differ from those judged before.

        Repeating a call is no new look. If the claim changed otherwise, ``confirm`` it.
        In doubt it is a repetition, because then nobody signs anything.
        """
        readings = self._readings(before)
        if not readings:
            return before["digest"] == self.digest_of(self.data(claim))
        return any(text in (None, old_text) and lean in (None, old_lean or "") for old_text, old_lean in readings)

    def _own_evidence(self, claim):
        """Results that a claim would speak for if they were not evidence for it."""
        links = Links(self)
        return {k for k in links.evidence(claim) if claim in links.claims(k)}

    def _words(self, claim, text=None, lean=None):
        """What a claim says now, apart from what the caller gives new words for."""
        row = self._find(claim) or {}
        return text is None and row.get("content"), lean is None and row.get("lean")

    def _digests(self, names):
        # A line can move from the text into the Lean statement without changing the combined digest.
        return {row["name"]: (self.digest_of(row), row["lean"]) for row in map(self.data, names)}

    def _basis(self, claim):
        """All that a person confirms along with a claim."""
        op = self.producer(claim)
        judged = op is not None and op["kind"] == "judgment"
        return (self._words(claim), judged and (op["inputs"], self._digests(op["inputs"].values())),
                self._outdated(claim))

    def _require_seen(self, claim, digests):
        """A file can still change while its copy is saved."""
        used, op = self.run_of(claim)["inputs"], self.producer(claim)
        if any(name in digests and used[port] != digests[name][0] for port, name in op["inputs"].items()):
            raise _changed(claim)

    def confirm(self, claim, *, who=None):
        """Say that a claim still holds, with everything as it is now.

        A judgment is made again for the present words and evidence, with the same
        reasoning. And where the claim was made for a program or command that
        changed since, it now counts for the new one.
        """
        self.data(claim)
        return self._confirm(claim, who, self._basis(claim))

    @change
    def _confirm(self, claim, who, seen):
        self.data(claim)
        if self._basis(claim) != seen:
            raise _changed(claim)
        op, outdated = self.producer(claim), seen[2]
        judged = op is not None and op["kind"] == "judgment"
        if not judged and not outdated:
            raise Error(f"{claim!r} does not come from a judgment, and nothing it was made for has changed")
        if judged and not (who and who.strip()):
            raise Error("A judgment needs the name of who judged")
        with self.edit():
            for one in outdated:
                self.records.put_rule(id=one["id"], pinned=one["pinned"])
            if judged:
                self._record_judgment(op, claim, who)
                self._require_seen(claim, seen[1][1])
        places = [one["owner"].removeprefix(TEMPLATE) for one in outdated]
        return {"claim": claim, "renewed_for": list(dict.fromkeys(places)), **self._outcome(claim)}

    def _outcome(self, name):
        return self.states([name])[name]

    def _record_judgment(self, op, claim, who):
        inputs = self.inputs(op)
        states = self._reported_states([r["name"] for r in inputs.values()])
        for row in inputs.values():
            state = states[row["name"]]["state"]
            if state == UNCHOSEN:
                raise Error(f"Cannot judge from {row['name']!r}, which is {state}. "
                            "Choose other evidence or change the decision that chose this step")
            if state not in FINE:
                own = self._own_evidence(claim)
                own = [k for k, entry in self.states(own).items() if k in own and entry["state"] not in FINE]
                why = "".join(
                    f"{name!r} is now evidence for {claim!r}, so this claim cannot excuse its "
                    "inputs any more and it needs a run of its own. " for name in own)
                raise Error(
                    f"Cannot judge from {row['name']!r}, which is {state}. {why}"
                    "Bring it up to date, then judge again"
                )
        used = {port: self._keep(row) for port, row in inputs.items()}
        self.bind(claim, self.record("judgment", used, {"claim": self._keep(self.data(claim))},
                                     {"who": who, "judged": self.judged(claim, inputs)}))

    # Running ----------------------------------------------------------------

    def _keep(self, row):
        """Save a copy of the current bytes and return their digest."""
        if row["path"]:
            known = self._file_digest(row)
            if known is None:
                raise Error(f"No file at {self.root / row['path']}")
            return known if self.blobs.has(known, sure=True) else self.blobs.put_file(self.root / row["path"])
        if row["kind"] != "claim" and (run := self.run_of(row["name"])):
            return run["digest"]
        if not self.blobs.has(row["content"], sure=True):
            raise Error(f"The contents of {row['name']!r} were deleted. Declare it again")
        if row["kind"] == "claim" and row["lean"]:
            return self.blobs.put(f"{self.contents(row)}\n{row['lean']}")
        return row["content"]

    def _reusable(self, recipe, output, wanted, ignored, index):
        """A run of the same recipe with the same inputs, apart from ignored ones."""
        for skip in (frozenset(), ignored) if ignored else (frozenset(),):
            table = index.get((recipe, output, skip))
            if table is None:
                table = index[recipe, output, skip] = {}
                for run in self.records.runs(recipe):
                    if output in run["outputs"]:
                        table[same_inputs(run["inputs"], skip)] = run, run["outputs"][output]
            if found := table.get(same_inputs(wanted, skip)):
                return found
        return None

    def plan(self, *targets, fresh=False, select=None, include_hidden=False):
        """Preview from collected results. Pending work and unknown pools are reported separately."""
        aim = self._work(targets, select, include_hidden)
        plan = self._plan(fresh=fresh, aim=aim)
        return self._about(self._plan_report(plan), aim, plan)

    def _about(self, report, aim, plan):
        """Say how much a condition chose, what stays out of a plan and which hidden results are in it."""
        if aim.chosen:
            report["selected"] = len(aim.names)
        made = [d for op in plan["run"] if op["name"] in self.records.ops for d in op["outputs"].values()]
        return self._mention(report, aim, [d for d in (*made, *plan["reused"]) if self._find(d)])

    def _work(self, targets, select, include_hidden, *, words=None, known_tags=()):
        """What to bring up to date. Without names or a condition only results of commands count."""
        aim = self._aim(targets, select, include_hidden, acting=True, words=words, known_tags=known_tags)
        return self._only(aim, {d for op in self.operations("execute") for d in op["outputs"].values()})

    @staticmethod
    def _only(aim, results):
        if not aim.every:
            return aim
        return aim._replace(**{k: [n for n in getattr(aim, k) if n in results] for k in ("names", "hidden", "needed")})

    def _plan_report(self, plan):
        report = {"run": [op["name"] for op in plan["run"]], "reused": sorted(plan["reused"]),
                  **{key: plan[key] for key in ("undecided", "not_chosen") if plan[key]}}
        if plan["run"]:
            report["work_files"] = {op["name"]: self._layout(op, self.spec_of(op))[0]
                                    for op in plan["run"]}
        progress = self.batches.progress()
        self._observe(report, plan["inspected"], progress=progress)
        # A missing manifest can hide the names too. Otherwise only flag
        # uncertainty in pools that have work in this plan.
        unknown = progress.unreadable.copy()
        pending = {item["batch"] for item in report.get("pending", {}).values()}
        for pool, info in progress.pools.items():
            if pending.isdisjoint(info["batches"]):
                continue
            if host := info.get("remote_host"):
                unknown[pool] = f"Check the local worker on {host}."
            elif info.get("unknown") or any(w["lifetime"] == "unknown" for w in info.get("workers", ())):
                unknown[pool] = "Planning reads pool files only. Check worker status with praxic collect."
        if unknown:
            report["unknown_pools"] = unknown
        return report

    def _conclude(self, aim, report, add=lambda check, lacking: None):
        """Complete the report of ``run`` or ``follow``: did everything asked for end up to date?

        The answer comes from the graph as it is now, so neither can overlook
        what stands in the way, also far above. ``add`` can put failures
        among all that the targets rest on into the report. It also gets the data that is
        not up to date or would have to be made again. Without targets this looks at
        everything except steps that are no longer chosen themselves. Nobody asks for those.
        Then a success only means that nothing is left that could run, because nobody named
        the claims that need a person. A new plan says so, whatever happened before.
        """
        self.records.refresh(now=True)
        links = Links(self)
        names = self._results_and_loose_ends(links) if aim.every else choices.goals(self, self._targets(aim.names), links)
        states = self.states(names, links=links)
        above, dropped = states.keys(), set()
        if aim.every and (asked := [n for n in names if states[n]["state"] != UNCHOSEN]) != names:
            names, above = asked, self._upstream(asked, links)
        for name in links.known:  # inputs first
            if name in above and (states[name]["state"] == UNCHOSEN or any(
                    reason.get("rests_on") in dropped for reason in states[name]["reasons"])):
                dropped.add(name)
        above = sorted(above, key=lambda n: self.records.data[n]["rank"])
        current = all(states[n]["state"] in FINE for n in names)
        gone = self._without_bytes(self._goals_and_steps(aim, links)) if not aim.every else []
        shown = {n: states[n] for n in above}
        check = {"problems": {n: entry for n, entry in shown.items() if entry["state"] not in FINE}}
        # A claim alone cannot give a worker anything to do.
        unresolved = (n for n in check["problems"] if states[n]["state"] != UNCHOSEN)
        work = not current and any((op := links.maker(n)) and op["kind"] == "execute" for n in unresolved)
        plan = self._plan(aim=aim) if gone or work else {"run": [], "reused": {}}
        self._observe(check, shown, links=links, states=shown)
        add(check, {*check["problems"], *gone, *(d for op in plan["run"] for d in op["outputs"].values())})
        if refused := {self.producer(n)["name"]: f"{n} cannot be followed: {links.steps(n)[1]}"
                       for n in above if states[n]["state"] == UNFOLLOWED}:
            report["not_followed"] = refused
        if unwanted := [n for n in names if n in dropped]:
            report["not_chosen"] = unwanted
        if gone:
            report["not_restored"] = gone
        summarize(report)
        asked = set(names)
        done = not (gone or plan["run"] or plan["reused"]) and (current or aim.every)
        if aim.every:
            hide = not aim.include_hidden and any(t["hidden"] for t in self.records.tags.values())
            # Current judgments are no work for a run. Show hidden ones only if they need attention.
            hidden = [n for n in names if self._hiding(n) and (
                states[n]["state"] not in FINE or (links.maker(n) or {}).get("kind") == "execute")] if hide else []
            aim = aim._replace(hidden=hidden)
        elif aim.hidden:
            aim = aim._replace(hidden=[n for n in aim.hidden if self._find(n)])
            current &= all(v["state"] in FINE for v in self.states(aim.hidden).values())
        report.update(succeeded=report["succeeded"] and done, current=current,
                      problems={n: entry for n, entry in check["problems"].items() if n in asked and n not in aim.hidden})
        return self._about(report, aim, {"run": [self.records.ops[n] for n in report["ran"] if n in self.records.ops],
                                         "reused": report["reused"]})

    def _results_and_loose_ends(self, links):
        """All results, and what no step uses. The state of a step tells about the values and claims that it uses."""
        results = self.records.makers
        claims = {claim for name in results for claim in links.claims(name)} if self.records.rules else set()
        return [n for n in self.names() if n in results or not self.records.users.get(n) and n not in claims]

    def _without_bytes(self, names):
        """Those that have a result whose stored copy was deleted."""
        return [n for n in dict.fromkeys(names) if (run := self.run_of(n))
                and self.records.data[n]["kind"] != "claim" and not self.blobs.has(run["digest"])]

    def _goals(self, targets, links=None, asks=None):
        """The named results. For a claim, the results that its evidence consists of.

        ``asks`` collects the decisions behind values that were written in their steps.
        """
        links = links or Links(self)
        goals, seen, todo = [], set(), self._targets(targets)[::-1]
        while todo:
            if (key := todo.pop()) in seen:
                continue
            seen.add(key)
            op = self.producer(key)
            if op and op["kind"] == "execute":
                goals.append(key)
            elif op:
                todo += sorted(links.above(key), key=lambda n: self.data(n)["rank"], reverse=True)
            elif asks is not None and (step := links.step(key)):
                asks[step["chosen"]] = None
        return goals

    def _plan(self, *targets, aim=None, fresh=False, repeated=(), pending=(), failed=(), supplies_needed=()):
        """Find every result that can be reused, and which operations must run now.

        A step runs only once the decision that chose it is settled, so nothing
        is computed that may no longer be wanted. ``undecided`` lists what waits
        for that. Nothing runs that needs ``pending`` operations, nor ``failed``
        ones unless they have a result that still fits. ``repeated`` names those
        that ``fresh`` has already covered.
        """
        aim = aim or self._work(targets, None, False)
        if fresh and aim.every:
            raise Error("Name what to run afresh")
        links = Links(self)
        goals = self._goals_and_steps(aim, links)
        again = {d for d in self._goals(aim.names, links) if self.producer(d)["name"] not in repeated} if fresh else set()
        order = self._order(self._upstream(goals, links), links) if goals else []
        # A waiting operation is held, but a corrected supplier may need a new batch.
        if supplies_needed:
            goals.extend(n for n in order if n in supplies_needed and n not in goals
                         and (op := links.maker(n)) and op["kind"] == "execute")
        index, rerun, gone = {}, {}, {}
        while True:
            settled, found, held = self._settle(order, rerun, index, again, links, pending, failed, gone)
            needed, demanded = self._needed(order, goals, settled, held, gone, links, restore=not aim.every)
            if more := self._lost_bytes(needed, held, gone, failed):
                gone |= more
                rerun = {}
                continue
            # One command makes all outputs of an operation, and all of them
            # will come from the new run. So none counts as settled before it.
            stale = [
                op for op in needed.values()
                if any(settled.get(d) for d in op["outputs"].values())
            ]
            if not stale:
                break
            rerun |= {op["name"]: op for op in stale}
        held = {k: why for k, why in held.items() if self.producer(k)}  # not the values of steps
        commands = {op["name"] for k in order if (op := self.producer(k)) and op["kind"] == "execute"}
        changed = {self.producer(k)["name"] for k in found}
        idle = dict.fromkeys(self.producer(k)["name"] for k in order if k in held)
        undecided = dict.fromkeys(self.producer(k)["name"] for k in order if held.get(k) in ("undecided", "waits"))
        wanted = {
            op["name"]: [p for p, d in op["outputs"].items() if d in demanded]
            for op in needed.values()
        }
        return {
            "run": list(needed.values()),
            "inspected": order,
            "sources": {k: links.digest(k) for k in order if self.records.data[k]["path"]},
            "asked": (aim, dict(fresh=fresh, repeated=set(repeated), pending=set(pending),
                                failed=set(failed), supplies_needed=set(supplies_needed))),
            "revision": self.records.last,
            "state": (self.records.loads, self.records.removals),
            "goals": goals,
            "wanted": wanted,
            "reused": found,
            "available": {k: settled[k] for k in order if settled.get(k)},
            "unchanged": len(commands - changed - needed.keys() - idle.keys()),
            "fresh": {self.producer(k)["name"] for k in again},
            "undecided": list(undecided),
            "not_chosen": [k for k in goals if held.get(k) == "dropped"] if not aim.every else [],
        }

    @staticmethod
    def _lasting(reasons):
        """The most lasting of these reasons to hold something, for whatever needs it."""
        return ("dropped" if "dropped" in reasons else "stuck" if reasons & {"held", "stuck", "unsupported"}
                else "waits" if reasons & {"undecided", "waits"} else None)

    def _lost_bytes(self, needed, held, gone, failed):
        """{data: why} for deleted results that cannot be made again now, although their digests are known."""
        found = {}
        for op in needed.values():  # inputs first
            why = "held" if op["name"] in failed else self._lasting(
                {held.get(d) or gone.get(d) or found.get(d) for d in op["inputs"].values()})
            if why:
                found |= dict.fromkeys(op["outputs"].values(), why)
        return found

    def _settle(self, order, rerun, index, fresh, links, pending, failed, gone):
        """The digest each data will have if it needs no run, and the runs to take it from.

        The third answer names data that cannot be computed now, and why:

        - ``dropped``: its step is no longer chosen, or it needs one that is not
        - ``unsupported``: the decision that chose it was withdrawn, or rests on something withdrawn
        - ``held``: its operation is pending, or failed
        - ``undecided``: the decision that chose it has to be made first
        - ``stuck``, ``waits``: it needs something ``held`` or ``unsupported``, or something ``undecided``

        ``gone`` gives the same reasons for deleted bytes that cannot come back now. They only
        hold up commands that would read them, because the digest is known.
        """
        settled, found, held = {}, {}, {}

        def choice(step):
            """Why this step, or a value written for it, cannot count on its decision."""
            by = step["chosen"]
            steps, unread = links.steps(by)
            if held.get(by) == "dropped":
                return "dropped"
            if links.state(by) in (WITHDRAWN, UNSUPPORTED):
                return "unsupported"
            if by in held or settled[by] is None or settled[by] != links.digest(by) or unread:
                return "undecided"
            return None if step["name"] in steps else "dropped"

        for key in order:
            op = self.producer(key)
            if op is None or op["kind"] != "execute":
                settled[key] = links.digest(key)
                if op is None and (step := links.step(key)) and (why := choice(step)):
                    held[key] = why
                continue
            settled[key] = None
            edges, own, source = links.edges(key), self.own_names(op), op["inputs"]
            why = "held" if op["name"] in pending else None
            if "chosen" in op and not why:
                why = choice(op)
            if why := why or self._lasting({held.get(e.input) for e in edges if not e.ignored}):
                held[key] = why
                continue
            if not (op["name"] in rerun or key in fresh):
                now = {e.port: exact(settled[e.input], own.get(e.port)) for e in edges}
                # What a claim was made for must also stay the same in this run.
                ignored = frozenset(e.port for e in edges if e.ignored and all(
                    settled[source[p]] == links.digest(source[p]) for p in e.given))
                if all(now[p] is not None for p in now.keys() - ignored):
                    recipe, run = self.recipe(op), self.run_of(key)
                    if (
                        run
                        and run["recipe"] == recipe
                        and same_inputs(run["inputs"], ignored) == same_inputs(now, ignored)
                    ):
                        settled[key] = run["digest"]
                    elif hit := self._reusable(recipe, op["port"], now, ignored, index):
                        run, settled[key] = hit
                        found[key] = run["id"], self._excuses(edges, ignored, now, run["inputs"])
            if settled[key] and self.is_decision(key) and not self.blobs.has(settled[key]) and (
                    links.steps(key)[1] or settled[key] != links.digest(key)):
                settled[key] = None  # its steps can only be read from its bytes
                found.pop(key, None)
            if settled[key] is None:
                # A command needs the bytes of all inputs, also of one that does not matter.
                why = "held" if op["name"] in failed else self._lasting(
                    {held.get(s) or gone.get(s) for s in source.values()})
                if why:
                    held[key] = why
        return settled, found, held

    @staticmethod
    def _excuses(edges, ignored, now, used):
        """{input: claim} for each input that a run had different from what the graph asks for."""
        return {e.port: e.follows for e in edges
                if e.port in ignored and now[e.port] != used.get(e.port)}

    def _changed_since(self, plan):
        return (self.records.loads != plan["state"][0] or
                any(self.digest_of(self.records.data[k]) != key for k, key in plan["sources"].items()))

    def _plan_and_reuse(self, aim, *, before=None, request=None, **options):
        """Make a plan and point results at the runs it found, all for one state of the graph.

        A decision that turns out to be known already is followed at once, and
        so are the ones after it, as far as their results are known.
        """
        plan = self._plan(aim=aim, **options)
        checked = None
        if plan["reused"] and plan["run"]:
            checked = self._tasks(plan, dry_run=True)
            if before and checked.tasks:
                before(checked)  # A slow machine must not hold up people editing the graph.

        def work():
            current = self._plan(aim=aim, **options) if self._changed_since(plan) else plan
            if current is not plan and current["reused"] and current["run"]:
                if self._tasks(current, dry_run=True) != checked:
                    raise Outdated
            # A tag may have changed during sizing. Check before binding or following a decision.
            if request and (current["reused"] or current["inspected"]):
                request.check(aim)
            return self._reuse(current, aim, options)

        return self.records.repeat(work, partial(self.records.edit, ask=True, unclaimed=True))

    def _reuse(self, plan, aim, options):
        reused, chosen = {}, {}
        while True:
            for name, (run, because) in plan["reused"].items():
                self.bind(name, run, because)
            reused |= plan["reused"]
            made, refused = choices.follow(self, plan["inspected"])
            if not made:
                break
            chosen |= made
            plan = self._plan(aim=aim, **options)
        earlier = {self.producer(k)["name"] for k in reused.keys() - plan["reused"].keys() if self.producer(k)}
        return {**plan, "reused": reused, "chosen": chosen, "not_followed": refused,
                "unchanged": max(0, plan["unchanged"] - len(earlier))}

    @staticmethod
    def _choices_made(plan):
        """What a report says about the decisions that a plan carried out."""
        return {k: plan[k] for k in ("chosen", "not_followed", "undecided", "not_chosen") if plan[k]}

    def _needed(self, order, goals, settled, held, gone, links, restore):
        """The operations to run, inputs first, and the data they are run for.

        A settled result needs nothing above it, unless its bytes were deleted
        and a command has to read them. With ``restore`` the goals need theirs.
        """
        def lacking(key):
            return settled[key] is None or not self.blobs.has(settled[key], sure=True)

        wanted, needed = {k for k in goals if (lacking(k) if restore else settled[k] is None)}, {}
        for key in reversed(order):
            op = self.producer(key)
            if key not in wanted or op["name"] in needed:
                continue
            if why := held.get(key) or gone.get(key):
                # Go on with what it waits for. Prepare nothing for a step that is not chosen yet.
                sources = {"undecided": [op.get("chosen")], "waits": op["inputs"].values(),
                           "stuck": op["inputs"].values()}.get(why, ())
                for name in sources:
                    if self.producer(name) is None and (step := links.step(name)):
                        name = step["chosen"]
                    if (settled[name] is None or name in gone) and (
                            source := self.producer(name)) and source["kind"] == "execute":
                        wanted.add(name)
                continue
            needed[op["name"]] = op
            for name in op["inputs"].values():
                source = self.producer(name)
                if source and source["kind"] == "execute" and lacking(name):
                    settled[name] = None
                    wanted.add(name)
        place = {}
        for i, key in enumerate(order):
            if op := self.producer(key):
                place.setdefault(op["name"], i)
        return dict(sorted(needed.items(), key=lambda item: place[item[0]])), wanted

    def _new_work(self, aim, known, *, plan=None, told=lambda plan: None, fits=None, spoilt=None,
                  failed=(), pending=(), **options):
        """A plan and its commands, without work that is ``known`` to be under way or to fail under another name.

        ``told`` hears of every plan that was carried out on the way. With
        ``spoilt``, a step that cannot be prepared, or for which ``fits``
        raises an error, does not hold up the others. It gets the name and the reason.
        """
        failed, waits, fails = set(failed), {}, {}
        excluded = set(failed)
        while True:
            if plan is None:
                plan = self._plan_and_reuse(aim, failed=failed | fails.keys(),
                                            pending={*pending, *waits}, **options)
                told(plan)
            try:
                commands = self._tasks(plan)
                more = known.among(commands.tasks, commands.twins)
                for task in commands.tasks if fits and not any(more) else ():
                    with _preparing({"name": task.get("sized_by", task["name"])}):
                        fits(task)
            except _Unprepared as exc:
                if not spoilt:
                    raise
                spoilt(exc.operation, str(exc))
                failed.add(exc.operation)
            else:
                if not any(more):
                    return _Work(plan, commands, waits, fails)
                waits |= more[0]
                fails |= more[1]
            if excluded == (excluded := failed | waits.keys() | fails.keys()):
                # Another round would exclude exactly the same work.
                raise Error(f"Cannot plan around {', '.join(sorted(excluded))}. This is a bug in Praxic")
            plan = None

    def _under_way(self, known):
        """A follower waits for equivalent work even when someone else named it differently."""
        for name, task, results in self.batches.under_way():
            known.hold(name, task, results)

    def _known_failures(self, names=None):
        """Index the last attempt of every participating step by what actually ran."""
        known, latest, links = Known(), self.batches.state.failures(), Links(self)
        for name, entry in latest.items():
            if names is not None and name not in names:
                continue
            op = self.records.ops.get(name)
            if not op or op["kind"] != "execute":
                continue
            if "operation" in entry:
                if entry["operation"] != self.records.op_ids[name]:
                    continue  # removed and declared again
                recipe, requests = entry["recipe"], [entry["resources"]]
            else:
                # Earlier batches identified the step only by a digest of its declaration.
                # A blocked descendant with missing inputs shared no attempt.
                if None in entry["inputs"].values() or not self._last_failure(
                        op, entry, links, bindings=entry.get("bindings")):
                    continue
                recipe, requests = self.recipe(op), entry.get("requests") or [self._resources(op)]

            # Credit the original command while it still has this failure. Older records
            # of a shared step have neither the error nor the inputs the command received.
            cause = entry.get("blocked_by", name)
            root = latest.get(cause, {})
            if (root.get("batch") != entry["batch"] or "error" not in root or cause not in self.records.ops
                    or "operation" in root and root["operation"] != self.records.op_ids[cause]):
                if "error" not in entry:
                    continue
                cause = name
            actual = entry.get("ran", latest[cause]["inputs"])
            for request in requests:
                known.fail(cause, recipe, request, actual)
        return known

    def _tasks(self, plan, *, dry_run=False, checking=False):
        """Turn operations into commands on stored copies and on each other's outputs.

        Operations that another batch works on stay there. ``Batches.join`` checks
        that it does what this plan needs, and lets the commands wait for it.
        """
        running = {op["name"] for op in plan["run"]}
        held = self.batches.holding(self.records.ops)
        tasks, reuse, same, asked, repeated, makes, needs, awaits = [], {}, {}, {}, {}, {}, {}, {}
        again = dict.fromkeys(plan["fresh"], "itself")  # what is repeated, and what gets new inputs from that
        twins, twins_of, links = Twins(), {}, Links(self)
        for op in plan["run"]:
            with _preparing(op):
                spec, own = self.spec_of(op), self.own_names(op)
                names, files = self._layout(op, spec)
                stage, values, counted, fixed = {}, {}, {}, {}
                wanted = plan["wanted"][op["name"]]
                outs = [d for p, d in op["outputs"].items() if p in wanted]
                making = {p for p, k in op["inputs"].items() if (maker := links.maker(k)) and maker["name"] in running}
                # What a claim was made for must not change during this run.
                ignored = set.intersection(*(
                    {e.port for e in links.edges(k) if e.ignored and not making & set(e.given)} for k in outs))
                makers = {}
                for port, row in self.inputs(op).items():
                    source = links.maker(row["name"])
                    if source and source["name"] in running:
                        maker = source["name"]
                        makers[port] = maker, source["port"], again.get(maker)
                        if maker in held:
                            ref = {"task": supplies.wait(row["name"])}
                            awaits[ref["task"]] = makers[port]
                        else:
                            ref = {"task": same[maker]["of"] if maker in same else maker, "output": source["port"]}
                    else:
                        # The plan already knows digests, including those of
                        # reused results that a dry run must not bind or copy.
                        key = plan["available"].get(row["name"]) if dry_run else self._keep(row)
                        if key is None:
                            raise Error(f"Missing input {row['name']!r}")
                        ref = {"blob": key}
                        fixed[port] = exact(ref["blob"], own.get(port))
                        if source and source["name"] in held and op["name"] not in held:
                            repeated[row["name"]] = held[source["name"]][1]
                    if port in files:
                        stage[files[port]] = ref
                    elif spec["inputs"].get(port) == "value":
                        values[port] = {**ref, "name": row["name"]}
                    counted[port] = {**ref, "name": own.get(port)}
                recipe, needs[op["name"]] = self.recipe(op), {maker for maker, _, _ in makers.values()}
                if needs[op["name"]] & again.keys():
                    again.setdefault(op["name"], "inputs")
                if op["name"] in held:
                    asked[op["name"]] = {"recipe": recipe, "inputs": counted, "ignored": sorted(ignored),
                                         "wanted": wanted, "fresh": op["name"] in plan["fresh"],
                                         "data": op["inputs"], "makers": makers, "batch": held[op["name"]][1],
                                         "sources": {k: links.maker(k) and links.maker(k)["name"] for k in op["inputs"].values()}}
                    continue
                makes.update(dict.fromkeys(op["outputs"].values(), op["name"]))
                attempt = {"operation": self.records.op_ids[op["name"]],
                           "results": {d: p for p, d in op["outputs"].items()}, "sources": op["inputs"],
                           "declaration": self._attempt_basis(op, self._bindings(op)),
                           "recipe": recipe, "resources": self._resources(op)}
                if op["name"] not in plan["fresh"] and (twin := twins.find(recipe, counted, frozenset(ignored))):
                    same[op["name"]] = {"of": twin, "wanted": wanted, "inputs": counted,
                                        **attempt, "ignored": sorted(ignored), "fresh": False}
                    twins_of.setdefault(twin, []).append(same[op["name"]] | {"name": op["name"]})
                    continue
                twins.add(op["name"], recipe, counted)
                program = engine.fill(spec["argv"][0], names)
                if program not in stage:
                    program = self._program(op, program)
                tasks.append({
                    "name": op["name"], "program": program, "argv": spec["argv"],
                    **attempt,
                    "names": names, "values": values, "stage": stage,
                    "outputs": spec["outputs"], "inputs": counted, "ignored": sorted(ignored),
                    "wanted": wanted, "fresh": op["name"] in plan["fresh"],
                    "env": spec.get("env", {}),
                })
                if (not dry_run or checking) and fixed.keys() != counted.keys():
                    # The bytes of some inputs appear only during the run. Take along
                    # earlier results that would fit, so unchanged bytes stop the rerun.
                    for run in self.records.runs(recipe):
                        used, made = run["inputs"], run["outputs"]
                        if (
                            used.keys() == counted.keys()
                            and made.keys() == spec["outputs"].keys()
                            and all(used[p] == k for p, k in fixed.items() if p not in ignored)
                            and all(self.blobs.has(key, sure=True) for key in made.values())
                        ):
                            key = engine.reuse_key(recipe, used, ignored)
                            reuse[key] = {"run": run["id"], "outputs": made}
        for task in tasks:
            share(task, twins_of.get(task["name"], ()))
        # Keep reuse and import decisions independent of dispatch order.
        # Ties go to the first requested target, including its prerequisites.
        priority = {}
        for rank, result in enumerate(plan["goals"]):
            name = self.records.makers[result][0]
            priority.setdefault(same[name]["of"] if name in same else name, rank)
        for task in reversed(tasks):
            rank = priority.setdefault(task["name"], len(plan["goals"]))
            for parent in engine._parents(task):
                priority[parent] = min(rank, priority.get(parent, rank))
        tasks.sort(key=lambda t: priority[t["name"]])
        order = [op["name"] for op in plan["run"] if op["name"] not in asked]
        makes = {data: same[name]["of"] if name in same else name for data, name in makes.items()}
        return Commands(order, tasks, reuse, same, asked, needs=needs, awaits=awaits, repeated=repeated, makes=makes)

    def _commands(self, plan, targets):
        return self.batches.join(self._tasks(plan), named=bool(targets))

    def _present(self, names):
        """{data: (digest, operation, port)} as declared now. The digest is None if there is no fitting result."""
        rows = {n: self.records.data[n] for n in names if n in self.records.data}
        makers = {n: op for n in rows if (op := self.producer(n)) and op["kind"] == "execute"}
        found, ready = {}, []
        if makers:
            plan = self._plan(aim=Aim(list(makers)))
            running = {op["name"] for op in plan["run"]}
            ready = [n for n, op in makers.items() if op["name"] not in running and plan["available"].get(n)]
            if ready and plan["reused"]:
                self._plan_and_reuse(Aim(ready))
        for name, row in rows.items():
            if op := makers.get(name):
                found[name] = plan["available"][name] if name in ready else None, op["name"], op["port"]
            else:
                try:
                    found[name] = self._keep(row), None, None
                except Error:
                    continue  # no file or contents now
        return found

    @staticmethod
    def _say_waits(report, commands):
        """Say what the new work waits for and what stays with other batches."""
        if commands.awaits:
            report.setdefault("awaits", {}).update({at["operation"]: at["batch"] for at in commands.awaits.values()})
        if commands.elsewhere:
            report["elsewhere"] = commands.elsewhere
        if commands.repeated:
            report.setdefault("warnings", []).extend(
                f"Using the present result {name}, which batch {batch} is computing again. If that gives another "
                "value, what was made from this one is out of date" for name, batch in commands.repeated.items())

    def _pass_on(self, report, batch, commands):
        """Tell the work that waits elsewhere about a new batch, and say what will use it."""
        self.batches.redirect(self._present)
        fed = self.batches.fed(batch, commands)
        if feeds := [name for name in commands.elsewhere if fed.get(name)]:
            report["feeds"] = feeds
        # A worker gave up as we looked, or we cannot see what it wrote.
        if missed := [name for name in fed if not fed[name]]:
            report["unreached"] = missed
            where = sorted({batch for _, batch in self.batches.holding(missed).values()})
            report.setdefault("warnings", []).append(
                f"{', '.join(missed)} needs this new work but will not use it as things are. Collect batch "
                f"{', '.join(where)} to see why, then submit it again")
        if early := self.batches.early(batch):
            report.setdefault("warnings", []).append(
                f"The jobs of {', '.join(early)} were held back for earlier work, not for this. If they start first, "
                "they wait within their time limit. To avoid that, cancel them and submit their work again")

    def _resources(self, op):
        return {key: self._amount(op, amount) if isinstance(amount, str) else amount
                for key, amount in {**_RESOURCES, **self.spec_of(op)["resources"]}.items()}

    def _amount(self, op, port):
        """A resource whose amount is one of the inputs."""
        key = next(k for k, v in self.spec_of(op)["resources"].items() if v == port)
        return self._read_amount(key, self.inputs(op)[port])

    def _read_amount(self, key, row):
        """The one place where Praxic has to understand a value."""
        text = argument(self.read(row["name"]), row["name"])
        try:
            amount = json.loads(text)
        except ValueError:
            amount = text
        _check_amount(key, amount)
        return amount

    @staticmethod
    def _program(op, name):
        if "/" in name and not name.startswith("/"):
            raise Error(f"{op['name']!r} runs {name!r}. Declare the program as an input, like {{program}}")
        path = shutil.which(name)
        if path is None:
            raise Error(f"{op['name']!r} runs {name!r}, which is not installed")
        return path

    def run(self, *targets, fresh=False, cores=None, memory=None, idle_seconds=0, select=None, include_hidden=False,
            _announce=None):
        """Bring results up to date on this machine. Runs only what is needed.

        ``fresh`` runs the operations behind the named targets even if an
        earlier result fits. Use it to test whether a result repeats. Naming a
        result also brings back its bytes if they were deleted.

        ``ran`` lists operations and ``reused`` lists results. ``unchanged``
        counts the operations that already had what the graph asks for.
        ``succeeded`` means that nothing failed and everything you named is up
        to date, also claims, which may need your review. Without names it means that
        everything that can run is done, and ``problems`` lists what is not up to date.
        """
        _check_idle(idle_seconds)
        engine.check_launcher(cores, memory)
        report = _Rounds(self, targets, select, include_hidden)
        if warnings := self._look_first(lambda: self._settle_batches(report.aim())):
            report.report["warnings"] = warnings
        while True:
            def prepare():
                aim = report.aim()
                options = dict(fresh=fresh, repeated=report.tried, failed=report.lost, request=report)
                plan = self._plan_and_reuse(aim, **options)
                report.remember(plan)
                self._restore_inputs(aim)
                work = self._new_work(aim, self._known_failures(report.lost), plan=plan, told=report.remember, **options)
                plan = work.plan
                # A failed reservation can leave real bindings, but no waits or blocked commands.
                details = {}
                if plan["run"]:
                    # Waiting for additions would only delay the steps that a decision asks for.
                    decides = plan["undecided"] or any(self.spec_of(op).get("chooses") for op in plan["run"])
                    commands = self.batches.join(work.commands, named=bool(targets))
                    self._say_waits(details, commands)
                    batch = self._new_pool(plan, commands, None, report=details,
                                           idle_seconds=0 if decides else idle_seconds)
                    if decides and idle_seconds:
                        report.warn("Did not wait idle_seconds in a round with a decision, because its steps "
                                    "come next. Add work once praxic run is in its last round")
                else:
                    self.records.refresh(now=True)
                    self._check_plan(plan)
                    batch = None
                return work, batch, details

            with self.batches.starting():
                work, batch, details = self._look_first(prepare)
                report.reserved(work.fails, details)
                plan = work.plan
                aim, _ = plan["asked"]
                if not batch:
                    break
                try:
                    start = time.monotonic()
                    self.batches.local_started = True
                    engine.work(batch, cores=cores, memory=memory, announce=_announce)
                    seconds = round(time.monotonic() - start, 3)
                    at_once = _most_at_once(engine.results(batch).values())
                finally:
                    with self._batch_lock(wait=True):
                        part = self.batches.finish_local(batch, self._import)
            report.batch(part, seconds, at_once)
            if part.get("cancelled") or not (plan["undecided"] or part.get("chosen")):
                break
        self.records.refresh(now=True)
        result = self._conclude(aim, report.report)
        for part in report.parts:
            if "archive" in part:
                self.batches.deliver_report(part["pool"], part)
        self.batches.hand_over()
        return result

    @block
    def _batch_lock(self, *, wait=False, only=None, confirmed=False, look=False):
        """Change batches and stored copies. ``look`` finds out if there is anything to change."""
        if self.read_only:
            raise Error("This study was opened read-only")
        if self.records.db.in_transaction:
            raise Error("Change batches and stored files outside study.edit(). Only graph edits roll back")
        if look:
            with self.batches.looking():
                yield
                if not self.batches.passed_on:
                    self.batches.redirect(self._present)
            return
        with self.batches.delivering(), self.batches.lock(wait=wait, only=only, confirmed=confirmed):
            self.records.refresh(now=True)
            # Another host may still work after a confirmation. Then only say what is gone.
            present = (lambda names: {}) if confirmed else self._present
            try:
                yield
            except Error:
                # A correction counts for work that waits, even if this step itself is refused.
                self.batches.redirect(present)
                raise
            if not self.batches.passed_on:
                self.batches.redirect(present)

    def _look_first(self, work):
        """Do this without a claim if it needs none. Otherwise do it again with one.

        So a call that is refused, or that finds nothing to change, leaves nothing behind.
        """
        look = True
        for _ in range(ATTEMPTS):
            self.batches.forget_delivery()
            before = self.records.last
            try:
                with self._batch_lock(look=look):
                    before = self.records.last
                    result = work()
            except Outdated:
                self.batches.abandon_attempt()
                continue
            except Unclear:
                self.batches.hand_over()
                raise  # Doing it again could hide that this may have been saved.
            except Exception as exc:
                # A look can see half a pool change. Wait for the claim and try again.
                if not look:
                    raise
                if not (isinstance(exc, (NeedsClaim, OSError)) or self.records.last != before
                        or self.records.overtaken() or self.batches.state.claim()):
                    self.batches.hand_over()
                    raise
                self.batches.abandon_attempt()
                look = False
            else:
                if look:
                    self.batches.hand_over()
                return result
        raise Error("The study or its inputs kept changing while preparing work. "
                    "Try again when the inputs are stable, or request fewer results at once")

    def _restore_inputs(self, aim):
        """Copy files and values again whose stored copy was deleted.

        This needs no claim. Results count on these copies, so nobody deletes them now.
        """
        for key in self._goals_and_steps(aim) if not aim.every else ():
            run, inputs = self.run_of(key), self.inputs(self.producer(key))
            for port, row in inputs.items():
                if run and not self.producer(row["name"]):
                    used, _ = split(run["inputs"].get(port))
                    if used and not self.blobs.has(used, sure=True) and self.digest_of(row) == used:
                        self._keep(row)

    def _batch(self, plan, targets=(), report=None, *, partition=None, **options):
        """A new pool that this process owns."""
        report = {} if report is None else report
        commands = self._commands(plan, targets)
        self._say_waits(report, commands)
        with self.batches.starting():
            return self._new_pool(plan, commands, partition, report=report, **options)

    def _check_plan(self, plan, commands=None, dependency=None):
        """Under the change that reserves work, compare what matters to this particular request."""
        if self.records.removals != plan["state"][1]:
            raise Outdated
        aim, options = plan["asked"]
        if request := plan.get("request"):
            request.check(aim)
        if self._changed_since(plan) or self.records.last != plan["revision"]:
            now = self._plan(aim=aim, **options)
            # Reuse was bound already. A new binding or decision needs another change.
            if now["reused"] or any(now[k] != plan[k] for k in (
                    "goals", "available", "wanted", "fresh", "undecided", "not_chosen", "run")):
                raise Outdated
            if commands is not None:
                try:
                    current = self._tasks(now, dry_run=True, checking=True)
                except _Unprepared as exc:
                    # On the next pass a follower can set this one step aside and run the rest.
                    raise Outdated from exc
                if commands.asked:
                    current = self.batches.join(current, named=False)
                if commands != current:
                    raise Outdated
                if plan.get("following"):
                    known = Known()
                    self._under_way(known)
                    if any(known.among(current.tasks, current.twins)):
                        raise Outdated
        # A supplier can gain or lose tickets without changing the graph.
        if dependency:
            batch, ref, expected = dependency
            if self.batches.start_after(batch, commands, ref) != expected:
                raise Outdated

    def _new_pool(self, plan, commands, partition, *, report=None, follower=None, submitter=None, dependency=None, **options):
        self.batches.wait_for_others()
        if self.records.only_look and self.batches._waiting():
            raise NeedsClaim
        self.records.require_current()
        folder = options.pop("folder", None) or self.batches.new_pool()
        self.batches.require_startable(folder.name, commands)
        batch = self._write_batch(commands, partition, folder=folder, on_created=self.batches.created, **options)
        manifest = engine.load(batch)
        submitted = {}
        if "capacities" in manifest:
            submitted = dict(jobs=[], submitter=submitter, cluster=slurm.cluster() if manifest["slurm_steps"] else None)
        self.batches.register(batch, commands.order, partial(self._check_plan, plan, commands, dependency),
                              owner=manifest.get("owner"), machine=manifest.get("machine"),
                              follower=follower, **submitted)
        self._pass_on(report if report is not None else {}, batch.name, commands)
        return batch

    def _write_batch(self, commands, partition, **options):
        self.digests.save()
        return engine.create(
            self.home, commands.tasks, commands.reuse, history_limit=history.limit(self.records),
            twins=commands.twins, order=commands.order,
            awaits=commands.awaits, path=os.environ.get("PATH", os.defpath), partition=partition, **options,
        )

    def _settle_batches(self, aim):
        operations = None
        if not aim.every:
            operations = {op["name"] for key in self._upstream(self._goals_and_steps(aim))
                          if (op := self.producer(key))}
        return self.batches.settle(self._import, operations)

    def submit(self, *targets, machine="slurm", workers=None, fresh=False, idle_seconds=0, dry_run=False, select=None,
               include_hidden=False, **allocation):
        """Submit to a machine (default Slurm). The project must be on a filesystem the nodes share.

        Each job is a worker that takes operations until none are left. Call
        ``collect`` for the results. Pass job options directly for automatic
        sizing or give explicit sizes, e.g. workers=[dict(cores=4), dict(gpus=1)].
        Preview requests from collected results with dry_run=True.
        """
        _check_idle(idle_seconds)
        adapter, ref = machines.load(machine)
        profiles = submission.profiles(adapter, workers, **allocation)
        partition = self._partitions(profiles, workers is None)
        if dry_run:
            aim = self._work(targets, select, include_hidden)
            plan = self._plan(fresh=fresh, aim=aim)
            report = {"dry_run": True, "machine": ref, **self._plan_report(plan), "requests": [],
                      "basis": "Collected results only. Actual submission collects first and may skip or refuse work."}
            self._warn_gpu_reuse(report, partition, ref, (k for k in plan["goals"] if k in plan["available"]),
                                 preview=plan["reused"])
            if plan["run"]:
                commands = self._tasks(plan, dry_run=True)
                report["run"] = commands.order
                if commands.order:
                    report["work_files"] = {k: v for k, v in report["work_files"].items() if k not in commands.asked}
                else:
                    del report["work_files"]
                try:
                    commands = self.batches.join(commands, named=bool(targets))
                except Error as exc:
                    report["elsewhere"] = {name: task["batch"] for name, task in commands.asked.items()}
                    report.setdefault("warnings", []).append(f"Cannot preview this before collection. {exc}")
                    return self._about(report, aim, plan)
                self._say_waits(report, commands)
                batch = self.home / "batches" / "<POOL>"
                _, condition = self._start_after(batch, commands, profiles, ref, adapter)
                try:
                    self.batches.require_startable(batch.name, commands)
                except Error as exc:
                    report.setdefault("warnings", []).append(f"This would be refused as things are. {exc}")
                report["requests"], _ = submission.requests(
                    adapter, batch, commands.tasks, profiles=profiles, automatic=workers is None,
                    after=condition)
            return self._about(report, aim, plan)

        request = _Request(self, targets, select, include_hidden)
        warnings = self._look_first(lambda: self._settle_batches(request.aim()))

        def prepare(size):
            aim = request.aim()
            plan = self._plan_and_reuse(aim, fresh=fresh, before=lambda commands: size(commands.tasks), request=request)
            request.remember(plan)
            return {**plan, **request.report, "warnings": warnings, "aim": aim, "named": bool(targets)}

        return self._launch(prepare, profiles, adapter, ref, automatic=workers is None, idle_seconds=idle_seconds)

    @staticmethod
    def _partitions(profiles, automatic):
        """Where GPU work goes, if the request says so."""
        gpu = [p for p in profiles if automatic or p.get("gpus")]
        return sorted({name for p in gpu for name in p["partition"].split(",")}) if all(
            p.get("partition") for p in gpu) else []

    def _launch(self, prepare, profiles, adapter, ref, *, automatic, idle_seconds, follower=None):
        """Reserve the planned work and release any claim before submitting it."""
        partition = self._partitions(profiles, automatic)
        process, done = submitter(self.home)

        def start():
            # A request names the pool and its launch script. Neither belongs to the next attempt.
            batch, sized = None, {}

            def folder():
                nonlocal batch
                if batch is None:
                    batch = self.batches.new_pool()
                return batch

            def size(tasks, condition=None):
                return submission.requests(adapter, folder(), tasks, profiles=profiles, automatic=automatic,
                                           after=condition, prepared=sized)

            if (plan := prepare(size)) is None:
                return None
            report = {"batch": None, "pool": None, "reused": sorted(plan["reused"]), "jobs": [],
                      "unchanged": plan["unchanged"], **self._choices_made(plan),
                      **({"warnings": plan["warnings"]} if plan.get("warnings") else {})}
            self._warn_gpu_reuse(report, partition, ref, (k for k in plan["goals"] if k in plan["available"]))
            if "aim" in plan:
                self._about(report, plan["aim"], plan)
            if not plan["run"]:
                self.records.refresh(now=True)
                self._check_plan(plan)
                return report, None, None, None
            commands = plan.get("commands") or self._commands(plan, plan["named"])
            self._say_waits(report, commands)
            batch = folder()
            after, condition = self._start_after(batch, commands, profiles, ref, adapter)
            slots, capacities = size(commands.tasks, condition)
            dependency = (batch, ref, (after, condition)) if condition else None
            self._new_pool(plan, commands, partition, report=report, idle_seconds=idle_seconds,
                           folder=batch, capacities=capacities, after=after, submitter=process, dependency=dependency,
                           machine=ref, slurm_steps=adapter.slurm_steps, follower=follower)
            return report, batch, commands, slots

        try:
            with self.batches.starting():
                if follower is None:
                    prepared = self._look_first(start)
                else:
                    # A follower also collects and extends existing pools. Do that once per look.
                    with self._batch_lock():
                        prepared = start()
                if not prepared:
                    return None
                report, batch, commands, slots = prepared
                if batch is None:
                    return report
                ids = self.batches.submit(batch, slots, done, self._import, adapter, ref)
        finally:
            done()
        return {**report, "batch": batch.name, "pool": batch.name,
                "machine": ref, "operations": commands.order, "jobs": ids}

    def _start_after(self, batch, commands, profiles, ref, adapter):
        """What holds back the jobs of a new pool. Your own --dependency wins."""
        if not adapter.slurm_dependencies or slurm.conditional(profiles):
            return {}, None
        return self.batches.start_after(batch, commands, ref)

    def follow(self, *targets, machine="slurm", workers=None, every=30, idle_seconds=120, select=None,
               include_hidden=False, _tell=None, **allocation):
        """Run on a machine until no decision asks for more. Takes the job options of ``submit``.

        It looks at the jobs every ``every`` seconds, imports results, declares
        the steps that decisions choose and gives them to its own running jobs,
        or to a new job if none fits. The jobs wait ``idle_seconds`` for the next
        steps. Keep it alive where you can reach the jobs and the study. If it dies,
        the jobs finish the work they have, and the same call continues.

        ``succeeded`` means the same as for ``run``. An
        operation that failed is not tried again until something about it changes
        or you ``submit`` it. One that was running when its job ended is, up to three
        times by one process. If nobody can tell for ten minutes whether a job still
        works, this returns and ``stopped`` says what to check.
        """
        _check_idle(idle_seconds)
        if isinstance(every, bool) or not isinstance(every, (int, float)) or not 0 < every <= _LONGEST:
            raise Error(f"every must be a positive number of seconds, at most {_LONGEST}")
        adapter, ref = machines.load(machine)
        profiles = submission.profiles(adapter, workers, **allocation)
        aim = self._work(targets, select, include_hidden)
        self.batches.check_format()
        return unattended.Follower(self, aim, profiles, workers is None, idle_seconds, _tell, adapter, ref).run(every)

    def _goals_and_steps(self, aim, links=None):
        """What was asked for, with the steps chosen for it so far."""
        if aim.every:
            hide = not aim.include_hidden and any(t["hidden"] for t in self.records.tags.values())
            return [d for op in self.operations("execute") for d in op["outputs"].values()
                    if not hide or not self._hiding(d)]
        links, asks = links or Links(self), {}
        goals = choices.goals(self, self._goals(aim.names, links, asks), links)
        return list(dict.fromkeys([*goals, *asks]))

    def close_pool(self, pool):
        """End idle waiting and additions. Workers finish accepted batches."""
        return self._look_first(lambda: self.batches.close_pool(pool))

    def add(self, pool, *targets, fresh=False, select=None, include_hidden=False):
        """Plan another batch for an existing allocation. Never submits a job."""
        if not targets and select is None:
            raise Error("Name the results to add")
        request = _Request(self, targets, select, include_hidden)
        return self._look_first(lambda: self._add(pool, request, fresh))

    def _add(self, pool, request, fresh):
        root, parts, capacity = self.batches.open_pool(pool)
        report, plan, commands = self._plan_addition(root, capacity, parts[root], request, fresh)
        request.remember(plan)
        report = {"pool": root.name, "batch": None, "operations": report["operations"],
                  **request.report, **self._choices_made(plan), **report}
        self._about(report, plan["asked"][0], {**plan, **request.report})
        if commands is None:
            self.records.refresh(now=True)
            self._check_plan(plan)
            return report
        batch = self._extend(root, parts, plan, commands, report)
        return {**report, "batch": batch, "state": "added"}

    @change
    def _plan_addition(self, root, capacity, manifest, request, fresh):
        pool, partition, machine = root.name, manifest.get("partition"), manifest.get("machine")
        aim = request.aim()
        plan = self._plan_and_reuse(aim, fresh=fresh, request=request)
        commands = self._tasks(plan)
        report = {"operations": commands.order}
        self._warn_gpu_reuse(report, partition, machine, (k for k in plan["goals"] if k in plan["available"]))
        requested = [name for k in plan["goals"] if (name := self.producer(k)["name"]) in commands.asked]
        if not commands.order and requested:
            if queued := self.batches.queued_in(root, commands, requested):
                return {**report, "operations": sorted(commands.asked), "batch": queued, "state": "already queued"}, plan, None
        commands = self.batches.join(commands, named=bool(request.targets))
        self._restore_inputs(aim)
        if not commands.order:
            return {**report, "state": "not queued" if plan["not_chosen"] or plan["not_followed"] else "current"}, plan, None
        engine.check_fit(commands.tasks, capacity)
        self.batches.require_startable(pool, commands)
        self._say_waits(report, commands)
        return report, plan, commands

    def _extend(self, root, parts, plan, commands, report):
        partition, machine = parts[root].get("partition"), parts[root].get("machine")
        self.batches.check_retries(set(commands.order))
        number = parts.next_slot
        attempt = secrets.token_hex(4)
        folder = engine.addition(root, number, attempt)
        self.batches.still_ours()
        self._write_batch(commands, partition, folder=folder, addition=True, machine=machine, attempt=attempt)
        self.batches.add(root, folder, number, commands.order, attempt, partial(self._check_plan, plan, commands))
        self._pass_on(report, folder.name, commands)
        return folder.name

    def _warn_gpu_reuse(self, report, partition, machine, names, *, preview=None):
        """A queue choice cannot tell us whether two measurements are comparable."""
        if not partition and not machine:
            return
        if isinstance(partition, str):
            partition = [partition]
        other = {}
        for name in names:
            # Preview has not bound the runs it found to their new names.
            run = self.records.run(preview[name][0]) if preview and name in preview else self.run_of(name)
            if run and run["facts"].get("gpus"):
                where = run["facts"].get("partition")
                origin = run["facts"].get("machine")
                # A local run inside Slurm may have a partition but no submitted pool.
                source = origin["name"] if origin else "slurm" if where else "local"
                across = machine and source != machine["name"]
                if across or (partition and where not in partition):
                    label = f"partition {where or 'unknown'}" + (f" on {source}" if across else "")
                    other.setdefault(label, []).append(name)
        if other:
            requested = ", ".join(partition or ())
            if machine:
                requested = f"{requested} on {machine['name']}" if requested else machine["name"]
            report.setdefault("warnings", []).extend(
                f"Using GPU results from {where} for {', '.join(outputs)}. "
                f"Requesting {requested} only places new work. For timings, declare the GPU "
                "model, slice and repeat as inputs or submit a named result with --fresh."
                for where, outputs in other.items()
            )

    def collect(self, batch=None, *, confirm_ended=False, set_aside=False):
        """Import active batches or read a named report. For a pool, ``succeeded``
        requires the workers to have ended and all work, including additions, to have succeeded.
        ``confirm_ended`` says that you verified a pool's workers stopped. ``set_aside`` says
        the same of a pool that cannot be collected, and moves its files away.
        """
        if not (confirm_ended or set_aside):
            return self._look_first(lambda: self.batches.collect(self._import, batch))
        self.batches.check_name(batch)
        with self._batch_lock(only=batch, confirmed=True):
            return self.batches.collect(self._import, batch, confirm_ended=confirm_ended, set_aside=set_aside)

    def cancel(self, batch):
        """Stop a pool. This works even if Praxic cannot tell what its workers are doing."""
        return self._look_first(lambda: self.batches.cancel(batch))

    @change
    def _import(self, batch, manifest, results):
        """Bind the results of one batch. The graph's half of collection, safe to repeat."""
        report = {"ran": [], "reused": [], "failed": {}, "blocked": [], "unfinished": []}
        runs = {}
        for wait in manifest["awaits"]:
            made = results.get(wait, {})
            # That batch was perhaps not asked for all outputs that were used here.
            if made.get("status") == "supplied" and "batch" in made:
                run = made.get("run") or self.records.run_named(f"{made['batch']}/{made['task']}")
                if run:
                    self._bind_all(made["operation"], run, {made["output"]: made["digest"]})
        # Inputs first, or a new result would be compared with an input that is still the old one.
        for name in manifest["order"]:
            if twin := manifest["twins"].get(name):
                if twin["of"] in runs:
                    run, made = runs[twin["of"]]
                    report["reused"] += self._bind_all(name, run, made, twin["wanted"])
                else:
                    kind = "blocked" if twin["of"] in results else "unfinished"
                    report[kind].append(name)
                continue
            task, result = manifest["tasks"][name], results.get(name)
            if result is None:
                report["unfinished"].append(name)
            elif result["status"] == "blocked":
                report["blocked"].append(name)
            elif result["status"] == "failed":
                if "facts" in result:
                    report.setdefault("executions", {})[name] = {
                        k: v for k, v in result["facts"].items() if k != "log_file"
                    }
                report["failed"][name] = {k: result[k] for k in ("error", "log") if result.get(k)}
                report.setdefault("work_files", {})[name] = task["names"]
            else:
                made, asked = result["outputs"], None
                if result["status"] == "reused":
                    run, asked = result["run"], task["wanted"]
                else:
                    run = self.record(
                        task["recipe"], result["inputs"], result["outputs"], result["facts"],
                        origin=f"{batch.name}/{name}", finished=result["finished"],
                    )
                bound = self._bind_all(name, run, made, asked)
                if result["status"] == "ran":
                    report["ran"].append(name)
                elif bound:
                    report["reused"] += bound
                runs[name] = run, result["outputs"]
        self._warn_gpu_reuse(report, manifest.get("partition"), manifest.get("machine"), report["reused"])
        made = [d for name in manifest["order"] if name in self.records.ops
                and (name in runs or name in manifest["twins"]) for d in self.records.ops[name]["outputs"].values()]
        for key, found in zip(("chosen", "not_followed"), choices.follow(self, made)):
            if found:
                report[key] = found
        return report

    def _bind_all(self, name, run, made, asked=None):
        """Point results at a run, unless they already have one that fits better.

        Returns the names pointing there, including ones bound by an earlier poll.
        If the run belongs to something else, outputs that were not ``asked`` for only get it if it fits.
        The operation may have been changed or removed since the batch started.
        """
        op = self.records.ops.get(name)
        if op is None or op["kind"] != "execute":
            return []
        bound, links, own, new = [], Links(self), self.own_names(op), self.records.run(run)
        if new is None:
            return []  # it would have been reused, but someone cleaned it away meanwhile
        for port, out in op["outputs"].items():
            old = self.run_of(out)
            if port not in made or (
                    asked is not None and port not in asked and self.differences(out, op, new, links)):
                continue
            if old and old["id"] == run:
                bound.append(out)
                continue
            # Repeated polls of the same origin return its original run ID.
            # When both fit equally well, keep the later recorded result.
            if old:
                new_fits = not self.differences(out, op, new, links)
                old_fits = not self.differences(out, op, old, links)
                if (old_fits, old["id"]) > (new_fits, run):
                    continue
            edges = links.edges(out)
            now = {e.port: exact(links.digest(e.input), own.get(e.port)) for e in edges}
            self.bind(out, run, self._excuses(edges, {e.port for e in edges if e.ignored}, now, new["inputs"]))
            bound.append(out)
        return bound

    # Lean -------------------------------------------------------------------

    def lean_export(self, folder, names, *, imports=(), fields=()):
        """Write results and claims as a Lean module. See ``lean.export``."""
        return lean.export(self, folder, names, imports=imports, fields=fields)

    def lean_check(self, folder, *, proves=None):
        """Check a Lean project and record its theorems. See ``lean.check``."""
        return lean.check(self, folder, proves=proves)

    # Other studies ------------------------------------------------------------

    def import_study(self, folder, prefix, *, discard_changes=False):
        """Copy another study into this graph, with ``prefix/`` before every name.

        Results, claims and maps keep their meaning, so a withdrawal there or
        here reaches everything that rests on it. Logs come along. Files stay
        where they are.

        Import again after the other study changed. What changed only there changes here, and
        what changed only here stays (``kept_from_here``). If the same thing changed on both
        sides, nothing is imported. An operation is one thing with its outputs and
        rules, and a claim with its judgment. What was removed here comes back
        (``came_back``), but what was withdrawn here stays withdrawn.

        Their tags come along under ``prefix/``, because their "final" need not be yours. Your own
        tags stay. The report names tags the import creates (``created_tags``) and incoming tags
        whose notes, visibility or assignments differ here (``kept_tags``).

        With ``discard_changes=True``, replace the prefix with their version and
        remove your additions. A part leaves names from earlier imports alone if it
        omits them. The report lists ``replaced`` and ``removed`` names.
        """
        return parts.bring(self, folder, prefix, discard_changes=discard_changes)

    def extract(self, folder, names=None, *, select=None, include_hidden=False):
        """Write some results, with everything they rest on, as a study of their own.

        ``names`` lists data or operations, or a condition chooses them. Leave both out to
        take the whole study, also what a tag hides. A part has everything that its results rest
        on, whatever hides it, and ``hidden`` in the report says what of it a tag hides.
        ``folder`` must be new. A relative one starts at the study directory.
        Names and relative paths stay the same, and files from outside the study
        go under ``outside/``. This study does not change.

        The report has ``not_current`` for the results you named, and what
        ``verify`` says in the new study about anything missing.
        """
        return parts.extract(self, folder, names, select=select, include_hidden=include_hidden)

    # Looking at results --------------------------------------------------------

    def _bindings(self, op):
        """A result with deleted bytes does not replace a failed attempt to restore it."""
        lost = self._without_bytes(op["outputs"].values())
        return {n: None if n in lost else self.data(n)["run"] for n in op["outputs"].values()}

    def _attempt_basis(self, op, bindings=None):
        return digest(dumps([self.records.op_ids[op["name"]], op["does"], self.recipe(op), self.spec_of(op)["resources"],
                             op["inputs"], op["outputs"], bindings or self._bindings(op)]))

    def _last_failure(self, op, failure, links, *, bindings=None):
        """Check the declaration and actual inputs. For a mark on a result, also check its current binding."""
        if op["kind"] != "execute":
            return None
        if failure["declaration"] != self._attempt_basis(op, bindings or self._bindings(op)):
            return None
        own = self.own_names(op)
        try:
            for port, source in op["inputs"].items():
                # An unmet dependency supplied no bytes, even if an old result is still stored.
                if "blocked_by" in failure and failure["inputs"][port] is None:
                    continue
                if exact(links.digest(source), own.get(port)) != failure["inputs"][port]:
                    return None
        except (Error, OSError):
            return None  # An optional mark must not make a check require more readable files.
        return failures.describe(self.home, failure)

    def _outcomes(self, operations, latest, links):
        """A blocked attempt still needs a path to a matching failure."""
        todo = operations.intersection(latest)
        matches, parents = {}, {}
        while todo:
            name = todo.pop()
            entry = latest[name]
            op = self.records.ops.get(name)
            match = matches[name] = op and self._last_failure(op, entry, links)
            if not match or "blocked_by" not in match:
                continue
            missing = [op["inputs"][port] for port, key in entry["inputs"].items() if key is None]
            if missing:
                # Another parent may still be failing, even after its own retry.
                parents[name] = [maker[0] for data in missing
                                 if (maker := self.records.makers.get(data)) and maker[0] in latest]
            else:
                # All inputs were available. A twin shared the failed command itself.
                cause = match["blocked_by"]
                root = latest.get(cause, {})
                shared = root.get("batch") == entry["batch"] and "blocked_by" not in root
                parents[name] = [cause] if shared else []
            todo.update(p for p in parents[name] if p not in matches)

        for name in TopologicalSorter(parents).static_order():
            if name in parents:
                causes = {m.get("blocked_by", p) for p in parents[name] if (m := matches[p])}
                if not causes:
                    # Each participant remembers the failed command even after its owner changed or left.
                    entry = latest[name]
                    matches[name] = failures.describe(self.home, entry, command=True) if "error" in entry else None
                    continue
                match = matches[name]
                if match["blocked_by"] not in causes:
                    match["blocked_by"] = min(causes)
                batch = matches[match["blocked_by"]]["batch"]
                if batch != match["batch"]:
                    match["cause_batch"] = batch
        return matches

    def _observe(self, report, names, *, progress=None, links=None, states=None):
        """Report activity separately from stored results. Label gaps with their known cause."""
        links = links or Links(self)
        pending = (progress or self._progress(links)).pending
        latest = links._once("failures", None, lambda _: self.batches.state.failures())
        if not (pending or latest):
            return
        selected, reasons = {}, []
        for name in names:
            if maker := self.records.makers.get(name):
                selected.setdefault(maker[0], []).append(name)
            if latest and states:
                for reason in states.get(name, {}).get("reasons", ()):
                    if reason.get("which_is") == NOT_RUN and (maker := self.records.makers.get(reason["rests_on"])):
                        reasons.append((reason, maker[0]))
        needed = selected.keys() | {name for _, name in reasons}
        matches = self._outcomes(needed, latest, links) if latest else {}
        for reason, name in reasons:
            if parent := matches.get(name):
                reason["which_is"] = "blocked" if "blocked_by" in parent else "failed"

        for operation, results in selected.items():
            if operation in pending:
                report.setdefault("pending", {})[operation] = pending[operation]
            attempt = matches.get(operation)
            if attempt:
                key = "blocked" if "blocked_by" in attempt else "failures"
                report.setdefault(key, {})[operation] = {"results": results, **attempt}
            if states is None:
                continue
            for name in results:
                entry = states.get(name)
                if entry is None:
                    continue
                if operation in pending:
                    entry["pending"] = {"operation": operation, **pending[operation]}
                if attempt:
                    entry["last_outcome"] = "blocked" if "blocked_by" in attempt else "failed"
                    if entry.get("state") == NOT_RUN:
                        entry["state"] = entry["last_outcome"]

    def _progress(self, links):
        """Read the pools once for each look at the graph, so that one answer cannot contradict itself."""
        return links._once("progress", None, lambda _: self.batches.progress())

    def _reported_states(self, names):
        """Use collected outcomes for missing results in exports and diagnostics."""
        states = self.states(names)
        if any(state["state"] == NOT_RUN for state in states.values()):
            self._observe({}, names, states=states)
        return states

    def trace(self, name=None, *, levels=None, select=None, include_hidden=False, exclude_hidden=False, _links=None):
        links = _links or Links(self)
        report = super().trace(name, levels=levels, select=select, include_hidden=include_hidden,
                               exclude_hidden=exclude_hidden, _links=links)
        if (data := report.get("data")) and (op := self.producer(data)):
            self._show_work(report, op, [data], links)
        return report

    @report_read_errors
    def table(self, template, *, select=None, include_hidden=False, fields=()):
        """One row per operation of a template with a matching output. Extract JSON fields with OUTPUT:/pointer."""
        return sweep.table(self, template, select=select, include_hidden=include_hidden, fields=fields)

    @on_latest
    def read(self, name):
        """The bytes of any data."""
        name = self._result(name)
        row = self.data(name)
        key = self.digest_of(row)
        if key is None:
            raise Error(f"{name!r} has no result yet" if not row["path"] else f"{name!r} is missing")
        if row["path"]:
            return (self.root / row["path"]).read_bytes()
        if row["content"]:
            if not self.blobs.has(row["content"]):
                raise Error(f"The contents of {name!r} were deleted. Declare it again")
            return self.blobs.read(row["content"])
        return self.blobs.read(key)

    @on_latest
    def path(self, name):
        """The checked file path as a string, to open or map without loading the bytes.

        Do not change it. For a declared file this is the file itself.
        """
        name = self._result(name)
        row = self.data(name)
        if row["kind"] != "file":
            raise Error(f"{name!r} is a {row['kind']}, not a file. Use read")
        key = self.digest_of(row)
        if key is None:
            raise Error(f"{name!r} has no result yet" if not row["path"] else f"{name!r} is missing")
        return str(self.root / row["path"] if row["path"] else self.blobs.checked(key))

    def save(self, folder, names=None, *, check=False, select=None, include_hidden=False):
        """Write results as ordinary files, or ``check`` files written earlier.

        Relative folders start at the study directory. To use the caller's
        working directory, pass an absolute path such as ``Path("raw").resolve()``.
        Both modes return the destination in ``report["folder"]``.

        ``names`` lists data, or maps data to file names. Omit them for all command
        results, or choose some with a condition. ``not_stored_results`` lists what else
        it matches, such as source files. The default adds a file suffix when needed.
        For each datum, ``files`` gives its filename and ``digests`` the
        expected SHA-256 of the exported bytes, also when checking.
        A check covers files of hidden results too. ``not_checked`` lists hidden
        results that have no file there, because a plain save leaves them out.
        Without ``names``, both modes refuse if a saved result would be the same file as
        a hidden one, also if the condition does not match that one. A check with a
        condition that finds no file to compare says ``nothing_checked``.
        """
        folder = self.root / folder  # an absolute folder stays as it is
        aim, others, hidden = Aim([]), [], []
        if names is None or select is not None:
            made = {n for n in self.names() if self.data(n)["run"] and self.data(n)["kind"] == "file"}
            aim = self._only(self._aim(names or (), select, include_hidden, acting=True), made)
            names = [n for n in aim.names if n in made]
            others, chosen = [n for n in aim.names if n not in made], set(names)
            hidden = [n for n in self.names() if n in made and self._hiding(n) and n not in chosen]
        if not isinstance(names, dict):
            names = {n: None for n in names}
        report = {"folder": str(folder), "files": {}, "digests": {}, "differ": [], "missing": [], "not_current": []}
        sources = {(self.root / r["path"]).resolve() for r in self.records.data.values() if r["path"]}
        todo = {}
        expanded = {n: file for name, file in names.items()
                    for n in (self._results(name) if file is None else [self._result(name)])}
        for name, file in expanded.items():
            row = self.data(name)
            if file is None:
                file = _with_suffix(name, PurePosixPath(self.own_file_name(row) or "").suffix)
            # A claim exports the text returned by read(), even when its
            # graph digest also covers a Lean statement.
            target, key = folder / _file_name(file), row["content"] or self.digest_of(row)
            if key is None:
                raise Error(f"{name!r} has no bytes to save. Run it first")
            if target in todo:
                raise Error(f"{name!r} and {todo[target][0]!r} would both be the file {file!r}")
            now = hash_file(target) if target.is_file() else None
            if not check and now != key:
                # Never lose something that has no copy here.
                if target.resolve() in sources or target.exists() and not (now and self.blobs.has(now, sure=True)):
                    raise Error(f"{target} exists and did not come from this study. Move it away first")
            todo[target] = name, row, key, now
            report["files"][name] = file
            report["digests"][name] = key
        # A tag must not let another result replace a file, or turn a damaged file into a good one.
        rivals, absent, matched = {}, [], set(aim.hidden)
        for name in hidden:
            row = self.data(name)
            file = _with_suffix(name, PurePosixPath(self.own_file_name(row) or "").suffix)
            if (target := folder / file) in todo:
                other = todo[target][0]
                raise Error(f"{other!r} and {name!r} would both be the file {file!r}, and a tag hides {name!r} "
                            f"({', '.join(self._hiding(name))}). Name what to save and give {other!r} another file: "
                            f"praxic save {report['folder']} {other}=FILE")
            if check and name in matched:
                if _is_file_name(file) and target.is_file():
                    rivals.setdefault(target, []).append((name, row, self.digest_of(row), file))
                else:
                    absent.append(name)  # a plain save leaves these out, so nobody can tell if one is lost
        for target, found in rivals.items():
            # Hidden results can share a file name. The file is of the one it matches, if any.
            now = hash_file(target)
            name, row, key, file = next((one for one in found if one[2] == now), found[0])
            absent += [n for n, *_ in found if n != name]
            todo[target] = name, row, key, now
            report["files"][name], report["digests"][name] = file, key
        states = self.states([name for name, *_ in todo.values()])
        for target, (name, row, key, now) in todo.items():
            if states[name]["state"] not in FINE:
                report["not_current"].append(name)
            if now is None and check:
                report["missing"].append(name)
            elif now != key and check:
                report["differ"].append(name)
            elif now != key:
                source = self.root / row["path"] if row["path"] else self.blobs.path(key)
                if not row["path"] and not self.blobs.has(key, sure=True):
                    self.read(name)  # says what to do
                if copy_file(source, target, key) != key:
                    raise Error(f"{name!r} changed while it was being saved. Nothing was written to {target}. "
                                "Save again" if row["path"] else
                                f"Stored copy {key[:12]} is damaged. Delete it and run again")
        if select is not None:
            report["selected"] = len(aim.names)
        if others and select is not None:
            report["not_stored_results"] = others
        if absent:
            report["not_checked"] = absent
        if check and select is not None and not todo:
            report["nothing_checked"] = True
        return self._mention(report, aim, report["files"])

    def show(self, name, *, kind=None):
        """Everything recorded about one piece of data, operation or template."""
        if kind == "template":
            return {"template": self.template_spec(name)}
        if kind not in (None, "operation"):
            raise Error("Choose operation or template")
        row = self._find(name)
        if kind == "operation" or row is None:
            if kind is None and TEMPLATE + name in self.records.data:
                result = {"template": self.template_spec(name)}
                if name in self.records.ops:
                    result["operation"] = self.show(name, kind="operation")
                return result
            if kind is None and name not in self.records.ops:
                raise self._unknown_name(name)
            op = self._operation(name)
            run = self.run_of(op["outputs"]["claim"]) if op["kind"] == "judgment" else None
            result = {
                "operation": name,
                "kind": op["kind"],
                **({"template": self.template_spec(op["does"].removeprefix(TEMPLATE))}
                   if op["kind"] == "execute" else {}),
                **({"who": run["facts"]["who"]} if run else {}),
                "inputs": op["inputs"],
                "outputs": op["outputs"],
                **self._show_choice(op),
            }
            self._show_work(result, op, op["outputs"].values())
            return result
        op = self.producer(name)
        links = Links(self)
        result = {"data": name, "kind": row["kind"], **self.states([name], links=links)[name]}
        if row["content"]:
            result["contents"] = self.contents(row)
        for field in ("path", "lean", "about"):
            if row[field]:
                result[field] = row[field]
        result.update(self._tags(name))
        result["digest"] = self.digest_of(row)
        result["used_by"] = sorted(self.records.users.get(name, ()))
        if op:
            result["from"] = op["name"]
            result |= self._show_choice(op, name)
            self._show_work(result, op, [name], links)
            if run := self.run_of(name):
                differs = self._ignored_differences(name, run)
                digests = {p: split(d)[0] for p, d in run["inputs"].items()}
                result["run"] = {
                    "inputs": {p: self._show_digest(d) for p, d in digests.items()},
                    "input_digests": digests,
                    **({"argv": None} if op["kind"] == "execute" else {}),
                    **{k: v for k, v in run["facts"].items() if k not in ("judged", "log_copy")},
                    **({} if op["kind"] != "execute" else {"log": os.path.relpath(log, self.root)}
                       if (log := self.log_of(run)) else {"log_unavailable": True}),
                    "finished": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(run["finished"])),
                    **({"reused_despite": differs} if differs else {}),
                }
                result["bytes_available"] = self.blobs.has(run["digest"])
        return result

    def log_of(self, run):
        """The log of a command that ran, or None if it is lost."""
        if key := run["facts"].get("log_copy"):
            path = self.logs.path(key)
            return path if path.is_file() else None
        file, origin = run["facts"].get("log_file"), run["origin"]
        if not (file and origin):
            return None
        batch = origin.removeprefix("run ").partition("/")[0]
        return failures.log(self.home, failures.place(self.home, batch), file)

    def _show_choice(self, op, output=None):
        """Which decision asked for this operation, and what it chose itself."""
        links, found = Links(self), {}
        if "chosen" in op:
            found["chosen_by"] = op["chosen"]
        for name in [output] if output else op["outputs"].values():
            if self.is_decision(name):
                found["chose"] = list(links.steps(name)[0])
        return found

    def _show_work(self, result, op, names, links=None):
        state = {"reasons": result.get("reasons", [])}
        self._observe(result, names, links=links, states={result.get("data"): state})
        if blocked := result.pop("blocked", None):
            result["last_outcome"] = "blocked"
            result["last_blocked"] = blocked[op["name"]]
        if pending := result.pop("pending", None):
            result["pending"] = {"operation": op["name"], **pending[op["name"]]}
        if failed := result.pop("failures", None):
            result["last_outcome"] = "failed"
            result["last_failure"] = failed[op["name"]]
        if result.get("state") == NOT_RUN:
            result["state"] = result.get("last_outcome", NOT_RUN)

    def status(self, *, include_hidden=False):
        """Where the study stands, and what to do next."""
        links = Links(self)
        progress, aim = self._progress(links), self._aim((), None, include_hidden, links)
        unreadable, pools = progress.unreadable, progress.pools
        check, hidden = self._check(aim, links=links), set(aim.hidden)
        bare = [self._brief(row) for name, row in sorted(self.records.data.items()) if name not in hidden
                and row["kind"] == "claim" and not row["withdrawn"] and not self.producer(name)]
        running = sorted([*pools, *unreadable])
        unread = self.batches.unreported()
        older_unread = unread if unread and not self.records.in_changes else []
        steps = [f"Collect {name} with the version that submitted it" for name in progress.incompatible + older_unread]
        if not older_unread:
            steps.extend(f"praxic collect {name}" for name in unread)
        remote = {name: info["remote_host"] for name, info in pools.items() if "remote_host" in info}
        warnings = [warning for info in pools.values() for key in ("worker_conflicts", "warnings")
                    for warning in info.get(key, ())]
        if busy := self.batches.busy_elsewhere():
            warnings.append(busy)
        if remote:
            warnings.append(f"Remote progress of {', '.join(remote)} may lag. Delayed files or a recent worker "
                            "exit can make queued and running counts inaccurate. Verify on the host running the pool.")
            steps.extend(f"manage local pool {name} on {host}. Process status cannot be verified here"
                         for name, host in remote.items())
        if len(unreadable) > len(progress.incompatible):
            steps.append("Retry status when all pool files are visible")
        elif running and not (remote or unreadable or older_unread):
            steps.append("praxic collect")
        if any(info["running"] for info in pools.values()):
            warnings.append("Operation states are sampled during a scan. Running counts can exceed the core count. "
                            "Use run.started and run.seconds to check simultaneous use.")
        proofs = {}  # what a run cannot bring up to date
        for name, entry in check["problems"].items():
            op = self.producer(name)
            if op and op["kind"] == "lean" and entry["state"] == OUT_OF_DATE:
                proofs[name] = self.run_of(name)["facts"]
        if not running and not older_unread and any(
                entry["state"] in (OUT_OF_DATE, NOT_RUN, "failed", "blocked") and name not in proofs
                for name, entry in check["problems"].items()):
            steps.append("praxic plan, then praxic run")
        for facts in {f["project"]: f for f in proofs.values()}.values():
            if source := facts.get("imported"):
                steps.append(f"prove it again in {source}, then import that study again")
            else:
                steps.append(f"praxic prove {shlex.quote(facts['project'])}")
        for name, entry in check["problems"].items():
            if entry["state"] == REVIEW:
                steps.append(f"look at the evidence of {name}, then: praxic confirm {name} --who YOU")
        # Whatever follows from these goes with them.
        for name in dict.fromkeys(self.step(name)["name"] for name, entry in check["problems"].items()
                                  if any("no_longer_chosen_by" in reason for reason in entry["reasons"])):
            steps.append(f"keep {name} or, with all that follows from it, praxic remove {shlex.quote(name)} --cascade")
        outdated = {}
        for one in self._outdated():
            claim = self.data(one["claim"])
            if claim["withdrawn"] is None and check["problems"].get(claim["name"], {}).get("state") != REVIEW:
                op = self.producer(claim["name"])
                outdated[claim["name"]] = " --who YOU" if op and op["kind"] == "judgment" else ""
        for name, who in outdated.items():
            steps.append(f"see if {name} still holds for the changed program or command, "
                         f"then: praxic confirm {name}{who}")

        return {
            "study": str(self.root),
            "size": {"data": len(self.names()), "operations": len(self.operations()),
                     "templates": len(self.templates())},
            "running": running, "pools": pools, "operations": progress.operations, "unreadable": unreadable,
            "check": check, "unsupported_claims": bare, "next": steps,
            **({"part": note} if (note := parts.read_note(self)) else {}),
            **({"warnings": warnings} if warnings else {}),
        }

    def compare(self, a, b):
        """Where two results come from different steps or inputs. Follows real inputs."""
        a, b = self._result(a), self._result(b)
        first, second = self.data(a), self.data(b)
        found, seen, todo = [], set(), [(a, b, "")]
        while todo:
            x, y, at = todo.pop(0)
            if x == y or (x, y) in seen:
                continue
            seen.add((x, y))
            p, q = self.producer(x), self.producer(y)
            if not p or not q or p["kind"] != q["kind"] or p["port"] != q["port"]:
                keys = self.digest_of(self.data(x)), self.digest_of(self.data(y))
                if None in keys or keys[0] != keys[1]:
                    show = [f"{r} ({self._show_digest(k) or 'no result'})"
                            for r, k in zip((x, y), keys)]
                    found.append({"at": at or "result", "a": show[0], "b": show[1]})
                continue
            if self.recipe(p) != self.recipe(q):
                commands = [self._template_of(o).get("template", o["name"]) for o in (p, q)]
                found.append({"at": f"{at}command", "a": commands[0], "b": commands[1]})
            if p["name"] == q["name"]:
                continue
            left, right = p["inputs"], q["inputs"]
            files = self.file_names(p), self.file_names(q)
            for port in dict.fromkeys([*left, *right]):
                if port in left and port in right:
                    called = [f.get(port) for f in files]
                    if None not in called and called[0] != called[1]:
                        found.append({"at": f"{at}{port} name", "a": called[0], "b": called[1]})
                    todo.append((left[port], right[port], f"{at}{port} "))
                else:
                    found.append({"at": f"{at}{port}", "a": left.get(port, "none"),
                                  "b": right.get(port, "none")})
        for item in found:
            item["at"] = " > ".join(item["at"].split())
        keys = self.digest_of(first), self.digest_of(second)
        return {"a": a, "b": b, "differences": found,
                "same_content": None if None in keys else keys[0] == keys[1]}

    def verify(self):
        """Check stored copies, and say what this study does not hold.

        ``lacks`` has a line for every kind of gap that Praxic knows of. ``data_complete``
        is only about stored bytes and declared files. The other fields name the items.
        """
        # Checking the latest change can itself find damage before we can look at the graph.
        try:
            with self.looking():
                return self._verify()
        except DamagedChange as exc:
            return damaged_report(exc)

    def _verify(self):
        copies = self._stored_copies()
        sources, missing = {}, {}
        for name in self.names():
            path = self.data(name)["path"]
            if path:
                sources[name] = path
                if not (self.root / path).is_file():
                    missing[name] = path
        damaged, deleted, keys = [], [], set()
        for key, name in copies.items():
            path = self.blobs.path(key)
            if not path.exists():
                deleted.append(name)
                keys.add(key)
            elif hash_file(path) != key:
                damaged.append({"data": name, "copy": str(path)})
        gaps, wrong = self.records.problems_on_disk()
        if wrong is not None:
            what = f"change {wrong}, or the one before" if wrong else "change 0"
            damaged.append({"data": what, "copy": str(self.records.files.path(wrong))})
        report = {"intact": not damaged, "data_complete": not (deleted or missing or damaged or gaps),
                  **({"missing_changes": gaps} if gaps else {}),
                  "checked": len(copies) - len(deleted), "damaged": damaged, "deleted": deleted,
                  "sources": sources, "missing_sources": missing, **parts.gaps(self)}
        return {"lacks": parts.lacks(report, keys), **report}

    def _stored_copies(self):
        """{digest: what it is}, for all bytes that the results rest on."""
        copies = {r["content"]: name for name, r in self.records.data.items() if r["content"]}
        used = [(name, run, run["digest"]) for name in self.names() if (run := self.run_of(name))]
        # A result can be out of date, and a plan still know where to get it from.
        for name, run in parts.reusable(self, self.operations()):
            used.append((name, run, run["outputs"][self.producer(name)["port"]]))
        for name, run, key in used:
            copies.setdefault(key, name)
            for port, ref in run["inputs"].items():
                copies.setdefault(split(ref)[0], f"{port} of {name}")
        return copies

    def _ignored_differences(self, key, run):
        """Where a reused result came from other inputs than the graph asks for."""
        op, links = self.producer(key), Links(self)
        found, own = [], self.own_names(op)
        for edge in links.edges(key):
            # Say so also after the claim stopped counting.
            because = edge.follows if edge.ignored else run["because"].get(edge.port)
            if because is None:
                continue
            now, (used, old) = links.digest(edge.input), split(run["inputs"].get(edge.port))
            if now != used:
                found.append({"input": edge.input, "used": self._show_digest(used),
                              "asked": self._show_digest(now), "because": because})
            elif (name := own.get(edge.port)) != old and run["recipe"] == self.recipe(op):
                found.append({"input": f"the file name of {edge.input}", "used": old,
                              "asked": name, "because": because})
        return found

    @report_read_errors
    def history(self, name=None, *, limit=None, remove=None):
        """Collected runs of a step or result. File paths are for inspection only.

        Set the study's limit in bytes or remove one run by its history number.
        """
        if limit is not None or remove is not None:
            with self._batch_lock():
                self.records.repeat(lambda: history.change(self, limit, remove), self.edit)
        return history.report(self, name)

    @change
    def bind(self, data, run, because=None):
        super().bind(data, run, because)
        if run and (maker := self.records.makers.get(data)):
            history.bind(self.records, run, *maker, data)

    @_batch_change
    def drop(self, *names, select=None, include_hidden=False):
        """Delete the bytes of results. Their place in the graph and their digests stay.

        A condition can also match data without a stored result. The report lists them.
        """
        keys, names, report, aim = self._droppable(names, select, include_hidden)
        size = self.batches.remove_copies([self.blobs.path(key) for key in keys],
                                          on_removed=lambda: history.dropped(self.records, keys))
        return self._mention({"dropped": list(names), "bytes": size, **report}, aim, names)

    @change
    def _droppable(self, names, select, include_hidden):
        report, aim = {}, Aim([])
        if select is not None or not names:
            aim = self._choice(names[0] if names else None, select, include_hidden)
            stored = {n for n in aim.names if self.data(n)["kind"] != "claim" and self.run_of(n)}
            names = [n for n in aim.names if n in stored]
            report["selected"] = len(aim.names)
            if others := [n for n in aim.names if n not in stored]:
                report["not_stored_results"] = others
        keys, doomed = {}, set()
        for name in names:
            row = self.data(name)
            run = self.run_of(name)
            if run is None or row["kind"] == "claim":
                raise Error(f"{name!r} has no stored result")
            keys[run["digest"]] = name
            doomed.add(name)
        # Equal bytes are stored once, so other data may need the same copy.
        for row in map(self.data, self.names()):
            if row["name"] not in doomed and (key := self.digest_of(row)) in keys:
                raise Error(
                    f"{keys[key]!r} and {row['name']!r} have equal bytes and share one stored copy. "
                    "Nothing was deleted. Drop them together, if both are results"
                )
        self.batches.state.deleting()
        return keys, names, report, aim

    @_batch_change
    def clean(self):
        """Release unbound runs from reuse. Keep their history and apply the file budget."""
        runs, keep, logs = self._forget_runs()
        unfinished = self.batches.leftovers(self.blobs.directory)
        freed = self.batches.remove_copies(
            path for folder, used in ((self.blobs.directory, keep), (self.logs.directory, logs))
            for path in folder.glob("*")
            if path in unfinished or path.name not in used and not path.name.startswith((".new-", ".aside-", ".nfs")))
        for folder in (*self.records.files.folders(), self.records.files.copies):
            for path in self.batches.leftovers(folder):
                self.batches.still_ours()
                path.unlink(missing_ok=True)
        return {"runs": runs, "bytes": freed}

    @change
    def _forget_runs(self):
        """How many there were, and the digests still needed. Until we are done, nobody can start to use others."""
        self.batches.state.deleting()
        logs = history.release(self)
        runs = self.records.drop_unused_runs()
        keep = {r["content"] for r in self.records.data.values() if r["content"]}
        for name in self.names():
            if run := self.run_of(name):
                keep |= {split(k)[0] for k in (*run["inputs"].values(), *run["outputs"].values())}
        logs |= {run["facts"].get("log_copy") for name in self.names() if (run := self.run_of(name))}
        for entry in self.batches.state.failures().values():
            logs |= set(entry.get("copies", {}).values())
        return runs, keep, logs

    def take_over(self, claim):
        """Say that you verified that the process with this claim has stopped or that its machine is gone.

        Praxic names the claim when it refuses a change because of it. Another process
        can then change pools and stored copies again.
        """
        return self.batches.take_over(claim)


class _Work(NamedTuple):
    """What can start now."""
    plan: dict
    commands: Commands
    waits: dict  # {operation: the one under way that does the same work}
    fails: dict  # {operation: the one that did the same work and failed}


class _Request:
    """What one call has already seen and done, across reservations and decision rounds."""

    def __init__(self, study, targets, select, include_hidden):
        self.study, self.targets = study, targets
        self.select, self.include_hidden = select, include_hidden
        self.words = {}
        self.tags = set(study.records.tags) if select is not None else ()
        self.report = {"reused": [], "unchanged": None}

    def aim(self):
        return self.study._work(self.targets, self.select, self.include_hidden, words=self.words, known_tags=self.tags)

    def check(self, aim):
        if aim.chosen and self.aim() != aim:
            raise Outdated

    def remember(self, plan):
        """Only after the edit that bound results and followed decisions has committed."""
        plan["request"] = self
        self._add(plan, reused=sorted(plan["reused"]))
        if self.report["unchanged"] is None:
            self.report["unchanged"] = plan["unchanged"]

    def _add(self, part, *, reused):
        self.report["reused"] = list(dict.fromkeys([*self.report["reused"], *reused]))
        for name, choice in part.get("chosen", {}).items():
            self.report.setdefault("chosen", {})[name] = choice


class _Rounds(_Request):
    """One report for a run, which starts another batch whenever a decision asks for more."""

    def __init__(self, study, targets, select, include_hidden):
        super().__init__(study, targets, select, include_hidden)
        self.report.update(ran=[], failed={}, blocked=[], unfinished=[])
        self.parts = []
        self.tried, self.lost = set(), set()  # operations of earlier rounds, and those without a result

    def reserved(self, fails, details):
        """Only the successful reservation tells us which steps are blocked or waiting."""
        self.report["blocked"] = list(dict.fromkeys([*self.report["blocked"], *fails]))
        for warning in details.pop("warnings", ()):
            self.warn(warning)
        if waits := details.pop("awaits", None):
            self.report.setdefault("awaits", {}).update(waits)
        self.report.update(details)

    def warn(self, warning):
        self.report["warnings"] = list(dict.fromkeys([*self.report.get("warnings", ()), warning]))

    def batch(self, part, seconds, at_once):
        self.parts.append(part)
        summarize(part)
        many = len(self.parts) > 1
        if len(self.parts) == 2:
            _name_logs(self.report, self.parts[0].get("archive"))
        self._add(part, reused=part["reused"])
        part = dict(part)
        if many:
            _name_logs(part, part.get("archive"))
        for key, value in part.items():
            old = self.report.get(key)
            if key in ("ran", "blocked", "unfinished"):
                self.report[key] = [*old, *value]
            elif key in ("failed", "logs", "operations", "executions", "work_files", "additions", "awaits"):
                self.report[key] = {**(old or {}), **value}
            elif key == "warnings":
                self.report[key] = list(dict.fromkeys([*(old or ()), *value]))
            elif key not in ("reused", "chosen", "not_followed", "succeeded"):
                self.report[key] = value
        if many:
            self.report["archives"] = [p["archive"] for p in self.parts if "archive" in p]
        self.report["seconds"] = round(self.report.get("seconds", 0) + seconds, 3)
        self.report["at_once"] = max(self.report.get("at_once", 0), at_once)
        self.tried.update(part["operations"])
        self.lost.update(part["failed"], part["blocked"], part["unfinished"])


def _name_logs(report, archive):
    if archive and "logs" in report:
        report["logs"] = {n: [f"{archive}/{p}" for p in paths] for n, paths in report["logs"].items()}


def _being_written(path):
    """Whether another process may still be writing this copy. After a day it is a leftover."""
    try:
        return path.name.startswith(".new-") and time.time() - path.stat().st_mtime < 86400
    except FileNotFoundError:
        return True


def _changed(claim):
    return Error(f"Someone changed {claim!r} or what it rests on as you judged it, so your name was not put to that. "
                 "Nothing was changed. Look at it again before you judge")


def _most_at_once(results):
    """How many commands overlapped in time."""
    spans = [(f["started"], f["started"] + f["seconds"])
             for r in results if "started" in (f := r.get("facts", {}))]
    steps = sorted([(a, 1) for a, _ in spans] + [(b, -1) for _, b in spans])
    now = most = 0
    for _, step in steps:
        now += step
        most = max(most, now)
    return most


def _unmark(inputs, marks):
    """Take ``irrelevant`` marks off the inputs and collect them."""
    marks |= {port: source for port, source in inputs.items() if isinstance(source, Irrelevant)}
    return {port: source.source if isinstance(source, Irrelevant) else source
            for port, source in inputs.items()}
