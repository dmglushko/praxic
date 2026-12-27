"""Declare work, run what is needed, and reuse what was already computed."""

import json
import os
import re
import shlex
import shutil
import time
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from . import engine, lean
from .graph import (
    FINE,
    NOT_RUN,
    OUT_OF_DATE,
    REVIEW,
    Graph,
    check_name,
)
from .links import Links
from .store import Error, argument, digest, dumps, hash_file

_HOLE = engine.HOLE
_PLAIN = re.compile(r"[\w.+@%=,:][\w.+@%=,:-]*")
_RESOURCES = {"cores": 1, "memory": 0, "gpus": 0, "nodes": 1, "ranks": 1, "seconds": 3600}


def open_study(root=".", *, create=False):
    return Study(root, create=create)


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
    for file, port in owner.items():
        for parent in PurePosixPath(file).parents:
            if other := owner.get(str(parent)):
                raise Error(f"{port!r} would be the file {file!r}, inside {other!r}. "
                            "Give one of them another name in the template")


def _with_suffix(name, suffix):
    return name if name.endswith(suffix) else name + suffix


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


class Study(Graph):
    # Execute ----------------------------------------------------------------

    def template(self, name, command, *, outputs, inputs=None, resources=None, about=""):
        """Describe how to run something, without saying on what.

        ``command`` is what you would type in a terminal, with ``{name}`` for
        each output. For each input, say how the command gets it:

        ``{name:path}``       a file called ``name``. Only its contents count
        ``{name:path=FILE}``  a file called FILE. Only its contents count
        ``{name:path:own}``   a file with its own name, which counts too
        ``{name:value}``      the contents as text

        No shell interprets the command.

        ``outputs`` names the files it creates: a list, or ``{output: file
        name}``. ``inputs`` lists what the command needs without naming it, as
        ``{input: file name}``. Give None instead of a file name for an input
        that only tells runs apart, like a repetition. The command never sees it.

        An input whose name ends in a slash, like ``parts/``, is a folder of
        any number of files. The command sees the folder's name.
        """
        check_name(name)
        argv = shlex.split(command) if isinstance(command, str) else list(command)
        if not argv:
            raise Error("Empty command")
        if not isinstance(outputs, dict):
            outputs = {o: o for o in outputs}
        if not outputs:
            raise Error("An operation needs at least one output")
        ports, files = self._parameters(argv, outputs)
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
        with self.edit():
            for op in self._all("SELECT * FROM operation WHERE template = ?", name):
                used = {_slot(ports, p) for p in self.inputs(op["id"])}, self.outputs(op["id"]).keys()
                if used[0] != ports.keys() or not used[1] <= outputs.keys():
                    raise Error(f"{op['name']!r} uses other inputs or outputs of {name!r}")
            self.db.execute(
                "INSERT INTO template VALUES (?, ?, ?, ?, ?, ?, ?, 0) ON CONFLICT (name) DO UPDATE SET "
                "argv = excluded.argv, inputs = excluded.inputs, files = excluded.files, outputs = excluded.outputs, "
                "resources = excluded.resources, about = excluded.about, deleted = 0",
                (name, dumps(argv), dumps(ports), dumps(files), dumps(outputs), dumps(resources), about),
            )
            self._drop_statements("template", name, ports, outputs)
        return name

    @staticmethod
    def _parameters(argv, outputs):
        """How the command gets each input it names, and the file names it sets.

        A path is "own" if the file keeps its name. Otherwise it is called like
        the input, unless the command says ``{input:path=FILE}``.
        """
        ports, files = {}, {}
        for i, part in enumerate(argv):
            for hole in _HOLE.findall(part):
                port, _, way = hole.partition(":")
                way, named, file = way.partition("=")
                if port in outputs:
                    if way or named:
                        raise Error(f"An output is always a file. Write {{{port}}}")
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
                file = (file or port).rstrip("/") if way == "path" else None
                if ports.setdefault(port, way) != way or files.setdefault(port, file) != file:
                    raise Error(f"{port!r} is passed in two ways. Write it the same everywhere")
        return ports, {port: file for port, file in files.items() if file}

    def use(self, template, *, inputs=None, outputs=None, name=None):
        """Create a real operation: this template, on this data, producing that data.

        ``inputs`` names existing data. Anything that is not a string becomes
        data of its own, so ``{"threads": 8}`` works. An output left out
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
        if spec.get("deleted") and not self._one(
                "SELECT 1 FROM operation WHERE name = ? AND template = ?", name, template):
            raise Error(f"{template!r} was removed, so it gets no new operations. Declare it again first")
        with self.edit():
            for port, source in inputs.items():
                if not isinstance(source, str):
                    inputs[port] = self.value(f"{name}.{port}", source)
                self._check_source(template, spec, port, self.data(inputs[port]))
            made = {}
            for port in spec["outputs"]:
                made[port] = outputs.get(port, f"{name}.{port}")
                if self._find(made[port]) is None:
                    self._put(made[port], "file")
                elif self.data(made[port])["kind"] != "file":
                    raise Error(f"{made[port]!r} is not a file, so {template!r} cannot produce it")
            op, ids = self._connect(name, "execute", inputs, made, template=template)
            self._write_marks(op, name, marks)
            self._require_acyclic(ids)
            self._layout(self._operation(name), spec)
        return {"operation": name, "inputs": inputs, "outputs": made}

    def _write_marks(self, op, name, marks):
        """Turn marked inputs into statements of this operation, and drop those of earlier marks."""
        self.db.execute("UPDATE statement SET stamped = 2 WHERE operation = ? AND stamped = 1", (op,))
        for port, mark in marks.items():
            self._write(0, port, mark.because, mark.given, None, name, mark.outputs, stamped=1)
        self.db.execute("DELETE FROM statement WHERE operation = ? AND stamped = 2", (op,))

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
                data = self.inputs(op["id"])[port]["name"]
                raise Error(f"{port!r} should keep its own file name, but {data!r} has none, because Praxic "
                            f"keeps it. Write {{{port}:path}} or {{{port}:path=NAME}} in {spec['name']!r}")
            if not _PLAIN.fullmatch(file):
                raise Error(f"In {op['name']!r}, {port!r} is called {file!r}, which a shell or program "
                            f"could misread. Write {{{port}:path}} or {{{port}:path=NAME}} in the template")
        names = {**spec["outputs"], **spec["files"], **own}
        _keep_apart(names)
        return names, files

    def clone(self, operation, name=None, *, inputs=None, outputs=None):
        """Use the same template again, with some inputs replaced.

        What the operation says about its inputs is copied too, except where
        the clone already says something itself.
        """
        op = self._operation(operation)
        if op["kind"] != "execute":
            raise Error(f"{operation!r} is a {op['kind']}. Only commands can be cloned")
        given = dict(inputs or {})
        for port, row in self.inputs(op["id"]).items():
            if port not in given and _slot(given, port) == port:
                given[port] = row["name"]
                if row["name"] == f"{operation}.{port}" and row["content"]:
                    # Made for this operation alone, so the clone gets its own.
                    text = self.read(row["name"]).decode()
                    try:
                        value = json.loads(text)
                    except ValueError:
                        continue
                    if not isinstance(value, str) and dumps(value) == text:
                        given[port] = value
        with self.edit():
            made = self.use(op["template"], name=name, inputs=given, outputs=outputs)
            new = self._operation(made["operation"])["id"]
            own = {(r["output"], r["input"]) for r in self._all(
                "SELECT output, input FROM statement WHERE operation = ?", new)}
            for row in self._all("SELECT * FROM statement WHERE operation = ? ORDER BY id", op["id"]):
                # A mark belongs to the input, so it goes when that is replaced.
                replaced = any(p == row["input"] or _slot((), p) == row["input"] for p in inputs or ())
                if (row["output"], row["input"]) not in own and not (row["stamped"] and replaced):
                    self._copy_statement(row, "operation", new, row["claim"], row["given"])
            self._drop_statements("operation", new, self.inputs(new), self.outputs(new))
        return made

    def _copy_statement(self, row, column, owner, claim, given):
        self.db.execute(
            f"INSERT INTO statement ({column}, output, input, depends, claim, given, recipe, stamped) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (owner, row["output"], row["input"], row["depends"], claim, given, row["recipe"], row["stamped"]))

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
            old = self.producer(row["id"])
            before = old and (old["who"], self.run_of(row["id"]))
            op, ids = self._connect(
                name, "judgment", {"reasoning": why, **{e: e for e in evidence}},
                {"claim": claim}, who=who,
            )
            self._require_acyclic(ids)
        # Declared separately. If evidence must run first, that run now treats
        # it as evidence and does not rely on the claim.
        with self.edit():
            same = (
                before
                and before[1]
                and before[0] == who
                and before[1]["inputs"].keys() == self.inputs(op).keys()
                and before[1]["inputs"]["reasoning"] == digest(reasoning)
            )
            if not same:
                self._record_judgment(op, row, who)
        kept = sorted(self._names(self._own_evidence(row["id"])).values())
        return {"claim": claim, "evidence_kept_exact": kept, **self._outcome(claim)}

    def _own_evidence(self, claim):
        """Results that a claim would speak for if they were not evidence for it."""
        links = Links(self)
        return {k for k in links.evidence(claim) if claim in links.claims(k)}

    def confirm(self, claim, *, who=None):
        """Say that a claim still holds, with everything as it is now.

        A judgment is made again from the present evidence, with the same
        reasoning. And where the claim was made for a program or command that
        changed since, it now counts for the new one.
        """
        row = self.data(claim)
        op, outdated = self.producer(row["id"]), self._outdated(row["id"])
        judged = op is not None and op["kind"] == "judgment"
        if not judged and not outdated:
            raise Error(f"{claim!r} does not come from a judgment, and nothing it was made for has changed")
        if judged and not (who and who.strip()):
            raise Error("A judgment needs the name of who judged")
        with self.edit():
            for old, given, recipe in outdated:
                self.db.execute("UPDATE statement SET given = ?, recipe = ? WHERE id = ?",
                                (dumps(given), recipe, old["id"]))
            if judged:
                self.db.execute("UPDATE operation SET who = ? WHERE id = ?", (who, op["id"]))
                self._record_judgment(op["id"], row, who)
        places = [old["template"] or self._one(
            "SELECT name FROM operation WHERE id = ?", old["operation"])[0] for old, *_ in outdated]
        return {"claim": claim, "renewed_for": list(dict.fromkeys(places)), **self._outcome(claim)}

    def _outcome(self, name):
        return self.states([(key := self.data(name)["id"])])[key]

    def _record_judgment(self, op, claim, who):
        inputs = self.inputs(op)
        states = self.states([r["id"] for r in inputs.values()])
        for row in inputs.values():
            state = states[row["id"]]["state"]
            if state not in FINE:
                own = self._own_evidence(claim["id"])
                own = [k for k, entry in self.states(own).items() if k in own and entry["state"] not in FINE]
                why = "".join(
                    f"{name!r} is now evidence for {claim['name']!r}, so this claim cannot excuse its "
                    "inputs any more and it needs a run of its own. " for name in self._names(own).values())
                raise Error(
                    f"Cannot judge from {row['name']!r}, which is {state}. {why}"
                    "Bring it up to date, then judge again"
                )
        used = {port: self._keep(row) for port, row in inputs.items()}
        run = self.record("judgment", used, {"claim": self._keep(claim)}, {"who": who})
        self.bind(claim["id"], run, "claim")

    # Running ----------------------------------------------------------------

    def _keep(self, row):
        """Save a copy of the current bytes and return their digest."""
        if row["path"]:
            known = self._file_digest(row["path"])
            if known is None:
                raise Error(f"No file at {self.root / row['path']}")
            return known if self.blobs.has(known) else self.blobs.put_file(self.root / row["path"])
        if row["kind"] != "claim" and (run := self.run_of(row["id"])):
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
                for row in self._all(
                    "SELECT id, inputs, files, outputs FROM run WHERE recipe = ? ORDER BY id", recipe
                ):
                    if output in (made := json.loads(row["outputs"])):
                        table[_key(_seen(row), skip)] = row["id"], made[output]
            if found := table.get(_key(wanted, skip)):
                return found
        return None

    def plan(self, *targets, fresh=False):
        """The operations that ``run`` would run and the results it would reuse. Changes nothing."""
        plan = self._plan(*targets, fresh=fresh)
        return {"run": [op["name"] for op in plan["run"]], "reused": sorted(plan["reused"])}

    def _goals(self, targets, links=None):
        """The named results. For a claim, the results that its evidence consists of."""
        links = links or Links(self)
        goals, seen, todo = [], set(), [self.data(t)["id"] for t in reversed(targets)]
        while todo:
            if (key := todo.pop()) in seen:
                continue
            seen.add(key)
            op = self.producer(key)
            if op and op["kind"] == "execute":
                goals.append(key)
            elif op:
                todo += sorted(links.above(key), reverse=True)
        return goals

    def _plan(self, *targets, fresh=False):
        """Find every result that can be reused, and which operations must run."""
        if fresh and not targets:
            raise Error("Name what to run afresh")
        links = Links(self)
        if targets:
            goals = self._goals(targets, links)
        else:
            goals = [r[0] for r in self._all(
                "SELECT o.data FROM output o JOIN operation p ON p.id = o.operation "
                "WHERE p.kind = 'execute'"
            )]
        order = self._order(self._upstream(goals, links), links) if goals else []
        index, rerun = {}, {}
        while True:
            settled, found = self._settle(order, rerun, index, set(goals) if fresh else (), links)
            needed, demanded = self._needed(order, goals, settled, restore=bool(targets))
            # One command makes all outputs of an operation, and all of them
            # will come from the new run. So none counts as settled before it.
            stale = [
                op for op in needed.values()
                if any(settled[r["id"]] for r in self.outputs(op["id"]).values() if r["id"] in settled)
            ]
            if not stale:
                break
            rerun |= {op["id"]: op for op in stale}
        names = self._names(found)
        commands = {op["id"] for k in order if (op := self.producer(k)) and op["kind"] == "execute"}
        changed = {self.producer(k)["id"] for k in found}
        wanted = {
            op["name"]: [r["port"] for r in self._all(
                "SELECT port, data FROM output WHERE operation = ?", op["id"])
                if r["data"] in demanded]
            for op in needed.values()
        }
        return {
            "run": list(needed.values()),
            "wanted": wanted,
            "reused": {names[key]: (key, *hit) for key, hit in found.items()},
            "unchanged": len(commands - changed - needed.keys()),
            "fresh": {self.producer(k)["name"] for k in goals if fresh and self.producer(k)},
        }

    def _settle(self, order, rerun, index, fresh, links):
        """The digest each data will have if it needs no run, and the runs to take it from."""
        settled, found = {}, {}
        for key in order:
            op = self.producer(key)
            if op is None or op["kind"] != "execute":
                row = self._one("SELECT * FROM data WHERE id = ?", key)
                settled[key] = self.digest_of(row)
                continue
            settled[key] = None
            if op["id"] in rerun or key in fresh:
                continue
            edges, files, source = links.edges(key), self.file_names(op), links.inputs(op["id"])
            now = {e.port: (settled[e.input], files.get(e.port)) for e in edges}
            # What a claim was made for must also stay the same in this run.
            ignored = frozenset(e.port for e in edges if e.ignored and all(
                settled[source[p]] == links.digest(source[p]) for p in e.given))
            if any(now[p][0] is None for p in now.keys() - ignored):
                continue
            recipe, run = self.recipe(op), self.run_of(key)
            if (
                run
                and run["recipe"] == recipe
                and _key(engine.seen(run["inputs"], run["files"]), ignored) == _key(now, ignored)
            ):
                settled[key] = run["digest"]
            elif hit := self._reusable(recipe, op["port"], now, ignored, index):
                used = _seen(self._one("SELECT inputs, files FROM run WHERE id = ?", hit[0]))
                found[key] = hit[0], op["port"], self._excuses(edges, ignored, now, used, links)
                settled[key] = hit[1]
        return settled, found

    @staticmethod
    def _excuses(edges, ignored, now, used, links):
        """{input: claim} for each input that a run had different from what the graph asks for."""
        return {e.port: links.row(e.follows)["name"] for e in edges
                if e.port in ignored and now[e.port] != used.get(e.port)}

    def _reuse(self, plan):
        with self.edit():
            for key, run, port, because in plan["reused"].values():
                self.bind(key, run, port, because)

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
            if key not in wanted or op["id"] in needed:
                continue
            needed[op["id"]] = op
            for row in self.inputs(op["id"]).values():
                source = self.producer(row["id"])
                if source and source["kind"] == "execute" and lacking(row["id"]):
                    settled[row["id"]] = None
                    wanted.add(row["id"])
        place = {}
        for i, key in enumerate(order):
            if op := self.producer(key):
                place.setdefault(op["id"], i)
        return dict(sorted(needed.items(), key=lambda item: place[item[0]])), wanted

    def _tasks(self, plan):
        """Turn operations into commands on stored copies and on each other's outputs.

        Returns the commands, earlier results they may turn out to repeat, and
        ``{operation: other}`` for operations that need only what another makes.
        """
        running = {op["id"]: op["name"] for op in plan["run"]}
        tasks, reuse, same, twins, links = [], {}, {}, _Twins(), Links(self)
        for op in plan["run"]:
            spec = self.template_spec(op["template"])
            names, files = self._layout(op, spec)
            stage, values, counted, fixed = {}, {}, {}, {}
            wanted = plan["wanted"][op["name"]]
            outs = [r["id"] for p, r in self.outputs(op["id"]).items() if p in wanted]
            making = {p for p, k in links.inputs(op["id"]).items()
                      if (maker := links.maker(k)) and maker["id"] in running}
            # What a claim was made for must not change during this run.
            ignored = set.intersection(*(
                {e.port for e in links.edges(k) if e.ignored and not making & set(e.given)} for k in outs))
            for port, row in self.inputs(op["id"]).items():
                source = self.producer(row["id"])
                if source and source["id"] in running:
                    maker = running[source["id"]]
                    ref = {"task": same.get(maker, maker), "output": source["port"]}
                else:
                    ref = {"blob": self._keep(row)}
                    fixed[port] = ref["blob"]
                if port in files:
                    stage[files[port]] = ref
                elif spec["inputs"].get(port) == "value":
                    values[port] = {**ref, "name": row["name"]}
                counted[port] = {**ref, "file": files.get(port)}
            recipe = self.recipe(op)
            if twin := twins.find(recipe, counted, frozenset(ignored)):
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
                "recipe": recipe, "resources": resources,
            })
            if fixed.keys() != counted.keys():
                # The bytes of some inputs appear only during the run. Take along
                # earlier results that would fit, so unchanged bytes stop the rerun.
                for row in self._all("SELECT * FROM run WHERE recipe = ? ORDER BY id", recipe):
                    used, made = _seen(row), json.loads(row["outputs"])
                    if (
                        used.keys() == counted.keys()
                        and made.keys() == spec["outputs"].keys()
                        and all(used[p] == (k, files.get(p)) for p, k in fixed.items() if p not in ignored)
                        and all(map(self.blobs.has, made.values()))
                    ):
                        key = engine.reuse_key(recipe, used, ignored)
                        reuse[key] = {"run": row["id"], "outputs": made}
        return tasks, reuse, same

    def _amount(self, op, port):
        """A resource whose amount is one of the inputs."""
        key = next(k for k, v in self.template_spec(op["template"])["resources"].items() if v == port)
        return self._read_amount(key, self.inputs(op["id"])[port])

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
        self.collect()
        plan = self._plan(*targets, fresh=fresh)
        self._reuse(plan)
        self._restore_inputs(targets)
        report = {"ran": [], "reused": sorted(plan["reused"]), "failed": {}, "blocked": [],
                  "unchanged": plan["unchanged"]}
        if plan["run"]:
            batch = self._batch(plan)
            start = time.monotonic()
            engine.work(batch, cores=cores, memory=memory)
            report["seconds"] = round(time.monotonic() - start, 3)
            report["at_once"] = _most_at_once(engine.results(batch).values())
            part = self._import(batch)
            for key in ("ran", "reused"):
                report[key] = [*report[key], *part[key]]
            report.update({k: part[k] for k in ("failed", "blocked")})
            if not part["failed"] and not part["unfinished"]:
                shutil.rmtree(batch)
        names = targets or [
            r[0] for r in self._all("SELECT d.name FROM output o JOIN data d ON d.id = o.data")
        ]
        state = self.check(*names) if names else {"current": True, "problems": {}}
        return {**report, "current": state["current"], "problems": state["problems"]}

    def _restore_inputs(self, targets):
        """Copy files and values again whose stored copy was deleted."""
        for key in self._goals(targets):
            run, inputs = self.run_of(key), self.inputs(self.producer(key)["id"])
            for port, row in inputs.items():
                if run and not self.producer(row["id"]):
                    used = run["inputs"].get(port)
                    if used and not self.blobs.has(used) and self.digest_of(row) == used:
                        self._keep(row)

    def _batch(self, plan):
        names = {op["name"] for op in plan["run"]}
        for other in engine.batches(self.home):  # collect() left only the live ones
            if both := names & (engine.load(other)["tasks"].keys() - engine.results(other).keys()):
                raise Error(
                    f"Batch {other.name} is still working on {', '.join(sorted(both))}. "
                    "Collect it later, or cancel it"
                )
        tasks, reuse, same = self._tasks(plan)
        twins = {name: {"of": twin, "wanted": plan["wanted"][name]} for name, twin in same.items()}
        return engine.create(
            self.home, tasks, reuse, twins=twins, order=[op["name"] for op in plan["run"]],
            path=os.environ.get("PATH", os.defpath)
        )

    def submit(self, *targets, jobs=1, **allocation):
        """Run on Slurm. The project must be on a filesystem the nodes share.

        Each job is a worker that takes operations until none are left. Call
        ``collect`` for the results. See ``slurm.submit`` for the options.
        """
        from . import slurm

        self.collect()
        plan = self._plan(*targets)
        self._reuse(plan)
        if not plan["run"]:
            return {"batch": None, "reused": sorted(plan["reused"]), "jobs": []}
        batch = self._batch(plan)
        try:
            ids = slurm.submit(batch, jobs=jobs, **allocation)
        except BaseException:
            if not slurm.jobs_of(batch):
                shutil.rmtree(batch)
            raise
        return {
            "batch": batch.name,
            "reused": sorted(plan["reused"]),
            "operations": [op["name"] for op in plan["run"]],
            "jobs": ids,
        }

    def collect(self):
        """Import finished results of every batch, and clean up batches that ended."""
        from . import slurm

        report = {}
        for batch in engine.batches(self.home):
            # Ask first. A result that arrives in between must not be deleted.
            live = slurm.live(batch)
            running = bool(live) or engine.busy(batch)
            report[batch.name] = {**self._import(batch), "jobs": live, "running": running}
            if not running:
                shutil.rmtree(batch)
        return report

    def cancel(self, batch):
        from . import slurm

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
            else:
                made = result["outputs"]
                with self.edit():
                    if result["status"] == "reused":
                        run = result["run"]
                        made = {p: d for p, d in made.items() if p in task["wanted"]}
                    else:
                        run = self.record(
                            task["recipe"], result["inputs"], result["outputs"], result["facts"],
                            files={p: ref["file"] for p, ref in task["inputs"].items() if ref["file"]},
                            origin=f"{batch.name}/{name}", finished=result["finished"],
                        )
                    bound = self._bind_all(name, run, made)
                    if bound and result["status"] == "ran":
                        report["ran"].append(name)
                    elif bound:
                        report["reused"] += bound
                runs[name] = run, result["outputs"]
        return report

    def _bind_all(self, name, run, made):
        """Point results at a run, unless they already have one that fits better.

        Returns the names of those it pointed there.
        The operation may have been changed or removed since the batch started.
        """
        op = self._one("SELECT * FROM operation WHERE name = ? AND kind = 'execute'", name)
        row = self._one("SELECT recipe, inputs, files FROM run WHERE id = ?", run)
        new = {"recipe": row["recipe"], "inputs": json.loads(row["inputs"]),
               "files": json.loads(row["files"])}
        changed, links, files = [], Links(self), self.file_names(op) if op else {}
        for port, out in self.outputs(op["id"]).items() if op else ():
            old = self.run_of(out["id"])
            if port not in made or (old and old["id"] == run):
                continue
            if (
                old is None
                or not self.differences(out["id"], op, new, links)
                or self.differences(out["id"], op, old, links)
            ):
                edges = links.edges(out["id"])
                now = {e.port: (links.digest(e.input), files.get(e.port)) for e in edges}
                excuses = self._excuses(edges, {e.port for e in edges if e.ignored}, now,
                                        engine.seen(new["inputs"], new["files"]), links)
                self.bind(out["id"], run, port, excuses)
                changed.append(out["name"])
        return changed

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
        with Study(source) as other:
            if other.root == self.root:
                raise Error("A study cannot import itself")
            if engine.batches(other.home):
                raise Error(f"{other.root} has unfinished batches. Collect them there first")
            rows = other._all("SELECT * FROM data ORDER BY id")
            runs = {r["id"]: run for r in rows if (run := other.run_of(r["id"]))}
            lacking = set()
            copies = {r["content"] for r in rows if r["content"]}
            for run in runs.values():
                copies |= {*run["inputs"].values(), *run["outputs"].values()}
            for key in copies:
                if not self.blobs.has(key):
                    if not other.blobs.has(key):
                        lacking.add(key)
                    elif self.blobs.put_file(other.blobs.path(key)) != key:
                        raise Error(f"A stored copy in {other.root} is damaged. Run praxic verify there")
            with self.edit():
                names = self._import_graph(other, prefix, rows, runs)
        old = [r[0] for r in self._all("SELECT name FROM data")
               if r[0].startswith(f"{prefix}/") and r[0] not in names]
        return {"imported": prefix, "data": len(names), "copies_missing_there": len(lacking),
                "no_longer_there": sorted(old)}

    def _import_graph(self, other, prefix, rows, runs):
        def renamed(name):
            return f"{prefix}/{name}"

        name_of = {r["id"]: renamed(r["name"]) for r in rows}
        for row in rows:
            name = name_of[row["id"]]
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
                self.db.execute("UPDATE data SET withdrawn = ? WHERE name = ?", (row["withdrawn"], name))
        ids = {k: self.data(n)["id"] for k, n in name_of.items()}
        for row in other._all("SELECT * FROM template"):
            self.db.execute("INSERT OR IGNORE INTO template VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (renamed(row["name"]), *tuple(row)[1:]))
            self.db.execute(
                "UPDATE template SET argv = ?, inputs = ?, files = ?, outputs = ?, resources = ?, about = ?, deleted = ? "
                "WHERE name = ?", (*tuple(row)[1:], renamed(row["name"])))
        made = {}
        for op in other._all("SELECT * FROM operation ORDER BY id"):
            inputs = {p: name_of[r["id"]] for p, r in other.inputs(op["id"]).items()}
            outputs = {p: name_of[r["id"]] for p, r in other.outputs(op["id"]).items()}
            # Later judgments of the claim look for this name.
            name = f"judge:{outputs['claim']}" if op["kind"] == "judgment" else renamed(op["name"])
            made[op["id"]], _ = self._connect(name, op["kind"], inputs, outputs, who=op["who"],
                                              template=op["template"] and renamed(op["template"]))
        for new in made.values():
            self.db.execute("DELETE FROM statement WHERE operation = ?", (new,))
        for row in other._all("SELECT name FROM template"):
            self.db.execute("DELETE FROM statement WHERE template = ?", (renamed(row["name"]),))
        for row in other._all("SELECT * FROM statement ORDER BY id"):
            given = {p: [renamed(name), key] for p, (name, key) in json.loads(row["given"]).items()}
            place = ("operation", made[row["operation"]]) if row["operation"] else (
                "template", renamed(row["template"]))
            self._copy_statement(row, *place, row["claim"] and ids[row["claim"]], dumps(given))
        for key, run in runs.items():
            facts = run["facts"]
            if "project" in facts:  # its proofs are checked there, not here
                facts = {**facts, "project": f"{prefix}: {facts['project']}", "imported": str(other.root)}
            content = [run["recipe"], run["inputs"], run["outputs"], facts, run["files"], run["finished"]]
            new = self.record(*content[:4], files=run["files"], origin=f"import/{digest(dumps(content))}",
                              finished=run["finished"])
            self.bind(ids[key], new, run["port"], {p: renamed(c) for p, c in run["because"].items()})
        self._require_acyclic(ids.values())
        return set(name_of.values())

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

        ``names`` lists data, or maps data to file names. By default all
        results of commands are saved under their own names.
        """
        folder = self.root / folder  # an absolute folder stays as it is
        every = names is None
        if every:
            names = [r[0] for r in self._all(
                "SELECT d.name FROM result r JOIN data d ON d.id = r.data WHERE d.kind = 'file'")]
        if not isinstance(names, dict):
            names = {n: None for n in names}
        report = {"folder": str(folder), "files": {}, "differ": [], "missing": [], "not_current": []}
        sources = {(self.root / r[0]).resolve()
                   for r in self._all("SELECT path FROM data WHERE path IS NOT NULL")}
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
        states = self.states([row["id"] for _, row, *_ in todo.values()])
        for target, (name, row, key, now) in todo.items():
            if states[row["id"]]["state"] not in FINE:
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
            if self._one("SELECT 1 FROM template WHERE name = ?", name):
                return {"template": self.template_spec(name)}
            op = self._operation(name)
            return {
                "operation": name,
                "kind": op["kind"],
                **({"template": self.template_spec(op["template"])} if op["template"] else {}),
                **({"who": op["who"]} if op["who"] else {}),
                "inputs": {p: r["name"] for p, r in self.inputs(op["id"]).items()},
                "outputs": {p: r["name"] for p, r in self.outputs(op["id"]).items()},
            }
        key, op = row["id"], self.producer(row["id"])
        result = {"data": name, "kind": row["kind"], **self.states([key])[key]}
        if row["content"]:
            result["contents"] = self.contents(row)
        for field in ("path", "lean", "about"):
            if row[field]:
                result[field] = row[field]
        result["digest"] = self.digest_of(row)
        result["used_by"] = sorted({r["name"] for r in self._all(
            "SELECT p.name FROM input i JOIN operation p ON p.id = i.operation WHERE i.data = ?", key
        )})
        if op:
            result["from"] = op["name"]
            if run := self.run_of(key):
                differs = self._ignored_differences(key, run)
                result["run"] = {
                    "inputs": {p: self._show_digest(d) for p, d in run["inputs"].items()},
                    **run["facts"],
                    "finished": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(run["finished"])),
                    **({"reused_despite": differs} if differs else {}),
                }
                result["bytes_available"] = self.blobs.has(run["digest"])
        return result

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
            op = self.producer(self.data(name)["id"])
            if op and op["kind"] == "lean" and entry["state"] == OUT_OF_DATE:
                proofs[name] = self.run_of(self.data(name)["id"])["facts"]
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
        for row, *_ in self._outdated():
            claim = self._one("SELECT * FROM data WHERE id = ?", row["claim"])
            if claim["withdrawn"] is None and check["problems"].get(claim["name"], {}).get("state") != REVIEW:
                op = self.producer(claim["id"])
                outdated[claim["name"]] = " --who YOU" if op and op["kind"] == "judgment" else ""
        for name, who in outdated.items():
            steps.append(f"see if {name} still holds for the changed program or command, "
                         f"then: praxic confirm {name}{who}")

        def count(table):
            return self._one(f"SELECT COUNT(*) FROM {table}")[0]

        return {
            "study": str(self.root),
            "size": {"data": count("data"), "operations": count("operation"),
                     "templates": count("template")},
            "running": running, "check": check, "unsupported_claims": bare, "next": steps,
        }

    def compare(self, a, b):
        """Where two results come from different steps or inputs. Follows real inputs."""
        first, second = self.data(a), self.data(b)
        found, seen, todo = [], set(), [(first, second, "")]
        while todo:
            x, y, at = todo.pop(0)
            if x["id"] == y["id"] or (x["id"], y["id"]) in seen:
                continue
            seen.add((x["id"], y["id"]))
            p, q = self.producer(x["id"]), self.producer(y["id"])
            if not p or not q or p["kind"] != q["kind"] or p["port"] != q["port"]:
                keys = self.digest_of(x), self.digest_of(y)
                if None in keys or keys[0] != keys[1]:
                    show = [f"{r['name']} ({self._show_digest(k) or 'no result'})"
                            for r, k in zip((x, y), keys)]
                    found.append({"at": at or "result", "a": show[0], "b": show[1]})
                continue
            if self.recipe(p) != self.recipe(q):
                commands = [o["template"] or o["name"] for o in (p, q)]
                found.append({"at": f"{at}command", "a": commands[0], "b": commands[1]})
            if p["id"] == q["id"]:
                continue
            left, right = self.inputs(p["id"]), self.inputs(q["id"])
            files = self.file_names(p), self.file_names(q)
            for port in dict.fromkeys([*left, *right]):
                if port in left and port in right:
                    called = [f.get(port) for f in files]
                    if None not in called and called[0] != called[1]:
                        found.append({"at": f"{at}{port} name", "a": called[0], "b": called[1]})
                    todo.append((left[port], right[port], f"{at}{port} "))
                else:
                    found.append({"at": f"{at}{port}", "a": left[port]["name"] if port in left else
                                  "none", "b": right[port]["name"] if port in right else "none"})
        for item in found:
            item["at"] = " > ".join(item["at"].split())
        keys = self.digest_of(first), self.digest_of(second)
        return {"a": a, "b": b, "differences": found,
                "same_content": None if None in keys else keys[0] == keys[1]}

    def verify(self):
        """Read every copy that data or present results need and compare it with its digest."""
        copies = {r["content"]: r["name"] for r in self._all("SELECT * FROM data WHERE content IS NOT NULL")}
        for row in self._all("SELECT d.id, d.name FROM result s JOIN data d ON d.id = s.data"):
            run = self.run_of(row["id"])
            copies.setdefault(run["digest"], row["name"])
            for port, key in run["inputs"].items():
                copies.setdefault(key, f"{port} of {row['name']}")
        damaged, deleted = [], []
        for key, name in copies.items():
            path = self.blobs.path(key)
            if not path.exists():
                deleted.append(name)
            elif hash_file(path) != key:
                damaged.append({"data": name, "copy": str(path)})
        return {"intact": not damaged, "complete": not deleted, "checked": len(copies) - len(deleted),
                "damaged": damaged, "deleted": deleted}

    def _ignored_differences(self, key, run):
        """Where a reused result came from other inputs than the graph asks for."""
        op, links = self.producer(key), Links(self)
        found, files = [], self.file_names(op)
        for edge in links.edges(key):
            # Say so also after the claim stopped counting.
            because = links.row(edge.follows)["name"] if edge.ignored else run["because"].get(edge.port)
            if because is None:
                continue
            row, now, used = links.row(edge.input), links.digest(edge.input), run["inputs"].get(edge.port)
            if now != used:
                found.append({"input": row["name"], "used": self._show_digest(used),
                              "asked": self._show_digest(now), "because": because})
            elif (name := files.get(edge.port)) != (old := run["files"].get(edge.port)):
                found.append({"input": f"the file name of {row['name']}", "used": old,
                              "asked": name, "because": because})
        return found

    def drop(self, *names):
        """Delete the bytes of results. Their place in the graph and their digests stay."""
        keys, doomed = {}, set()
        for name in names:
            row = self.data(name)
            run = self.run_of(row["id"])
            if run is None or row["kind"] == "claim":
                raise Error(f"{name!r} has no stored result")
            keys[run["digest"]] = name
            doomed.add(row["id"])
        # Equal bytes are stored once, so other data may need the same copy.
        for row in self._all("SELECT * FROM data ORDER BY id"):
            if row["id"] not in doomed and (key := self.digest_of(row)) in keys:
                raise Error(
                    f"{keys[key]!r} and {row['name']!r} have equal bytes and share one stored copy. "
                    "Nothing was deleted. Drop them together, if both are results"
                )
        size = 0
        for path in map(self.blobs.path, keys):
            size += path.stat().st_size if path.exists() else 0
            path.unlink(missing_ok=True)
        return {"dropped": list(names), "bytes": size}

    def clean(self):
        """Forget runs that no result comes from, and copies that no run or data mentions."""
        if engine.batches(self.home):
            raise Error("Collect or cancel the unfinished batches first")
        with self.edit():
            runs = self.db.execute(
                "DELETE FROM run WHERE id NOT IN (SELECT run FROM result)"
            ).rowcount
            keep = {r[0] for r in self._all("SELECT content FROM data WHERE content IS NOT NULL")}
            for row in self._all("SELECT inputs, outputs FROM run"):
                for part in row:
                    keep.update(json.loads(part).values())
            freed = 0
            for path in self.blobs.directory.glob("*"):
                if path.name not in keep:
                    freed += path.stat().st_size
                    path.unlink()
        return {"runs": runs, "bytes": freed}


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


def _seen(run):
    return engine.seen(json.loads(run["inputs"]), json.loads(run["files"]))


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
