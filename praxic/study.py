"""Declare work, run what is needed, and reuse what was already computed."""

import json
import os
import re
import shlex
import shutil
import time
from contextlib import ExitStack, contextmanager
from functools import wraps
from graphlib import TopologicalSorter
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from . import choices, lean, sweep, unattended
from .graph import (
    FINE,
    NOT_RUN,
    OUT_OF_DATE,
    REVIEW,
    TEMPLATE,
    UNCHOSEN,
    UNFOLLOWED,
    UNSUPPORTED,
    WITHDRAWN,
    Graph,
    Links,
    change,
    check_name,
    consistent,
    exact,
    split,
)
from .store import Error, argument, digest, dumps, hash_file, report_read_errors
from .twins import Known, Twins, share
from .twins import key as same_inputs
from .workflow import engine, failures, slurm
from .workflow.batches import Batches, summarize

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


def _file_name(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or str(path) != name:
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


class Irrelevant(NamedTuple):
    """An input that ``use`` gets together with the reason why it does not matter."""

    source: object
    because: str
    given: dict
    outputs: list | None


def irrelevant(source, *, because, given, outputs=None):
    """Mark an input that never matters, to plug it into many operations.

    This only saves typing. ``use`` writes an ordinary statement for that
    operation, like ``ignore`` does, and drops it when you plug in something else.
    """
    return Irrelevant(source, because, given, outputs)


def _batch_change(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with self._batch_lock():
            return method(self, *args, **kwargs)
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
        "remove", "remove_template", "plan", "run", "submit", "follow", "add", "close_pool",
        "collect", "cancel",
        "status", "check", "trace", "affects", "compare", "assumptions", "show",
        "listing", "table", "names", "operations", "templates", "template_spec", "read", "path",
        "save", "import_study", "verify", "drop", "clean", "lean_export", "lean_check",
    )

    def __init__(self, root, *, create=False, read_only=False):
        super().__init__(root, create=create, read_only=read_only)
        self.batches = Batches(self.home, self.records)

    def _check_edit(self):
        if not self.batches.locked:
            self.batches.check_format()
            self.batches.check_host()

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
            for op in self.operations("execute"):
                if op["does"] != TEMPLATE + name:
                    continue
                used = {_slot(ports, p) for p in op["inputs"]}, op["outputs"].keys()
                if used[0] != ports.keys() or not used[1] <= outputs.keys():
                    raise Error(f"{op['name']!r} uses other inputs or outputs of {name!r}. "
                                "Use a new template name and new output names to keep the existing results. "
                                "If you set --name, choose a new operation name too.")
            spec = {"argv": argv, "inputs": ports, "files": files, "outputs": outputs, "resources": resources}
            if environment:
                spec["env"] = environment
            if chooses is not None:
                scope = previous and self._spec(previous).get("scope")
                spec |= {"chooses": chooses, **({"limit": limit} if limit else {}), **({"scope": scope} if scope else {})}
            # Unsorted, because the order of the inputs is the order of the map.
            self.records.put_data(TEMPLATE + name, kind="template", command=json.dumps(spec),
                                  about=about)
            self._drop_rules(TEMPLATE + name, ports, outputs)
        return name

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
            made = {}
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
        return {"operation": name, "inputs": inputs, "outputs": made}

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
        the evidence changed since, look at it again and call ``confirm``.
        """
        for label, given in (("reasoning", reasoning), ("name of who judged", who)):
            if not isinstance(given, str) or not given.strip():
                raise Error(f"A judgment needs the {label}")
        evidence = [evidence] if isinstance(evidence, str) else list(evidence)
        name = f"judge:{claim}"
        with self.edit():
            if text is not None or self._find(claim) is None:
                self.claim(claim, text, lean=lean)
            row = self.data(claim)
            if row["kind"] != "claim":
                raise Error(f"{claim!r} is a {row['kind']}, not a claim")
            why = self.value(f"{claim}.reasoning", reasoning)
            old = self.producer(claim)
            prev = self.records.ops.get(name)
            before = old and self.run_of(claim)
            inputs = {"reasoning": why}
            for item in self._targets(evidence):
                # A leading colon cannot occur in a data name.
                inputs[":evidence" if item == "reasoning" else item] = item
            outputs = {"claim": claim}
            op = self._connect(name, "judgment", inputs, outputs)
            if prev is None or prev["inputs"] != inputs or prev["outputs"] != outputs:
                self._require_acyclic([claim])
        # Declared separately. If evidence must run first, that run now treats
        # it as evidence and does not rely on the claim.
        with self.edit():
            same = (
                before
                and before["facts"].get("who") == who
                and before["inputs"].keys() == op["inputs"].keys()
                and before["inputs"]["reasoning"] == digest(reasoning)
            )
            if not same:
                self._record_judgment(self._operation(name), claim, who)
        return {"claim": claim, "evidence_kept_exact": sorted(self._own_evidence(claim)), **self._outcome(claim)}

    def _own_evidence(self, claim):
        """Results that a claim would speak for if they were not evidence for it."""
        links = Links(self)
        return {k for k in links.evidence(claim) if claim in links.claims(k)}

    @change
    def confirm(self, claim, *, who=None):
        """Say that a claim still holds, with everything as it is now.

        A judgment is made again from the present evidence, with the same
        reasoning. And where the claim was made for a program or command that
        changed since, it now counts for the new one.
        """
        self.data(claim)
        op, outdated = self.producer(claim), self._outdated(claim)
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
        places = [one["owner"].removeprefix(TEMPLATE) for one in outdated]
        return {"claim": claim, "renewed_for": list(dict.fromkeys(places)), **self._outcome(claim)}

    def _outcome(self, name):
        return self.states([name])[name]

    def _record_judgment(self, op, claim, who):
        inputs = self.inputs(op)
        states = self._reported_states([r["name"] for r in inputs.values()])
        for row in inputs.values():
            state = states[row["name"]]["state"]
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
        self.bind(claim, self.record("judgment", used, {"claim": self._keep(self.data(claim))}, {"who": who}))

    # Running ----------------------------------------------------------------

    def _keep(self, row):
        """Save a copy of the current bytes and return their digest."""
        if row["path"]:
            known = self._file_digest(row)
            if known is None:
                raise Error(f"No file at {self.root / row['path']}")
            return known if self.blobs.has(known) else self.blobs.put_file(self.root / row["path"])
        if row["kind"] != "claim" and (run := self.run_of(row["name"])):
            return run["digest"]
        if not self.blobs.has(row["content"]):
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

    def plan(self, *targets, fresh=False):
        """Preview from collected results. Pending work and unknown pools are reported separately."""
        plan = self._plan(*targets, fresh=fresh)
        return self._plan_report(plan)

    def _plan_report(self, plan):
        report = {"run": [op["name"] for op in plan["run"]], "reused": sorted(plan["reused"]),
                  **({"undecided": plan["undecided"]} if plan["undecided"] else {})}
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

    def _conclude(self, targets, report, add=lambda check, lacking: None):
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
        names = choices.goals(self, self._targets(targets), links) if targets else self._results_and_loose_ends(links)
        states = self.states(names, links=links)
        above, dropped = states.keys(), set()
        if not targets and (asked := [n for n in names if states[n]["state"] != UNCHOSEN]) != names:
            names, above = asked, self._upstream(asked, links)
        for name in links.known:  # inputs first
            if name in above and (states[name]["state"] == UNCHOSEN or any(
                    reason.get("rests_on") in dropped for reason in states[name]["reasons"])):
                dropped.add(name)
        above = sorted(above, key=lambda n: self.records.data[n]["rank"])
        current = all(states[n]["state"] in FINE for n in names)
        gone = self._without_bytes(self._goals_and_steps(targets, links)) if targets else []
        shown = {n: states[n] for n in above}
        check = self._check_report(shown)
        # A claim alone cannot give a worker anything to do.
        unresolved = (n for n in check["problems"] if states[n]["state"] != UNCHOSEN)
        work = not current and any((op := links.maker(n)) and op["kind"] == "execute" for n in unresolved)
        plan = self._plan(*targets) if gone or work else {"run": [], "reused": {}}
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
        done = not (gone or plan["run"] or plan["reused"]) and (current or not targets)
        return {**report, "succeeded": report["succeeded"] and done, "current": current,
                "problems": {n: entry for n, entry in check["problems"].items() if n in asked}}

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

    def _plan(self, *targets, fresh=False, repeated=(), pending=(), failed=()):
        """Find every result that can be reused, and which operations must run now.

        A step runs only once the decision that chose it is settled, so nothing
        is computed that may no longer be wanted. ``undecided`` lists what waits
        for that. Nothing runs that needs ``pending`` operations, nor ``failed``
        ones unless they have a result that still fits. ``repeated`` names those
        that ``fresh`` has already covered.
        """
        if fresh and not targets:
            raise Error("Name what to run afresh")
        links = Links(self)
        goals = self._goals_and_steps(targets, links)
        again = {d for d in self._goals(targets, links) if self.producer(d)["name"] not in repeated} if fresh else set()
        order = self._order(self._upstream(goals, links), links) if goals else []
        index, rerun, gone = {}, {}, {}
        while True:
            settled, found, held = self._settle(order, rerun, index, again, links, pending, failed, gone)
            needed, demanded = self._needed(order, goals, settled, held, gone, links, restore=bool(targets))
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
            "goals": goals,
            "wanted": wanted,
            "reused": found,
            "available": {k: settled[k] for k in order if settled.get(k)},
            "unchanged": len(commands - changed - needed.keys() - idle.keys()),
            "fresh": {self.producer(k)["name"] for k in again},
            "undecided": list(undecided),
            "not_chosen": [k for k in goals if held.get(k) == "dropped"] if targets else [],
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

    def _plan_and_reuse(self, *targets, **options):
        """Make a plan and point results at the runs it found, all for one state of the graph.

        A decision that turns out to be known already is followed at once, and
        so are the ones after it, as far as their results are known.
        """
        plan, loads = self._plan(*targets, **options), self.records.loads
        reused, chosen = {}, {}
        with self.edit():
            if self.records.loads != loads:  # someone changed it since, perhaps a claim that allowed a run
                plan = self._plan(*targets, **options)
            while True:
                for name, (run, because) in plan["reused"].items():
                    self.bind(name, run, because)
                reused |= plan["reused"]
                made, refused = choices.follow(self, plan["inspected"])
                if not made:
                    break
                chosen |= made
                plan = self._plan(*targets, **options)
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
            return settled[key] is None or not self.blobs.has(settled[key])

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

    def _new_work(self, targets, known, *, plan=None, told=lambda plan: None, fits=None, spoilt=None,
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
                plan = self._plan_and_reuse(*targets, failed=failed | fails.keys(),
                                            pending={*pending, *waits}, **options)
            told(plan)
            try:
                tasks, _, twins = commands = self._tasks(plan)
                more = known.among(tasks, twins)
                for task in tasks if fits and not any(more) else ():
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
                # Nothing would change in the next round, and we hold the study lock.
                raise Error(f"Cannot plan around {', '.join(sorted(excluded))}. This is a bug in Praxic")
            plan = None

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

    def _tasks(self, plan, *, dry_run=False):
        """Turn operations into commands on stored copies and on each other's outputs.

        Returns the commands, earlier results they may turn out to repeat, and
        the inputs and requested outputs of operations sharing a command.
        """
        running = {op["name"] for op in plan["run"]}
        tasks, reuse, same, twins, twins_of, links = [], {}, {}, Twins(), {}, Links(self)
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
                for port, row in self.inputs(op).items():
                    source = links.maker(row["name"])
                    if source and source["name"] in running:
                        maker = source["name"]
                        ref = {"task": same[maker]["of"] if maker in same else maker, "output": source["port"]}
                    else:
                        # The plan already knows digests, including those of
                        # reused results that a dry run must not bind or copy.
                        key = plan["available"].get(row["name"]) if dry_run else self._keep(row)
                        if key is None:
                            raise Error(f"Missing input {row['name']!r}")
                        ref = {"blob": key}
                        fixed[port] = exact(ref["blob"], own.get(port))
                    if port in files:
                        stage[files[port]] = ref
                    elif spec["inputs"].get(port) == "value":
                        values[port] = {**ref, "name": row["name"]}
                    counted[port] = {**ref, "name": own.get(port)}
                recipe = self.recipe(op)
                attempt = {"operation": self.records.op_ids[op["name"]],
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
                if not dry_run and fixed.keys() != counted.keys():
                    # The bytes of some inputs appear only during the run. Take along
                    # earlier results that would fit, so unchanged bytes stop the rerun.
                    for run in self.records.runs(recipe):
                        used, made = run["inputs"], run["outputs"]
                        if (
                            used.keys() == counted.keys()
                            and made.keys() == spec["outputs"].keys()
                            and all(used[p] == k for p, k in fixed.items() if p not in ignored)
                            and all(map(self.blobs.has, made.values()))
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
        return tasks, reuse, same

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

    def run(self, *targets, fresh=False, cores=None, memory=None, idle_seconds=0, _announce=None):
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
        with self._batch_lock():
            warnings = self._settle_batches(targets)
        report = _Rounds(warnings)
        while True:
            options = dict(fresh=fresh, repeated=report.tried, failed=report.lost)
            plan = self._plan_and_reuse(*targets, **options)
            loads = self.records.loads
            with self._batch_lock():
                if self.records.loads != loads:
                    report.plan(plan)
                    plan = self._plan_and_reuse(*targets, **options)
                self._restore_inputs(targets)
                work = self._new_work(targets, self._known_failures(report.lost), plan=plan, told=report.plan, **options)
                plan = work.plan
                report.same(work.fails)
                if plan["run"]:
                    # Waiting for additions would only delay the steps that a decision asks for.
                    decides = plan["undecided"] or any(self.spec_of(op).get("chooses") for op in plan["run"])
                    batch = self._batch(plan, work.commands, idle_seconds=0 if decides else idle_seconds)
                    if decides and idle_seconds:
                        report.warn("Did not wait idle_seconds in a round with a decision, because its steps "
                                    "come next. Add work once praxic run is in its last round")
            if not plan["run"]:
                break
            try:
                start = time.monotonic()
                engine.work(batch, cores=cores, memory=memory, announce=_announce)
                seconds = round(time.monotonic() - start, 3)
                at_once = _most_at_once(engine.results(batch).values())
            finally:
                with self._batch_lock(wait=True):
                    part = self.batches.finish_local(batch, self._import)
            report.batch(part, seconds, at_once)
            if part.get("cancelled") or not (plan["undecided"] or part.get("chosen")):
                break
        result = self._conclude(targets, report.report)
        for part in report.parts:
            if "archive" in part:
                self.batches.deliver_report(part["pool"], part)
        return result

    @contextmanager
    def _batch_lock(self, *, wait=False, only=None, confirmed=False):
        if self.read_only:
            raise Error("This study was opened read-only")
        if self.records.db.in_transaction:
            raise Error("Change batches and stored files outside study.edit(). Only graph edits roll back")
        with self.batches.lock(wait=wait, only=only, confirmed=confirmed):
            self.records.refresh(now=True)
            yield

    def _restore_inputs(self, targets):
        """Copy files and values again whose stored copy was deleted."""
        for key in self._goals_and_steps(targets) if targets else ():
            run, inputs = self.run_of(key), self.inputs(self.producer(key))
            for port, row in inputs.items():
                if run and not self.producer(row["name"]):
                    used, _ = split(run["inputs"].get(port))
                    if used and not self.blobs.has(used) and self.digest_of(row) == used:
                        self._keep(row)

    def _batch(self, plan, commands=None, *, partition=None, idle_seconds=0):
        """A new pool that this process owns."""
        self.batches.refuse_overlap({op["name"] for op in plan["run"]})
        return self._new_pool(plan, commands or self._tasks(plan), partition, idle_seconds=idle_seconds)

    def _new_pool(self, plan, commands, partition, *, follower=None, **options):
        self.records.require_current()
        batch = self._write_batch(plan, commands, partition, **options)
        self.batches.register(batch, [op["name"] for op in plan["run"]], owner=engine.load(batch).get("owner"),
                              follower=follower)
        return batch

    def _write_batch(self, plan, commands, partition, **options):
        tasks, reuse, twins = commands
        self.digests.save()
        return engine.create(
            self.home, tasks, reuse, twins=twins, order=[op["name"] for op in plan["run"]],
            path=os.environ.get("PATH", os.defpath), partition=partition, **options,
        )

    def _settle_batches(self, targets):
        operations = None
        if targets:
            operations = {op["name"] for key in self._upstream(self._goals_and_steps(targets))
                          if (op := self.producer(key))}
        return self.batches.settle(self._import, operations)

    def submit(self, *targets, workers=None, fresh=False, idle_seconds=0, dry_run=False, **allocation):
        """Run on Slurm. The project must be on a filesystem the nodes share.

        Each job is a worker that takes operations until none are left. Call
        ``collect`` for the results. Pass job options directly for automatic
        sizing or give explicit sizes, e.g. workers=[dict(cores=4), dict(gpus=1)].
        Preview requests from collected results with dry_run=True.
        """
        _check_idle(idle_seconds)
        profiles = slurm.profiles(workers, **allocation)
        if dry_run:
            plan = self._plan(*targets, fresh=fresh)
            report = {"dry_run": True, **self._plan_report(plan), "requests": [],
                      "basis": "Collected results only. Actual submission collects first and may skip or refuse work."}
            if plan["run"]:
                tasks, _, _ = self._tasks(plan, dry_run=True)
                report["requests"], _ = slurm.requests(
                    self.home / "batches" / "<POOL>", tasks, profiles=profiles, automatic=workers is None)
            return report
        def prepare():
            warnings = self._settle_batches(targets)
            plan = self._plan_and_reuse(*targets, fresh=fresh)
            self.batches.refuse_overlap({op["name"] for op in plan["run"]})
            return {**plan, "warnings": warnings}

        return self._launch(prepare, profiles, automatic=workers is None, idle_seconds=idle_seconds)

    @staticmethod
    def _partitions(profiles, automatic):
        """Where GPU work goes, if the request says so."""
        gpu = [p for p in profiles if automatic or p.get("gpus")]
        return sorted({name for p in gpu for name in p["partition"].split(",")}) if all(
            p.get("partition") for p in gpu) else []

    def _launch(self, prepare, profiles, *, automatic, idle_seconds, follower=None):
        """Submit what ``prepare`` plans under the study lock, if it plans anything."""
        partition = self._partitions(profiles, automatic)
        with ExitStack() as submitting:
            with self._batch_lock():
                if (plan := prepare()) is None:
                    return None
                report = {"batch": None, "pool": None, "reused": sorted(plan["reused"]), "jobs": [],
                          "unchanged": plan["unchanged"], **self._choices_made(plan),
                          **({"warnings": plan["warnings"]} if plan.get("warnings") else {})}
                self._warn_gpu_reuse(report, partition, (k for k in plan["goals"] if k in plan["available"]))
                if not plan["run"]:
                    return report
                commands = plan.get("commands") or self._tasks(plan)
                batch = engine.new_pool(self.home)
                slots, capacities = slurm.requests(batch, commands[0], profiles=profiles, automatic=automatic)
                self._new_pool(plan, commands, partition, idle_seconds=idle_seconds,
                               folder=batch, capacities=capacities, follower=follower)
                submit = submitting.enter_context(self.batches.submission(batch, self._import))
            ids = submit(slots)
        return {**report, "batch": batch.name, "pool": batch.name,
                "operations": [op["name"] for op in plan["run"]], "jobs": ids}

    def follow(self, *targets, workers=None, every=30, idle_seconds=120, _tell=None, **allocation):
        """Run on Slurm and stay until no decision asks for more. Takes the options of ``submit``.

        It looks at the jobs every ``every`` seconds, imports results, declares
        the steps that decisions choose and gives them to its own running jobs,
        or to a new job if none fits. The jobs wait ``idle_seconds`` for the next
        steps. This process must stay alive on the submitting host. If it dies,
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
        profiles = slurm.profiles(workers, **allocation)
        self._goals(targets)  # a wrong name is not worth waiting for
        self.batches.check_format()

        return unattended.Follower(self, targets, profiles, workers is None, idle_seconds, _tell).run(every)

    def _goals_and_steps(self, targets, links=None):
        """What was asked for, with the steps chosen for it so far. Everything without targets."""
        if targets:
            links, asks = links or Links(self), {}
            goals = choices.goals(self, self._goals(targets, links, asks), links)
            return list(dict.fromkeys([*goals, *asks]))
        return [d for op in self.operations("execute") for d in op["outputs"].values()]

    def close_pool(self, pool):
        """End idle waiting and additions. Workers finish accepted batches."""
        with self._batch_lock(only=pool):
            return self.batches.close_pool(pool)

    @_batch_change
    def add(self, pool, *targets, fresh=False):
        """Plan another batch for an existing allocation. Never submits a job."""
        if not targets:
            raise Error("Name the results to add")
        root, parts, capacity = self.batches.open_pool(pool)
        partition = parts[root].get("partition")
        with self.edit():
            named = self._goals(targets)
            plan = self._plan_and_reuse(*targets, fresh=fresh)
            # The steps of a decision count too, as far as they are still to be done.
            goals = [k for k in plan["goals"] if k in named or k not in plan["available"]]
            upstream = {op["name"] for key in self._upstream(goals) if (op := self.producer(key))}
            requested = {self.producer(key)["name"] for key in goals
                         if key not in plan["available"] or not self.is_decision(key)}
            commands = self._tasks(plan)
            tasks, _, twins = commands
            names = [op["name"] for op in plan["run"]]
            report = {"pool": pool, "batch": None, "operations": names,
                      "reused": sorted(plan["reused"]), "unchanged": plan["unchanged"], **self._choices_made(plan)}
            self._warn_gpu_reuse(report, partition, (k for k in plan["goals"] if k in plan["available"]))
            if queued := self.batches.check_add(root, parts, upstream, requested, tasks, twins):
                return {**report, "batch": queued, "state": "already queued"}
            self._restore_inputs(targets)
            if not names:
                return {**report, "state": "current"}
            engine.check_fit(tasks, capacity)
        return {**report, "batch": self._extend(root, parts, capacity, plan, commands), "state": "added"}

    def _extend(self, root, parts, capacity, plan, commands):
        """Give the workers of a pool another batch."""
        engine.check_fit(commands[0], capacity)
        number = parts.next_slot
        folder = engine.addition(root, number)
        self.batches.stage(folder)
        self._write_batch(plan, commands, parts[root].get("partition"), folder=folder, addition=True)
        self.batches.add(root, folder, number, [op["name"] for op in plan["run"]])
        return folder.name

    def _warn_gpu_reuse(self, report, partition, names):
        """A queue choice cannot tell us whether two measurements are comparable."""
        if not partition:
            return
        if isinstance(partition, str):
            partition = [partition]
        other = {}
        for name in names:
            run = self.run_of(name)
            if run and run["facts"].get("gpus"):
                where = run["facts"].get("partition")
                if where not in partition:
                    other.setdefault(where or "unknown", []).append(name)
        if other:
            report.setdefault("warnings", []).extend(
                f"Using GPU results from partition {where} for {', '.join(outputs)}. "
                f"Requesting {', '.join(partition)} only places new work. For timings, declare the GPU "
                "model, slice and repeat as inputs or submit a named result with --fresh."
                for where, outputs in other.items()
            )

    def collect(self, batch=None, *, confirm_ended=False, set_aside=False):
        """Import active batches or read a named report. For a pool, ``succeeded``
        requires the workers to have ended and all work, including additions, to have succeeded.
        ``confirm_ended`` says that you verified a pool's workers stopped. ``set_aside`` says
        the same of a pool that cannot be collected, and moves its files away.
        """
        confirmed = confirm_ended or set_aside
        with self._batch_lock(only=batch if confirmed else None, confirmed=confirmed):
            return self.batches.collect(self._import, batch, confirm_ended=confirm_ended, set_aside=set_aside)

    def cancel(self, batch):
        """Stop a pool. This works even if Praxic cannot tell what its workers are doing."""
        with self._batch_lock(only=batch):
            return self.batches.cancel(batch)

    @change
    def _import(self, batch, manifest, results):
        """Bind the results of one batch. The graph's half of collection, safe to repeat."""
        report = {"ran": [], "reused": [], "failed": {}, "blocked": [], "unfinished": []}
        runs = {}
        # Inputs first, or a new result would be compared with an input that is still the old one.
        for name in manifest["order"]:
            if twin := manifest["twins"].get(name):
                if twin["of"] in runs:
                    run, made = runs[twin["of"]]
                    report["reused"] += self._bind_all(
                        name, run, {p: made[p] for p in twin["wanted"]}
                    )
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
                made = result["outputs"]
                if result["status"] == "reused":
                    run = result["run"]
                    made = {p: d for p, d in made.items() if p in task["wanted"]}
                else:
                    run = self.record(
                        task["recipe"], result["inputs"], result["outputs"], result["facts"],
                        origin=f"{batch.name}/{name}", finished=result["finished"],
                    )
                bound = self._bind_all(name, run, made)
                if result["status"] == "ran":
                    report["ran"].append(name)
                elif bound:
                    report["reused"] += bound
                runs[name] = run, result["outputs"]
        self._warn_gpu_reuse(report, manifest.get("partition"), report["reused"])
        made = [d for name in manifest["order"] if name in self.records.ops
                and (name in runs or name in manifest["twins"]) for d in self.records.ops[name]["outputs"].values()]
        for key, found in zip(("chosen", "not_followed"), choices.follow(self, made)):
            if found:
                report[key] = found
        return report

    def _bind_all(self, name, run, made):
        """Point results at a run, unless they already have one that fits better.

        Returns the names pointing there, including ones bound by an earlier poll.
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
            if port not in made:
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

    def import_study(self, folder, prefix):
        """Copy another study into this graph, with ``prefix/`` before every name.

        Results, claims and maps keep their meaning, so a withdrawal there or
        here reaches everything that rests on it. Files stay where they are.
        Import again after the other study changed.
        """
        check_name(prefix)
        if self.read_only:
            raise Error("This study was opened read-only")
        self.batches.check_host()
        source = Path(folder) if Path(folder).is_absolute() else self.root / folder
        with Study(source, read_only=True) as other, other.looking():
            if other.root == self.root:
                raise Error("A study cannot import itself")
            if other.batches.active():
                raise Error(f"{other.root} has unfinished batches. Collect them there first")
            rows = list(other.records.data.values())
            runs = {r["name"]: run for r in rows if (run := other.run_of(r["name"]))}
            lacking = set()
            copies = {r["content"] for r in rows if r["content"]}
            for run in runs.values():
                copies |= {split(k)[0] for k in (*run["inputs"].values(), *run["outputs"].values())}
            for key in copies:
                if not self.blobs.has(key):
                    if not other.blobs.has(key):
                        lacking.add(key)
                    elif self.blobs.put_file(other.blobs.path(key)) != key:
                        raise Error(f"A stored copy in {other.root} is damaged. Run praxic verify there")
            with self.edit():
                names = self._import_graph(other, prefix, rows, runs)
        old = [n for n in self.names() if n.startswith(f"{prefix}/") and n not in names]
        return {"imported": prefix, "data": len(names), "copies_missing_there": len(lacking),
                "no_longer_there": sorted(old)}

    def _import_graph(self, other, prefix, rows, runs):
        def renamed(name):
            if name.startswith(TEMPLATE):
                return f"{TEMPLATE}{prefix}/{name.removeprefix(TEMPLATE)}"
            return f"{prefix}/{name}"

        def copied(run):
            """The same operation that happened there, as one that happened here."""
            facts = run["facts"]
            if "project" in facts:  # its proofs are checked there, not here
                facts = {**facts, "project": f"{prefix}: {facts['project']}", "imported": str(other.root)}
            content = [run["recipe"], run["inputs"], run["outputs"], facts]
            return self.record(*content, origin=f"import {digest(dumps([*content, run['finished']]))}",
                               finished=run["finished"])

        for row in rows:
            name = renamed(row["name"])
            if row["kind"] == "template":
                # Removed ones too, but only for good once their operations are here.
                spec = {k: v for k, v in other._spec(row).items() if k not in ("recipe", "deleted")}
                if "chooses" in spec:  # its decisions name things without the prefix
                    spec["scope"] = f"{prefix}/{spec.get('scope', '')}"
                self.records.put_data(name, kind="template", command=json.dumps(spec),
                                      about=row["about"])
                continue
            if row["path"]:
                path = Path(row["path"])
                path = self._stored(other.root / path, path.is_absolute())
                self._put(name, "file", path=path, about=row["about"])
            elif not row["content"]:
                if self._find(name) is None:
                    self._put(name, "file")
            else:
                self._put(name, row["kind"], content=row["content"], lean=row["lean"], about=row["about"])
            if row["withdrawn"]:
                self.records.put_data(name, withdrawn=row["withdrawn"])
        ops = {}
        for op in other.operations():
            inputs, outputs = ({p: renamed(d) for p, d in op[k].items()} for k in ("inputs", "outputs"))
            # Later judgments of the claim look for this name.
            ops[op["name"]] = f"judge:{outputs['claim']}" if op["kind"] == "judgment" else renamed(op["name"])
            does = renamed(op["does"]) if op["kind"] == "execute" else op["does"]
            self._connect(ops[op["name"]], does, inputs, outputs, inline=op.get("inline", ()),
                          chosen=op.get("chosen") and renamed(op["chosen"]))
        for row in rows:
            if row["kind"] == "template":
                command = other._spec(row)
                if command.get("deleted"):
                    mine = self._spec(self.records.data[renamed(row["name"])])
                    spec = {k: v for k, v in mine.items() if k != "recipe"}
                    self.records.put_data(renamed(row["name"]), command=json.dumps({**spec, "deleted": True}))
            elif row["followed"] or (self._find(renamed(row["name"])) or {}).get("followed"):
                self.records.put_data(renamed(row["name"]), followed=choices.renamed(row["followed"], prefix))
        owners = {**ops, **{r["name"]: renamed(r["name"]) for r in rows if r["kind"] == "template"}}
        for there, here in owners.items():
            for one in self.records.rules_of(here):
                self.records.drop_rule(one["id"])
            for one in other.records.rules_of(there):
                self.records.put_rule(**{**one, "id": None, "owner": here, "claim": one["claim"] and renamed(one["claim"]),
                                         "given": {p: renamed(d) for p, d in one["given"].items()}})
        for name, run in runs.items():
            self.bind(renamed(name), copied(run), {p: renamed(c) for p, c in run["because"].items()})
        names = {renamed(r["name"]) for r in rows if r["kind"] != "template"}
        self._require_acyclic(names)
        return names

    # Looking at results --------------------------------------------------------

    def _bindings(self, op):
        """A result with deleted bytes does not replace a failed attempt to restore it."""
        lost = self._without_bytes(op["outputs"].values())
        return {n: None if n in lost else self.data(n)["run"] for n in op["outputs"].values()}

    def _attempt_basis(self, op, bindings):
        return digest(dumps([self.records.op_ids[op["name"]], op["does"], self.recipe(op), self.spec_of(op)["resources"],
                             op["inputs"], op["outputs"], bindings]))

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
                    matches[name] = None
                    continue
                match = matches[name]
                if match["blocked_by"] not in causes:
                    match["blocked_by"] = min(causes)
                batch = matches[match["blocked_by"]]["batch"]
                if batch != match["batch"]:
                    match["cause_batch"] = batch
        return matches

    def _observe(self, report, names, *, progress=None, links=None, states=None, latest=None):
        """Report activity separately from stored results. Label gaps with their known cause."""
        pending = (progress or self.batches.progress()).pending
        if latest is None:
            latest = self.batches.state.failures()
        if not (pending or latest):
            return
        links = links or Links(self)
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

    def _reported_states(self, names):
        """Use collected outcomes for missing results in exports and diagnostics."""
        states = self.states(names)
        if any(state["state"] == NOT_RUN for state in states.values()):
            self._observe({}, names, states=states)
        return states

    def check(self, *names, levels=None):
        """Check collected results independently of work in progress or failed attempts."""
        return self._check(names, levels)

    def _check(self, names, levels, *, progress=None):
        shown = {n: links.known[n] for n, links in self._checked(names, levels)}
        report = {}
        self._observe(report, shown, progress=progress, states=shown)
        return {**self._check_report(shown), **report}

    def trace(self, name, *, levels=None):
        report = super().trace(name, levels=levels)
        if (data := report.get("data")) and (op := self.producer(data)):
            self._show_work(report, op, [data])
        return report

    def _select(self, template, state, inputs, name, *, table=False, report):
        progress = self.batches.progress()
        latest = self.batches.state.failures()
        only = None
        if state in ("pending", "queued", "running"):
            only = {op for op, work in progress.pending.items() if state in ("pending", work["state"])}
        if state in ("failed", "blocked"):
            only = {op for op, entry in latest.items() if ("blocked_by" in entry) == (state == "blocked")}
        names, ops, states = super()._select(template, state if only is None else None, inputs, name,
                                            table=table, only=only)
        selected = [n for op in ops for n in op["outputs"].values()] if table else names
        self._observe(report, selected, states=states, progress=progress, latest=latest)
        if state in ("failed", "blocked", NOT_RUN):
            field = "state" if state == NOT_RUN else "last_outcome"
            names = [n for n in names if states[n].get(field) == state]
            keep = {self.records.makers[n][0] for n in names}
            ops = [op for op in ops if op["name"] in keep]
            for key in ("failures", "blocked", "pending"):
                if visible := {n: item for n, item in report.pop(key, {}).items() if n in keep}:
                    report[key] = visible
        return names, ops, states

    @report_read_errors
    def table(self, template, *, state=None, inputs=None, name=None, fields=()):
        """One row per matching operation. Extract JSON fields with OUTPUT:/pointer."""
        return sweep.table(self, template, state=state, inputs=inputs, name=name, fields=fields)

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

    def save(self, folder, names=None, *, check=False):
        """Write results as ordinary files, or ``check`` files written earlier.

        Relative folders start at the study directory. To use the caller's
        working directory, pass an absolute path such as ``Path("raw").resolve()``.
        Both modes return the destination in ``report["folder"]``.

        ``names`` lists data, or maps data to file names. Omit it for all
        command results. The default adds a file suffix when needed.
        For each datum, ``files`` gives its filename and ``digests`` the
        expected SHA-256 of the exported bytes, also when checking.
        """
        folder = self.root / folder  # an absolute folder stays as it is
        every = names is None
        if every:
            names = [n for n in self.names() if self.data(n)["run"] and self.data(n)["kind"] == "file"]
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
                if target.resolve() in sources or target.exists() and not (now and self.blobs.has(now)):
                    raise Error(f"{target} exists and did not come from this study. Move it away first")
            todo[target] = name, row, key, now
            report["files"][name] = file
            report["digests"][name] = key
        states = self.states([name for name, *_ in todo.values()])
        for target, (name, row, key, now) in todo.items():
            if states[name]["state"] not in FINE:
                report["not_current"].append(name)
            if now is None and check:
                report["missing"].append(name)
            elif now != key and check:
                report["differ"].append(name)
            elif now != key:
                target.parent.mkdir(parents=True, exist_ok=True)
                if row["kind"] == "file":
                    shutil.copyfile(self.path(name), target)
                else:
                    target.write_bytes(self.read(name))
        return report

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
                    **run["facts"],
                    "finished": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(run["finished"])),
                    **({"reused_despite": differs} if differs else {}),
                }
                result["bytes_available"] = self.blobs.has(run["digest"])
        return result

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

    def status(self):
        """Where the study stands, and what to do next."""
        bare = [self._brief(row) for name, row in sorted(self.records.data.items())
                if row["kind"] == "claim" and not row["withdrawn"] and not self.producer(name)]
        progress = self.batches.progress()
        unreadable, pools = progress.unreadable, progress.pools
        check = self._check((), None, progress=progress)
        running = sorted([*pools, *unreadable])
        steps = [f"praxic collect {name}" for name in self.batches.unreported()]
        remote = {name: info["remote_host"] for name, info in pools.items() if "remote_host" in info}
        warnings = [warning for info in pools.values() for warning in info.get("worker_conflicts", ())]
        if remote:
            warnings.append(f"Remote progress of {', '.join(remote)} may lag. Delayed files or a recent worker "
                            "exit can make queued and running counts inaccurate. Verify on the host running the pool.")
            steps = [f"manage local pool {name} on {host}. Process status cannot be verified here"
                     for name, host in remote.items()]
        elif unreadable:
            steps = [f"Collect {name} with the version that submitted it" for name in progress.incompatible]
            if len(unreadable) > len(steps):
                steps.append("Retry status when all pool files are visible")
        elif running:
            steps.append("praxic collect")
        if any(info["running"] for info in pools.values()):
            warnings.append("Operation states are sampled during a scan. Running counts can exceed the core count. "
                            "Use run.started and run.seconds to check simultaneous use.")
        proofs = {}  # what a run cannot bring up to date
        for name, entry in check["problems"].items():
            op = self.producer(name)
            if op and op["kind"] == "lean" and entry["state"] == OUT_OF_DATE:
                proofs[name] = self.run_of(name)["facts"]
        if not running and any(entry["state"] in (OUT_OF_DATE, NOT_RUN, UNFOLLOWED, "failed", "blocked") and name not in proofs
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
        """Check stored digests and the presence of declared source files."""
        copies = {r["content"]: name for name, r in self.records.data.items() if r["content"]}
        sources, missing = {}, {}
        for name in self.names():
            path = self.data(name)["path"]
            if path:
                sources[name] = path
                if not (self.root / path).is_file():
                    missing[name] = path
            if run := self.run_of(name):
                copies.setdefault(run["digest"], name)
                for port, ref in run["inputs"].items():
                    copies.setdefault(split(ref)[0], f"{port} of {name}")
        damaged, deleted = [], []
        for key, name in copies.items():
            path = self.blobs.path(key)
            if not path.exists():
                deleted.append(name)
            elif hash_file(path) != key:
                damaged.append({"data": name, "copy": str(path)})
        return {"intact": not damaged, "complete": not deleted and not missing,
                "checked": len(copies) - len(deleted), "damaged": damaged, "deleted": deleted,
                "sources": sources, "missing_sources": missing}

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

    def _no_batches(self, how):
        if active := self.batches.active():
            raise Error(f"{how} the unfinished batches first: {', '.join(p.name for p in active)}")

    @_batch_change
    def drop(self, *names):
        """Delete the bytes of results. Their place in the graph and their digests stay."""
        self._no_batches("Collect")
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
        size = 0
        for path in map(self.blobs.path, keys):
            size += path.stat().st_size if path.exists() else 0
            path.unlink(missing_ok=True)
        return {"dropped": list(names), "bytes": size}

    @_batch_change
    def clean(self):
        """Forget runs that no result comes from, and copies that no run or data mentions."""
        self._no_batches("Collect or cancel")
        with self.edit():
            runs = self.records.drop_unused_runs()
            keep = {r["content"] for r in self.records.data.values() if r["content"]}
            for name in self.names():
                if run := self.run_of(name):
                    keep |= {split(k)[0] for k in (*run["inputs"].values(), *run["outputs"].values())}
            freed = 0
            for path in self.blobs.directory.glob("*"):
                if path.name not in keep and not _being_written(path):
                    freed += path.stat().st_size
                    path.unlink()
        return {"runs": runs, "bytes": freed}


class _Work(NamedTuple):
    """What can start now."""
    plan: dict
    commands: tuple
    waits: dict  # {operation: the one under way that does the same work}
    fails: dict  # {operation: the one that did the same work and failed}


class _Rounds:
    """One report for a run, which starts another batch whenever a decision asks for more."""

    def __init__(self, warnings):
        self.report = {"ran": [], "reused": [], "failed": {}, "blocked": [], "unfinished": [], "unchanged": None,
                       **({"warnings": warnings} if warnings else {})}
        self.parts = []
        self.tried, self.lost = set(), set()  # operations of earlier rounds, and those without a result

    def plan(self, plan):
        self._add(plan, reused=sorted(plan["reused"]))
        if self.report["unchanged"] is None:
            self.report["unchanged"] = plan["unchanged"]

    def same(self, fails):
        """These would only repeat a command that failed in an earlier round."""
        self.report["blocked"] = list(dict.fromkeys([*self.report["blocked"], *fails]))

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
            elif key in ("failed", "logs", "operations", "executions", "work_files", "additions"):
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

    def _add(self, part, *, reused):
        self.report["reused"] = list(dict.fromkeys([*self.report["reused"], *reused]))
        for name, choice in part.get("chosen", {}).items():
            self.report.setdefault("chosen", {})[name] = choice


def _name_logs(report, archive):
    if archive and "logs" in report:
        report["logs"] = {n: [f"{archive}/{p}" for p in paths] for n, paths in report["logs"].items()}


def _being_written(path):
    """Whether another process may still be writing this copy. After a day it is a leftover."""
    try:
        return path.name.startswith(".new-") and time.time() - path.stat().st_mtime < 86400
    except FileNotFoundError:
        return True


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
