"""Declare work, run what is needed, and reuse what was already computed."""

import fcntl
import json
import os
import re
import shlex
import shutil
import sqlite3
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from . import lean
from .graph import (
    FINE,
    NOT_RUN,
    OUT_OF_DATE,
    REVIEW,
    TEMPLATE,
    Graph,
    Links,
    change,
    check_name,
    consistent,
    exact,
    split,
)
from .store import Error, argument, digest, dumps, hash_file
from .workers import engine

_HOLE = engine.HOLE
_PLAIN = re.compile(r"[\w.+@%=,:][\w.+@%=,:-]*")
_RESOURCES = {"cores": 1, "memory": 0, "gpus": 0, "nodes": 1, "ranks": 1, "seconds": 3600}
_SHELL_OPERATORS = {"&&", "||", ";", "|", "|&", "&", "&>", "&>>"}
_REDIRECTION = re.compile(r"[0-9]*(?:>|>>|<|<<|<<<|<<-|<>|>\||[<>]&(?:[0-9]+|-)?)")


def open_study(root=".", *, create=False):
    return Study(root, create=create)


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


class Text(NamedTuple):
    """Literal contents for one input. An ordinary string names existing data."""

    contents: str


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


@contextmanager
def _batch_lock(study, *, wait=False):
    """Protect the batch directories across planning, registration and collection."""
    if study.records.db.in_transaction:
        raise Error("Change batches and stored files outside study.edit(). Only graph edits roll back")
    with (study.home / "batches.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise Error("Busy: another process is updating batches in this study. Try again") from None
        study.records.refresh(now=True)
        yield


def _batch_change(method):
    @wraps(method)
    def locked(self, *args, **kwargs):
        with _batch_lock(self):
            return method(self, *args, **kwargs)
    return locked


@consistent
class Study(Graph):
    # Execute ----------------------------------------------------------------

    @change
    def template(self, name, command, *, outputs, inputs=None, resources=None, env=(), about=""):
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
        does not mention keeps its literal name. Older templates keep their
        bare names on redeclaration. See ``plan()`` for the actual files.
        ``inputs`` lists what the command needs without naming it, as
        ``{input: file name}``. Give None instead of a file name for an input
        that only tells runs apart, like a repetition. The command never sees it.

        An input whose name ends in a slash, like ``parts/``, is a folder of
        any number of files. The command sees the folder's name.
        """
        check_name(name)
        argv = _arguments(command)
        if not argv:
            raise Error("Empty command")
        outputs = dict(outputs) if isinstance(outputs, dict) else dict.fromkeys(outputs)
        if not outputs:
            raise Error("An operation needs at least one output")
        previous = self.records.data.get(TEMPLATE + name)
        old = self._spec(previous) if previous else {}
        ports, files, automatic = self._parameters(argv, outputs, old)
        for port, file in (inputs or {}).items():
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
            # Keep the bare names used by older study scripts on redeclaration.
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
        spec, marks = self.template_spec(template), {}
        inputs = _unmark(self._unfold(spec, _unmark(inputs or {}, marks)), marks)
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
                if not isinstance(source, str):
                    contents = source.contents if isinstance(source, Text) else source
                    key = f"{name}.{port}"
                    row = self._find(key)
                    if row and not (prev and port in prev.get("inline", ()) and prev["inputs"][port] == key
                                    and row["kind"] == "file" and row["content"]):
                        raise Error(f"{key!r} already exists. Use {port}={key} to share it, "
                                    "or choose a different operation name")
                    inputs[port] = self.value(key, contents)
                    inline.append(port)
                self._check_source(template, spec, port, self.data(inputs[port]))
            made = {}
            for port in spec["outputs"]:
                made[port] = outputs.get(port, f"{name}.{port}")
                if self._find(made[port]) is None:
                    self._put(made[port], "file")
                elif self.data(made[port])["kind"] != "file":
                    raise Error(f"{made[port]!r} is not a file, so {template!r} cannot produce it")
            op = self._connect(name, TEMPLATE + template, inputs, made, inline=inline)
            self._write_marks(name, marks)
            if prev is None or prev["inputs"] != inputs or prev["outputs"] != made:
                self._require_acyclic(made.values())
            self._layout(op, spec)
        return {"operation": name, "inputs": inputs, "outputs": made}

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
        given = dict(inputs or {})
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
            inputs = {"reasoning": why, **{e: e for e in evidence}}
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
        states = self.states([r["name"] for r in inputs.values()])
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
                        table[_key(run["inputs"], skip)] = run, run["outputs"][output]
            if found := table.get(_key(wanted, skip)):
                return found
        return None

    def plan(self, *targets, fresh=False):
        """The operations that ``run`` would run and the results it would reuse. Changes nothing."""
        plan = self._plan(*targets, fresh=fresh)
        report = {"run": [op["name"] for op in plan["run"]], "reused": sorted(plan["reused"])}
        if plan["run"]:
            report["work_files"] = {op["name"]: self._layout(op, self.spec_of(op))[0]
                                    for op in plan["run"]}
        return self._warn_settings(report, plan["available"], reuse=plan["reused"])

    def _goals(self, targets, links=None):
        """The named results. For a claim, the results that its evidence consists of."""
        links = links or Links(self)
        goals, seen, todo = [], set(), [self.data(t)["name"] for t in reversed(targets)]
        while todo:
            if (key := todo.pop()) in seen:
                continue
            seen.add(key)
            op = self.producer(key)
            if op and op["kind"] == "execute":
                goals.append(key)
            elif op:
                todo += sorted(links.above(key), key=lambda n: self.data(n)["rank"], reverse=True)
        return goals

    def _plan(self, *targets, fresh=False):
        """Find every result that can be reused, and which operations must run."""
        if fresh and not targets:
            raise Error("Name what to run afresh")
        links = Links(self)
        if targets:
            goals = self._goals(targets, links)
        else:
            goals = [d for op in self.operations("execute") for d in op["outputs"].values()]
        order = self._order(self._upstream(goals, links), links) if goals else []
        index, rerun = {}, {}
        while True:
            settled, found = self._settle(order, rerun, index, set(goals) if fresh else (), links)
            needed, demanded = self._needed(order, goals, settled, restore=bool(targets))
            # One command makes all outputs of an operation, and all of them
            # will come from the new run. So none counts as settled before it.
            stale = [
                op for op in needed.values()
                if any(settled.get(d) for d in op["outputs"].values())
            ]
            if not stale:
                break
            rerun |= {op["name"]: op for op in stale}
        commands = {op["name"] for k in order if (op := self.producer(k)) and op["kind"] == "execute"}
        changed = {self.producer(k)["name"] for k in found}
        wanted = {
            op["name"]: [p for p, d in op["outputs"].items() if d in demanded]
            for op in needed.values()
        }
        return {
            "run": list(needed.values()),
            "wanted": wanted,
            "reused": found,
            "available": [k for k in order if settled.get(k)],
            "unchanged": len(commands - changed - needed.keys()),
            "fresh": {self.producer(k)["name"] for k in goals if fresh and self.producer(k)},
        }

    def _settle(self, order, rerun, index, fresh, links):
        """The digest each data will have if it needs no run, and the runs to take it from."""
        settled, found = {}, {}
        for key in order:
            op = self.producer(key)
            if op is None or op["kind"] != "execute":
                settled[key] = links.digest(key)
                continue
            settled[key] = None
            if op["name"] in rerun or key in fresh:
                continue
            edges, own, source = links.edges(key), self.own_names(op), op["inputs"]
            now = {e.port: exact(settled[e.input], own.get(e.port)) for e in edges}
            # What a claim was made for must also stay the same in this run.
            ignored = frozenset(e.port for e in edges if e.ignored and all(
                settled[source[p]] == links.digest(source[p]) for p in e.given))
            if any(now[p] is None for p in now.keys() - ignored):
                continue
            recipe, run = self.recipe(op), self.run_of(key)
            if (
                run
                and run["recipe"] == recipe
                and _key(run["inputs"], ignored) == _key(now, ignored)
            ):
                settled[key] = run["digest"]
            elif hit := self._reusable(recipe, op["port"], now, ignored, index):
                run, settled[key] = hit
                found[key] = run["id"], self._excuses(edges, ignored, now, run["inputs"])
        return settled, found

    @staticmethod
    def _excuses(edges, ignored, now, used):
        """{input: claim} for each input that a run had different from what the graph asks for."""
        return {e.port: e.follows for e in edges
                if e.port in ignored and now[e.port] != used.get(e.port)}

    def _plan_and_reuse(self, *targets, fresh=False):
        """Make a plan and point results at the runs it found, all for one state of the graph."""
        plan, loads = self._plan(*targets, fresh=fresh), self.records.loads
        with self.edit():
            if self.records.loads != loads:  # someone changed it since, perhaps a claim that allowed a run
                plan = self._plan(*targets, fresh=fresh)
            for name, (run, because) in plan["reused"].items():
                self.bind(name, run, because)
        return plan

    def _needed(self, order, goals, settled, restore):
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

    def _tasks(self, plan):
        """Turn operations into commands on stored copies and on each other's outputs.

        Returns the commands, earlier results they may turn out to repeat, and
        ``{operation: other}`` for operations that need only what another makes.
        """
        running = {op["name"] for op in plan["run"]}
        tasks, reuse, same, twins, links = [], {}, {}, _Twins(), Links(self)
        for op in plan["run"]:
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
                    ref = {"task": same.get(maker, maker), "output": source["port"]}
                else:
                    ref = {"blob": self._keep(row)}
                    fixed[port] = exact(ref["blob"], own.get(port))
                if port in files:
                    stage[files[port]] = ref
                elif spec["inputs"].get(port) == "value":
                    values[port] = {**ref, "name": row["name"]}
                counted[port] = {**ref, "name": own.get(port)}
            recipe = self.recipe(op)
            if op["name"] not in plan["fresh"] and (twin := twins.find(recipe, counted, frozenset(ignored))):
                same[op["name"]] = twin
                continue
            twins.add(op["name"], recipe, counted)
            resources = {
                key: self._amount(op, amount) if isinstance(amount, str) else amount
                for key, amount in {**_RESOURCES, **spec["resources"]}.items()
            }
            program = engine.fill(spec["argv"][0], names)
            if program not in stage:
                program = self._program(op, program)
            tasks.append({
                "name": op["name"], "program": program, "argv": spec["argv"],
                "names": names, "values": values, "stage": stage,
                "outputs": spec["outputs"], "inputs": counted, "ignored": sorted(ignored),
                "wanted": wanted, "fresh": op["name"] in plan["fresh"],
                "recipe": recipe, "resources": resources, "env": spec.get("env", {}),
            })
            if fixed.keys() != counted.keys():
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
        return tasks, reuse, same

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

    def run(self, *targets, fresh=False, cores=None, memory=None):
        """Bring results up to date on this machine. Runs only what is needed.

        ``fresh`` runs the operations behind the named targets even if an
        earlier result fits. Use it to test whether a result repeats. Naming a
        result also brings back its bytes if they were deleted.

        ``ran`` lists operations and ``reused`` lists results. ``unchanged``
        counts the operations that already had what the graph asks for.
        """
        with _batch_lock(self):
            warnings = self._auto_collect()
        plan = self._plan_and_reuse(*targets, fresh=fresh)
        loads = self.records.loads
        with _batch_lock(self):
            if self.records.loads != loads:
                plan = self._plan_and_reuse(*targets, fresh=fresh)
            self._restore_inputs(targets)
            if plan["run"]:
                batch = self._batch(plan)
                owner = engine.register_launcher(batch)
        report = {"ran": [], "reused": sorted(plan["reused"]), "failed": {}, "blocked": [], "unfinished": [],
                  "unchanged": plan["unchanged"]}
        if warnings:
            report["warnings"] = warnings
        if plan["run"]:
            try:
                start = time.monotonic()
                engine.work(batch, cores=cores, memory=memory)
                report["seconds"] = round(time.monotonic() - start, 3)
                report["at_once"] = _most_at_once(engine.results(batch).values())
            finally:
                with _batch_lock(self, wait=True):
                    owner.unlink()
                    part = self._import(batch)
                    if part["failed"] or part["unfinished"]:
                        self._archive(batch, part)
                        report["archive"] = part["archive"]
                    else:
                        shutil.rmtree(batch)
            for key in ("ran", "reused"):
                report[key] = [*report[key], *part[key]]
            report.update({k: part[k] for k in ("failed", "blocked", "unfinished")})
            if "work_files" in part:
                report["work_files"] = part["work_files"]
        self.records.refresh(now=True)
        names = targets or [d for op in self.operations() for d in op["outputs"].values()]
        state = self.check(*names) if names else {"current": True, "problems": {}}
        if state.get("warnings"):
            report.setdefault("warnings", []).extend(state["warnings"])
        if "archive" in report:
            self._reported(batch.name)
        return {**report, "current": state["current"], "problems": state["problems"]}

    def _restore_inputs(self, targets):
        """Copy files and values again whose stored copy was deleted."""
        for key in self._goals(targets):
            run, inputs = self.run_of(key), self.inputs(self.producer(key))
            for port, row in inputs.items():
                if run and not self.producer(row["name"]):
                    used, _ = split(run["inputs"].get(port))
                    if used and not self.blobs.has(used) and self.digest_of(row) == used:
                        self._keep(row)

    def _batch(self, plan, *, partition=None):
        names = {op["name"] for op in plan["run"]}
        for other in engine.batches(self.home):  # collect() left only the live ones
            if both := names.intersection(engine.load(other)["order"]):
                raise Error(
                    f"Batch {other.name} is still working on {', '.join(sorted(both))}. "
                    "Collect it later, or cancel it"
                )
        tasks, reuse, same = self._tasks(plan)
        twins = {name: {"of": twin, "wanted": plan["wanted"][name]} for name, twin in same.items()}
        self.records.require_current()
        return engine.create(
            self.home, tasks, reuse, twins=twins, order=[op["name"] for op in plan["run"]],
            path=os.environ.get("PATH", os.defpath), partition=partition,
        )

    @_batch_change
    def submit(self, *targets, jobs=1, fresh=False, partition=None, **allocation):
        """Run on Slurm. The project must be on a filesystem the nodes share.

        Each job is a worker that takes operations until none are left. Call
        ``collect`` for the results. See ``slurm.submit`` for the options.
        """
        from .workers import slurm

        slurm.check_extra(allocation.get("extra", ()))
        warnings = self._auto_collect()
        plan = self._plan_and_reuse(*targets, fresh=fresh)
        report = {"batch": None, "reused": sorted(plan["reused"]), "jobs": [],
                  "unchanged": plan["unchanged"]}
        if warnings:
            report["warnings"] = warnings
        self._warn_settings(report, plan["available"])
        self._warn_gpu_reuse(report, partition, plan["available"])
        if not plan["run"]:
            return report
        batch = self._batch(plan, partition=partition)
        try:
            ids = slurm.submit(batch, jobs=jobs, partition=partition, **allocation)
        except BaseException as exc:
            known = slurm.jobs_of(batch)
            if known and isinstance(exc, Error):
                raise Error(f"{exc}. Already submitted {', '.join(known)}. "
                            f"Run praxic collect {batch.name}") from None
            if not known and not (batch / "submitting.json").exists():
                shutil.rmtree(batch)
            raise
        return {
            **report, "batch": batch.name,
            "operations": [op["name"] for op in plan["run"]],
            "jobs": ids,
        }

    def _warn_gpu_reuse(self, report, partition, names):
        """A queue choice cannot tell us whether two measurements are comparable."""
        if not partition:
            return
        other = {}
        for name in names:
            run = self.run_of(name)
            if run and run["facts"].get("gpus"):
                where = run["facts"].get("partition")
                if where != partition:
                    other.setdefault(where or "unknown", []).append(name)
        if other:
            report.setdefault("warnings", []).extend(
                f"Using GPU results from partition {where} for {', '.join(outputs)}. "
                f"Requesting {partition} only places new work. For timings, declare the GPU "
                "model, slice and repeat as inputs or submit a named result with --fresh."
                for where, outputs in other.items()
            )

    @_batch_change
    def collect(self, batch=None, *, confirm_ended=False):
        """Import active batches or read the saved report of a named, ended batch."""
        if confirm_ended and batch is None:
            raise Error("Name the batch whose submission you checked")
        reports = self._collect(batch, confirm_ended=confirm_ended)
        if batch is not None:
            for marker in self._unreported():
                if marker.parent.name != batch:
                    reports[marker.parent.name] = self._saved_report(marker.parent / "report.json")
        for name, result in reports.items():
            if "archive" in result and _incomplete(result):
                self._reported(name)
        return reports

    _after_output = None

    def _unreported(self):
        return sorted((self.home / "history").glob("*/unreported"))

    def _reported(self, name):
        """For the CLI, wait until the report or error is actually printed."""
        marker = self.home / "history" / name / "unreported"
        if self._after_output is None:
            marker.unlink(missing_ok=True)
        else:
            self._after_output.append(marker)

    def _auto_collect(self):
        reports = self._collect()
        problems = [name for name, r in reports.items() if _problem(r)]
        notices = [f"Submission of {r['unconfirmed']} is uncertain. Run praxic collect {name}"
                   for name, r in reports.items() if "unconfirmed" in r]
        if problems:
            commands = ", ".join(f"praxic collect {name}" for name in problems)
            notices.append(f"Earlier work failed or ended early. See {commands}")
        if notices:
            for name in problems:
                if "archive" in reports[name]:
                    self._reported(name)
            raise Error(". ".join([*notices, "No new work started"]))
        return [f"Batch {name}: {warning}" for name, r in reports.items() for warning in r.get("warnings", [])]

    def _collect(self, selected=None, *, confirm_ended=False):
        from .workers import slurm

        if selected is not None:
            if not selected or Path(selected).name != selected or selected == "..":
                raise Error(f"Invalid batch name {selected!r}")
            saved = self.home / "history" / selected / "report.json"
            if saved.is_file():
                return {selected: self._saved_report(saved)}
        batches = engine.batches(self.home)
        # Older submitters could race. Never let directory order choose a measurement.
        owners = {}
        for batch in batches:
            for name in engine.load(batch)["order"]:
                if name in owners:
                    raise Error(
                        f"Both batches {owners[name]} and {batch.name} contain {name!r}. "
                        "Nothing collected. After the jobs end, inspect both batches and "
                        "move one out of .praxic/batches before collecting"
                    )
                owners[name] = batch.name
        targets = [b for b in batches if selected is None or b.name == selected]
        report = {}
        if selected is None:
            for marker in self._unreported():
                report[marker.parent.name] = self._saved_report(marker.parent / "report.json")
        try:
            statuses = slurm.status(targets, confirm_ended=confirm_ended)
        except Error as exc:
            if report:
                raise _collection_error(None, report, exc) from None
            raise
        for batch, (live, pending) in statuses.items():
            try:
                running = bool(live or pending) or engine.busy(batch)
                if confirm_ended and running:
                    raise Error(f"Batch {batch.name} still has active or unconfirmed jobs")
                report[batch.name] = part = {
                    **self._import(batch), "jobs": live, "job_ids": slurm.jobs_of(batch), "running": running,
                }
                slurm.add_submission_details(batch, part)
            except (Error, OSError, json.JSONDecodeError, sqlite3.OperationalError) as exc:
                raise _collection_error(batch, report, exc) from None
            if pending:
                part["unconfirmed"] = pending
                part.setdefault("warnings", []).append(
                    f"Slurm has not confirmed submission of {pending}. Check squeue and sacct. "
                    f"Only after ruling out live jobs, use praxic collect {batch.name} --confirm-ended"
                )
        # Do not let an error importing a later batch hide an earlier failure
        # on retry. Completed imports can safely be replayed.
        for batch in targets:
            part = report[batch.name]
            if not part["running"]:
                if confirm_ended:
                    part["confirmed_ended"] = True
                try:
                    self._archive(batch, part)
                except OSError as exc:
                    raise _collection_error(batch, report, exc) from None
        if selected is not None and not report:
            raise Error(f"There is no batch {selected!r}")
        return report

    def _saved_report(self, saved):
        report = json.loads(saved.read_text())
        # A previous collector could already have archived an uncertain run.
        # Add the warning on read, without rewriting the saved evidence.
        if (saved.parent / "manifest.json").is_file():
            manifest = engine.load(saved.parent)
            self._warn_old_batch(report, manifest)
        return report

    def _warn_old_batch(self, report, manifest):
        if "format" in manifest:
            return
        for name, task in manifest["tasks"].items():
            if not task.get("env"):
                continue
            op = self.records.ops.get(name)
            if op:
                for output in op["outputs"].values():
                    if name in report["ran"] or output in report["reused"]:
                        self._warn_unrecorded(report, output, task["env"])
            elif name in report["ran"]:
                report.setdefault("warnings", []).append(
                    f"An older worker did not record the environment for removed operation {name}. "
                    "Restore its declaration and repeat its results with --fresh"
                )

    def _archive(self, batch, report):
        """Publish the report together with the original logs and worker results."""
        destination = self.home / "history" / batch.name
        destination.parent.mkdir(exist_ok=True)
        report["archive"] = str(destination.relative_to(self.root))
        saved = {"jobs": {}, "job_ids": [], "running": False, **report}
        (batch / "report.json").write_text(dumps(saved))
        if _incomplete(report):
            # Mark it first. A crash before rename leaves an active batch,
            # one after rename leaves a report for the next collector.
            (batch / "unreported").touch()
        batch.rename(destination)

    @_batch_change
    def cancel(self, batch):
        from .workers import slurm

        folder = self.home / "batches" / batch
        if folder not in engine.batches(self.home):
            raise Error(f"There is no batch {batch!r}")
        engine.cancel(folder)
        slurm.cancel(folder)
        return {"cancelled": batch}

    def _import(self, batch):
        manifest = engine.load(batch)
        results = engine.results(batch)
        report = {"ran": [], "reused": [], "failed": {}, "blocked": [], "unfinished": []}
        runs = {}
        # Inputs first, or a new result would be compared with an input that is still the old one.
        for name in manifest["order"]:
            if twin := manifest["twins"].get(name):
                if twin["of"] in runs:
                    run, made = runs[twin["of"]]
                    with self.edit():
                        report["reused"] += self._bind_all(
                            name, run, {p: made[p] for p in twin["wanted"]}
                        )
                else:
                    kind = "unfinished" if twin["of"] in report["unfinished"] else "blocked"
                    report[kind].append(name)
                continue
            task, result = manifest["tasks"][name], results.get(name)
            if result is None:
                report["unfinished"].append(name)
            elif result["status"] == "blocked":
                report["blocked"].append(name)
            elif result["status"] == "failed":
                report["failed"][name] = {k: result[k] for k in ("error", "log") if result.get(k)}
                report.setdefault("work_files", {})[name] = task["names"]
            else:
                made = result["outputs"]
                with self.edit():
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
        self._warn_old_batch(report, manifest)
        self._warn_settings(report, report["reused"])
        self._warn_gpu_reuse(report, manifest.get("partition"), report["reused"])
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
            if (
                old is None
                or not self.differences(out, op, new, links)
                or self.differences(out, op, old, links)
            ):
                edges = links.edges(out)
                now = {e.port: exact(links.digest(e.input), own.get(e.port)) for e in edges}
                self.bind(out, run, self._excuses(edges, {e.port for e in edges if e.ignored}, now, new["inputs"]))
                bound.append(out)
        return bound

    # Lean -------------------------------------------------------------------

    def lean_export(self, folder, names, *, imports=()):
        """Write results and claims as a Lean module. See ``lean.export``."""
        return lean.export(self, folder, names, imports=imports)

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
        source = Path(folder) if Path(folder).is_absolute() else self.root / folder
        with Study(source) as other, other.looking():
            if other.root == self.root:
                raise Error("A study cannot import itself")
            if engine.batches(other.home):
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
            self._connect(ops[op["name"]], does, inputs, outputs, inline=op.get("inline", ()))
        for row in rows:
            if row["kind"] == "template":
                self.records.put_data(renamed(row["name"]), command=row["command"])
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

    def read(self, name):
        """The bytes of any data."""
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
        """A file with the bytes of a result, checked, to open or map without loading it.

        Do not change it. For a declared file this is the file itself.
        """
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

        ``names`` lists data, or maps data to file names. By default all
        results of commands are saved under their own names.
        """
        folder = self.root / folder  # an absolute folder stays as it is
        every = names is None
        if every:
            names = [n for n in self.names() if self.data(n)["run"] and self.data(n)["kind"] == "file"]
        if not isinstance(names, dict):
            names = {n: None for n in names}
        report = {"folder": str(folder), "files": {}, "differ": [], "missing": [], "not_current": []}
        sources = {(self.root / r["path"]).resolve() for r in self.records.data.values() if r["path"]}
        todo = {}
        for name, file in names.items():
            row = self.data(name)
            if file is None:
                file = _with_suffix(name, PurePosixPath(self.own_file_name(row) or "").suffix)
            target, key = folder / _file_name(file), self.digest_of(row)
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

    def show(self, name):
        """Everything recorded about one piece of data, operation or template."""
        row = self._find(name)
        if row is None:
            if TEMPLATE + name in self.records.data:
                return {"template": self.template_spec(name)}
            op = self._operation(name)
            run = self.run_of(op["outputs"]["claim"]) if op["kind"] == "judgment" else None
            return {
                "operation": name,
                "kind": op["kind"],
                **({"template": self.template_spec(op["does"].removeprefix(TEMPLATE))}
                   if op["kind"] == "execute" else {}),
                **({"who": run["facts"]["who"]} if run else {}),
                "inputs": op["inputs"],
                "outputs": op["outputs"],
            }
        op = self.producer(name)
        result = {"data": name, "kind": row["kind"], **self.states([name])[name]}
        if row["content"]:
            result["contents"] = self.contents(row)
        for field in ("path", "lean", "about"):
            if row[field]:
                result[field] = row[field]
        result["digest"] = self.digest_of(row)
        result["used_by"] = sorted(self.records.users.get(name, ()))
        if op:
            result["from"] = op["name"]
            if run := self.run_of(name):
                differs = self._ignored_differences(name, run)
                result["run"] = {
                    "inputs": {p: self._show_digest(split(d)[0]) for p, d in run["inputs"].items()},
                    **run["facts"],
                    "finished": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(run["finished"])),
                    **({"reused_despite": differs} if differs else {}),
                }
                # Older workers measured the same single-process maximum.
                if "peak_memory" in result["run"]:
                    result["run"]["max_process_rss_mib"] = result["run"].pop("peak_memory")
                result["bytes_available"] = self.blobs.has(run["digest"])
        return self._warn_settings(result, [name])

    def status(self):
        """Where the study stands, and what to do next."""
        check = self.check()
        bare = [a for a in self.assumptions() if a["kind"] == "claim" and "withdrawn" not in a]
        running = [b.name for b in engine.batches(self.home)]
        steps = []
        if running:
            steps.append("praxic collect")
        proofs = {}  # what a run cannot bring up to date
        for name, entry in check["problems"].items():
            op = self.producer(name)
            if op and op["kind"] == "lean" and entry["state"] == OUT_OF_DATE:
                proofs[name] = self.run_of(name)["facts"]
        if any(entry["state"] in (OUT_OF_DATE, NOT_RUN) and name not in proofs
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
            "running": running, "check": check, "unsupported_claims": bare, "next": steps,
        }

    def compare(self, a, b):
        """Where two results come from different steps or inputs. Follows real inputs."""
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
        report = {"intact": not damaged, "complete": not deleted and not missing,
                  "checked": len(copies) - len(deleted), "damaged": damaged, "deleted": deleted,
                  "sources": sources, "missing_sources": missing}
        return self._warn_settings(report, self.names())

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

    @_batch_change
    def drop(self, *names):
        """Delete the bytes of results. Their place in the graph and their digests stay."""
        if engine.batches(self.home):
            raise Error("Collect unfinished batches before dropping stored copies")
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
        if engine.batches(self.home):
            raise Error("Collect or cancel the unfinished batches first")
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


def _incomplete(report):
    return report["failed"] or report["blocked"] or report["unfinished"]


def _problem(report):
    return report["failed"] or report["blocked"] or (not report["running"] and report["unfinished"])


def _collection_error(batch, reports, exc):
    message = f"Cannot collect batch {batch.name}: {exc}" if batch else str(exc)
    problems = [name for name, r in reports.items() if _problem(r)]
    if problems:
        message += ". Work failed or ended early. See " + ", ".join(f"praxic collect {name}" for name in problems)
    for name, r in reports.items():
        if "unconfirmed" in r:
            message += f". Submission of {r['unconfirmed']} is uncertain. Run praxic collect {name}"
    return Error(message)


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


def _key(inputs, ignored):
    return dumps({p: d for p, d in inputs.items() if p not in ignored})


class _Twins:
    """Finds a command of the same batch that differs only in ignored inputs."""

    def __init__(self):
        self.tasks = {}  # recipe -> [(name, inputs)]
        self.index = {}  # recipe -> {ignored: {key: name}}

    def add(self, name, recipe, inputs):
        self.tasks.setdefault(recipe, []).append((name, inputs))
        for ignored, table in self.index.setdefault(recipe, {}).items():
            table.setdefault(_key(inputs, ignored), name)

    def find(self, recipe, inputs, ignored):
        tables = self.index.setdefault(recipe, {})
        if ignored not in tables:
            tables[ignored] = table = {}
            for name, other in self.tasks.get(recipe, ()):
                table.setdefault(_key(other, ignored), name)
        return tables[ignored].get(_key(inputs, ignored))
