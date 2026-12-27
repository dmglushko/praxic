"""The logical graph: data, operations, and which output depends on which input.

Everything lives in two tables, see records.py. There is no log of edits.
Whether a result is up to date is worked out on request, by comparing the
operation that made it with the declared one.
"""

import json
import os
import re
import sqlite3
import time
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath

from .links import Links
from .records import TEMPLATE, Records, exact, hidden, rule, split
from .store import Blobs, Error, digest, dumps, hash_file

# States, from the most to the least serious.
WITHDRAWN = "withdrawn"
UNSUPPORTED = "unsupported"
MISSING = "missing"
NOT_RUN = "not run"
REVIEW = "needs review"
OUT_OF_DATE = "out of date"
WAITING = "waiting"
ASSUMED = "assumed"  # a claim that nothing supports. Fine, but not established
CURRENT = "current"
FINE = {CURRENT, ASSUMED}

# How a resource changes what a command does. More memory or time does not.
_COUNTED = {"cores": 1, "gpus": 0, "nodes": 1, "ranks": 1}  # with their defaults
_CANNOT_WRITE = {sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN}

_NAME = re.compile(r"[^\s{}=:,][^\s{}=,]*")


def text_of(value):
    """How a command sees a value: strings as they are, anything else as JSON."""
    return value if isinstance(value, str) else dumps(value)


def check_name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise Error(f"Invalid name {name!r}. Leave out spaces, commas, '=' and braces")
    return name


class Graph:
    FINE = FINE

    def __init__(self, root, *, create=False):
        self.root = Path(root).resolve()
        self.home = self.root / ".praxic"
        path = self.home / "study.db"
        if create:
            self.home.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            raise Error(f"No study in {self.root}. Create one with: praxic init")
        self.blobs = Blobs(self.home / "blobs")
        self.records = Records(path)
        self.edit = self.records.edit
        self._specs = {}  # {digest: template}, which cannot change

    def close(self):
        self.records.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # Data -----------------------------------------------------------------

    def _find(self, name):
        self.records.refresh()
        return self.records.data.get(name)

    def data(self, name):
        row = self._find(name)
        if row is None:
            raise Error(f"There is no data named {name!r}")
        return row

    def names(self):
        """All data that a researcher named, in the order of declaration."""
        self.records.refresh()
        return [name for name in self.records.data if not hidden(name)]

    def operations(self, *kinds):
        """Declared operations, without the rules that Praxic keeps among them."""
        self.records.refresh()
        return [op for op in self.records.ops.values() if op["kind"] in (kinds or ("execute", "judgment", "lean"))]

    def templates(self):
        return [n.removeprefix(TEMPLATE) for n, r in self.records.data.items() if r["kind"] == "template"]

    def _put(self, name, kind, **fields):
        """Declare data, or change what is declared under the same name."""
        check_name(name)
        fields = {k: v for k, v in fields.items() if v is not None}
        if "path" in fields:
            fields |= {"content": None, "stamp": None}
        elif "content" in fields:
            fields |= {"path": None, "stamp": None}
        with self.edit():
            old = self._find(name)
            if old is None:
                if name in self.records.ops:
                    raise Error(f"{name!r} is already an operation")
            elif old["kind"] != kind:
                raise Error(f"{name!r} is already a {old['kind']}")
            elif kind != "claim" and self.producer(name):
                raise Error(f"{name!r} is produced by an operation")
            if old is None or any(old[k] != v for k, v in fields.items() if k != "stamp"):
                self.records.put_data(name, kind=kind, **fields)
        return name

    def file(self, name, path=None, *, about=None):
        """A file that already exists. Its current bytes count, not a saved version.

        A relative path stays relative, also outside the study. So a study can
        move together with the files next to it.
        """
        path = Path(path or name)
        full = path if path.is_absolute() else self.root / path
        if not full.is_file():
            raise Error(f"No file at {full}")
        return self._put(name, "file", path=self._stored(full, path.is_absolute()), about=about)

    def _stored(self, full, absolute=False):
        """The path to remember for a file."""
        full = full.resolve()
        if absolute and not full.is_relative_to(self.root):
            return str(full)
        return os.path.relpath(full, self.root)

    def value(self, name, value, *, about=None):
        """A small file that Praxic keeps: a string as it is, anything else as JSON."""
        check_name(name)
        return self._put(name, "file", content=self.blobs.put(text_of(value)), about=about)

    def contents(self, row, limit=None):
        """The contents of data that Praxic keeps, as text to show or None if they are lost."""
        try:
            with open(self.blobs.path(row["content"]), "rb") as source:
                return source.read(limit).decode(errors="replace")
        except FileNotFoundError:
            return None

    def claim(self, name, text, *, lean=None, about=None):
        """A statement. It is an assumption until a judgment or a proof produces it."""
        if not isinstance(text, str) or not text.strip():
            raise Error("A claim needs a statement")
        check_name(name)
        return self._put(name, "claim", content=self.blobs.put(text), lean=lean, about=about)

    def withdraw(self, name, reason):
        if not reason or not reason.strip():
            raise Error("Say why you withdraw it")
        with self.edit():
            affected = self.affects(name)  # before the claims it carries stop counting
            self.records.put_data(name, withdrawn=reason)
        return affected

    def restore(self, name):
        self.data(name)
        self.records.put_data(name, withdrawn=None)

    # Templates and operations ------------------------------------------------

    def _operation(self, name):
        self.records.refresh()
        op = self.records.ops.get(name)
        if op is None or op["kind"] == "rule":
            raise Error(f"There is no operation named {name!r}")
        return op

    def producer(self, data):
        """The operation that is declared to make this, with the output ``port``."""
        if found := self.records.makers.get(data):
            return {**self.records.ops[found[0]], "port": found[1]}
        return None

    def inputs(self, op):
        """{port: data} of a declared operation"""
        return {p: self.records.data[d] for p, d in op["inputs"].items()}

    def outputs(self, op):
        return {p: self.records.data[d] for p, d in op["outputs"].items()}

    def _connect(self, name, does, inputs, outputs):
        """Create an operation, or replace the inputs of the one with this name."""
        check_name(name)
        if self._find(name):
            raise Error(f"{name!r} is already data")
        old = self.records.ops.get(name)
        kind = "execute" if does.startswith(TEMPLATE) else does
        if old and old["kind"] != kind:
            raise Error(f"{name!r} is already a {old['kind']} operation")
        for source in (*inputs.values(), *([does] if kind == "execute" else ())):
            self.data(source)  # nothing else keeps an operation from naming what is not there
        known = {d: p for p, d in old["outputs"].items()} if old else {}
        for port, target in outputs.items():
            row = self.data(target)
            if known.pop(target, None) == port:
                continue
            if maker := self.producer(target):
                raise Error(f"{target!r} is already produced by {maker['name']!r}")
            if row["path"] or row["kind"] == "file" and row["content"]:
                raise Error(f"{target!r} is an existing file. Choose another name for the output")
        op = self.records.put_op(name, does, inputs, outputs)
        if old and old["does"] != does:
            for one in self.rules(name):  # compare them with the new command
                rule_op = self.records.ops[one["name"]]
                if one["claim"]:
                    self.records.put_op(one["name"], rule_op["does"], {**rule_op["inputs"], "command": does},
                                        rule_op["outputs"])
        for target in known:
            self._disown(target)
        self._drop_rules(name, inputs, outputs)
        if old and old["does"] != does:
            self._sweep_templates([old["does"]])
        return op

    def _disown(self, name):
        """An operation stopped producing this. A claim becomes an assumption again."""
        if self.data(name)["kind"] == "claim":
            self.records.put_data(name, run=None, because={})
        elif self.records.users.get(name):
            raise Error(f"{name!r} would lose its producer, but other operations use it")
        else:
            self.records.drop_data(name)

    def _drop_op(self, name):
        """Remove an operation and its rules. What it made stays, without a run."""
        for made in self.records.ops[name]["outputs"].values():
            self.records.put_data(made, run=None, because={})
        self.records.drop_op(name)
        for one in list(self.records.about.get(name, ())):
            self._drop_rule(one)

    # What depends on what --------------------------------------------------------

    def ignore(self, input, *, because, given, template=None, operation=None, outputs=None, preview=False):
        """Say that outputs do not depend on an input, because of a claim.

        For a template this holds for all its operations, also later ones. For
        one operation it replaces what the template says about this input.
        ``outputs`` lists the outputs, by default all.

        ``given`` names the inputs that the claim was made for, usually the
        program, as ``{input: data}``. If their contents or the command change,
        the claim stops counting until you ``confirm`` it. Use ``{}`` for a
        claim that holds whatever the other inputs are.

        ``preview`` changes nothing and returns which results it would reach.
        """
        return self._say(0, input, because, given, template, operation, outputs, preview=preview)

    def depend(self, input, *, because=None, given=None, template=None, operation=None, outputs=None,
               preview=False):
        """Say that outputs do depend on an input. That is the default.

        For an operation this replaces what its template says. For a template
        it takes back earlier statements. With ``because``, a claim vouches for
        the input, like "the solver is correct" for the code. Tracing then goes
        to the claim, but it never allows reuse.
        """
        if because is None and given is not None:
            raise Error("Only a claim is made for something. Name it, or leave out what is given")
        return self._say(1, input, because, given, template, operation, outputs, preview=preview)

    def inherit(self, input, *, operation, outputs=None):
        """Forget what an operation says about an input. Its template counts again."""
        with self.edit():
            _, _, made = self._place(input, None, operation, outputs)
            for one in self.rules(operation):
                if one["input"] == input and one["output"] in made:
                    self._drop_rule(one["name"])
        return self.map(operation=operation)

    def rules(self, of):
        """What was said about the inputs of an operation or a ``template NAME``.

        ``run`` is when it was said, with the contents it was said about.
        """
        found = []
        for name in self.records.about.get(of, ()):
            op = self.records.ops[name]
            row = self.records.data[name]
            found.append({**op["rule"], "name": name, "marked": bool(row["about"]), "key": row["run"],
                          "run": self.records.run(row["run"]) if row["run"] else None})
        return found

    def _drop_rule(self, name):
        self.records.drop_op(name)
        self.records.drop_data(name)

    def _put_rule(self, *said, run=None, marked=False):
        name, does, inputs = rule(*said)
        self.records.put_data(name, kind="claim", run=run, about="marked by use" if marked else "")
        self.records.put_op(name, does, inputs, {"claim": name})
        return name

    def _place(self, input, template, operation, outputs):
        """(spec, operation, outputs) that a statement is about."""
        if (template is None) == (operation is None):
            raise Error("Name either a template or an operation")
        outputs = [outputs] if isinstance(outputs, str) else outputs
        if template is not None:
            spec, op = self.template_spec(template), None
            known, made = spec["inputs"], spec["outputs"]
        else:
            spec, op = None, self._operation(operation)
            known, made = op["inputs"], op["outputs"]
            known = {**known, **{p.partition("/")[0] + "/": None for p in known if "/" in p}}
        owner = template or operation
        if input not in known:
            raise Error(f"{owner!r} has no input {input!r}. It has {', '.join(known)}")
        for port in outputs or ():
            if port not in made:
                raise Error(f"{owner!r} has no output {port!r}. It has {', '.join(made)}")
        return spec, op, list(outputs or made)

    def _say(self, depends, input, because, given, template, operation, outputs, *, preview=False):
        if preview:
            with self.records.pretend():
                return {"preview": True, **self._say(
                    depends, input, because, given, template, operation, outputs)}
        outputs, _ = self._write(depends, input, because, given, template, operation, outputs)
        return {"depends": bool(depends), **self._effect(input, because, template, operation, outputs)}

    def _write(self, depends, input, because, given, template, operation, outputs, *, marked=False):
        """Declare the rules, and let them happen now. Returns (outputs, names of the rules)."""
        with self.edit():
            spec, op, outputs = self._place(input, template, operation, outputs)
            claim = because and self.data(because)
            if claim and claim["kind"] != "claim":
                raise Error(f"{because!r} is a {claim['kind']}. Only a claim can be the reason")
            if not depends and not claim:
                raise Error("Say because of which claim")
            sources = self._given(given, input, depends, spec, op) if claim else {}
            of = operation or TEMPLATE + template
            command = of if template else op["does"] if op["kind"] == "execute" else None
            names = []
            for output in outputs:
                said = depends, input, output, of, because, command, sources
                name = rule(*said)[0]
                for one in self.rules(of):
                    if ((one["output"], one["input"]) == (output, input) and one["name"] != name
                            and (claim is None or one["claim"] is None or one["depends"] != bool(depends))):
                        self._drop_rule(one["name"])
                names.append(name)
                if name in self.records.ops:
                    # Saying it again, as a script does, is not a new look at the claim.
                    if not marked:
                        self.records.put_data(name, about="")
                elif claim or op:
                    self._put_rule(*said, marked=marked)
                    if claim:
                        self._happen(name)
        return outputs, names

    def _happen(self, name, facts=None):
        """Record that a declared operation happened, with its inputs as they are now."""
        op = self.records.ops[name]
        run = self.record(op["does"], self.pin(op), {"claim": digest(op["does"])}, facts or {})
        self.records.put_data(name, run=run)

    def pin(self, op):
        """The inputs of a declared operation as exact contents: what it would use now."""
        own = self.own_names(op)
        return {p: exact((row := self._find(d)) and self.digest_of(row), own.get(p))
                for p, d in op["inputs"].items()}

    def _given(self, given, input, depends, spec, op):
        """{input: data} that a claim is made for."""
        if given is None:
            raise Error("Say which inputs the claim was made for, usually the program, like "
                        "code=solver.py. Or say that it holds whatever they are")
        if not isinstance(given, dict):
            given = dict.fromkeys([given] if isinstance(given, str) else given)
        known, found = op["inputs"] if op else spec["inputs"], {}
        for port, source in given.items():
            if port not in known or port.endswith("/"):
                raise Error(f"There is no single input {port!r} that a claim can be made for")
            if port == input and not depends:
                raise Error(f"{port!r} cannot be ignored and also be what the claim was made for")
            if source is None and not op:
                raise Error(f"Say for which {port} the claim was made, like {port}=DATA")
            row = self.data(source if source is not None else known[port])
            if self.digest_of(row) is None:
                raise Error(f"{row['name']!r} has no contents yet, so no claim can be made for it")
            found[port] = row["name"]
        return found

    def _effect(self, input, claim, template, operation, outputs):
        """Which results a statement reaches, and why it does not count for others."""
        links, reaches, others = Links(self), [], {}
        ops = [self._operation(operation)] if operation else [
            op for op in self.operations("execute") if op["does"] == TEMPLATE + template]
        for op in ops:
            for port, name in op["outputs"].items():
                if port not in outputs:
                    continue
                for edge in links.edges(name):
                    if edge.port != input and not (input.endswith("/") and edge.port.startswith(input)):
                        continue
                    if operation is None and edge.source == "operation":
                        others[name] = f"{op['name']} says something else"
                    elif claim and claim in dict(edge.unused):
                        others[name] = dict(edge.unused)[claim]
                    elif claim and all(r["claim"] != claim for r in links.said(op, port, edge.port)[1]):
                        others[name] = f"{edge.port} has a statement of its own"
                    elif name not in reaches:
                        reaches.append(name)
        return {"input": input, "outputs": list(outputs), **({"claim": claim} if claim else {}),
                "of": template or operation,
                "counts_for": [n for n in reaches if n not in others], "not_for": others}

    def _drop_rules(self, of, inputs, outputs):
        """Forget what was said about inputs or outputs that are gone."""
        folders = {p.partition("/")[0] + "/" for p in inputs if "/" in p}
        for one in self.rules(of):
            if (one["input"] not in {*inputs, *folders} or one["output"] not in outputs
                    or not one["given"].keys() <= set(inputs)):
                self._drop_rule(one["name"])

    def map(self, name=None, *, template=None, operation=None):
        """Which output depends on which input, as a table.

        For an operation, or for the operation behind a result, this is what
        counts now. For a template it is what it hands down.
        """
        if name is not None:
            if self._find(name):
                maker = self.producer(name)
                if maker is None:
                    raise Error(f"Nothing produces {name!r}, so it has no map")
                operation = maker["name"]
            elif self._find(TEMPLATE + name):
                template = name
            else:
                operation = name
        if (template is None) == (operation is None):
            raise Error("Name either a template or an operation")
        table, links = {}, Links(self)
        if template is not None:
            spec = self.template_spec(template)
            rows = links.rules(TEMPLATE + template)
            for output in spec["outputs"]:
                for port in spec["inputs"]:
                    said = rows.get((output, port), [])
                    table.setdefault(output, {})[port] = {
                        "depends": all(r["depends"] for r in said),
                        **({"because": [{"claim": r["claim"], **({"given": r["given"]} if r["given"] else {})}
                                        for r in said]} if said else {})}
            return {"template": template, "map": table}
        op = self._operation(operation)
        for output, made in op["outputs"].items():
            for edge in links.edges(made):
                table.setdefault(output, {})[edge.port] = {
                    "depends": not edge.ignored,
                    **({"because": [{"claim": edge.follows}]} if edge.follows != edge.input else {}),
                    **({"said_by": edge.source} if edge.source else {}),
                    **({"does_not_count": self._unused(edge)} if edge.unused else {})}
        return {"operation": operation, **self._template_of(op), "map": table}

    @staticmethod
    def _template_of(op):
        return {"template": op["does"].removeprefix(TEMPLATE)} if op["kind"] == "execute" else {}

    @staticmethod
    def _unused(edge):
        return [{"claim": claim, "why": why} for claim, why in edge.unused]

    def _outdated(self, claim=None):
        """Rules that were made for contents or a command that have changed since."""
        found = []
        for op in self.operations("rule"):
            if (because := op["rule"]["claim"]) is None or claim not in (None, because):
                continue
            now, then = self.pin(op), self.run_of(op["name"])["inputs"]
            if None in now.values():
                continue  # nothing to look at. Say it again for something that exists
            if any(now[p] != then.get(p) for p in now if p != "because"):
                found.append(op)
        return found

    # Removing ------------------------------------------------------------------------

    def _sweep_templates(self, names):
        """Of these templates, a removed one goes for good with its last operation."""
        for name in names:
            row = self.records.data.get(name)
            if row and row["withdrawn"] and all(op["does"] != name for op in self.records.ops.values()):
                for one in list(self.records.about.get(name, ())):
                    self._drop_rule(one)
                self.records.drop_data(name)

    def remove_template(self, name):
        """Allow no new operations. It disappears when no operation uses it any more."""
        self.template_spec(name)
        users = [op["name"] for op in self.operations("execute") if op["does"] == TEMPLATE + name]
        with self.edit():
            self.records.put_data(TEMPLATE + name, withdrawn="removed")
            self._sweep_templates([TEMPLATE + name])
        return {"template": name, "kept_for": users}

    def remove(self, name, *, cascade=False):
        """Remove data or an operation. Everything that needs it must go too."""
        with self.edit():
            records, doomed, todo = self.records, {}, [name]
            if self._find(name) is None:
                self._operation(name)
            while todo:
                if (key := todo.pop()) in doomed or hidden(key):
                    continue  # rules are treated below
                if row := records.data.get(key):
                    doomed[key] = row["kind"]
                    maker = records.makers.get(key)
                    todo += [*records.users.get(key, ()), *(maker[:1] if maker else ())]
                else:
                    doomed[key] = "operation"
                    # Claims outlive their judgment or proof and become assumptions.
                    todo += [d for d in records.ops[key]["outputs"].values() if records.data[d]["kind"] != "claim"]
            reasons = [op["rule"] | {"name": op["name"]} for op in self.operations("rule")
                       if op["rule"]["claim"] in doomed and op["rule"]["of"] not in doomed]
            if reasons and not cascade:
                raise Error(f"{name!r} is a reason in the map of {reasons[0]['of'].removeprefix(TEMPLATE)!r}")
            if len(doomed) > 1 and not cascade:
                raise Error(f"This also removes {', '.join(sorted(n for n in doomed if n != name))}")
            for one in reasons:
                marked = bool(records.data[one["name"]]["about"])
                self._drop_rule(one["name"])
                if one["of"] in records.ops:
                    # Without its claim an operation's own statement still replaces the template's.
                    self._put_rule(True, one["input"], one["output"], one["of"], None, None, {}, marked=marked)
            gone = [k for k, kind in doomed.items() if kind == "operation"]
            used = {records.ops[key]["does"] for key in gone}
            for key in gone:
                self._drop_op(key)
            for key in [k for k, kind in doomed.items() if kind != "operation"]:
                records.drop_data(key)
            self._sweep_templates(used)
        return sorted(doomed)

    # Walking the graph -------------------------------------------------------

    def _upstream(self, names, links=None):
        """These data and all data above them, through real inputs and claims alike."""
        return self._reach(names, (links or Links(self)).above)

    @staticmethod
    def _reach(names, step):
        found, todo = set(names), list(names)
        while todo:
            for key in step(todo.pop()):
                if key not in found:
                    found.add(key)
                    todo.append(key)
        return found

    def _require_acyclic(self, names):
        """Only real inputs can form a circle. See Links.evidence for claims."""
        def used(key):
            op = self.producer(key)
            return op["inputs"].values() if op else ()

        self._sorted({key: set(used(key)) for key in self._reach(names, used)})

    def _order(self, names, links):
        """Data with everything they need first."""
        return self._sorted({key: links.above(key) for key in names})

    def _sorted(self, graph):
        """The same order each time: inputs first, otherwise as declared."""
        def declared(names):
            return sorted(names, key=lambda n: self.records.data[n]["rank"])

        graph = {key: declared(graph[key]) for key in declared(graph)}
        try:
            return list(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            raise Error("Nothing can depend on itself: " + " -> ".join(reversed(exc.args[1]))) from None

    def trace(self, name, *, levels=None):
        """What a result rests on. Goes to a claim where it speaks for an input."""
        self.data(name)
        links = Links(self, shallow=levels is not None)
        states = self.states([name], levels=levels, links=links)
        level, seen, steps = [name], {name}, {}
        assumptions, stopped, unchecked, depth = [], [], {}, 0
        while level:
            below = []
            for key in level:
                maker = self.producer(key)
                if maker is None:
                    assumptions.append(key)
                    continue
                if levels is not None and depth >= levels:
                    stopped.append(key)
                    continue
                followed, skipped, unused = [], [], []
                for edge in links.edges(key):
                    followed.append(edge.follows)
                    if edge.follows != edge.input:
                        skipped.append({"input": edge.input, "because": edge.follows})
                    unused += [{"input": edge.input, **item} for item in self._unused(edge)]
                    if edge.follows not in seen:
                        seen.add(edge.follows)
                        below.append(edge.follows)
                steps[key] = {
                    "operation": maker["name"],
                    "kind": maker["kind"],
                    "rests_on": list(dict.fromkeys(followed)),
                    **({"skipped": skipped} if skipped else {}),
                    **({"does_not_count": unused} if unused else {}),
                }
                self._collect_environment(key, maker, unchecked)
            level, depth = below, depth + 1
        return {
            "data": name,
            "state": states[name]["state"],
            "assumptions": [self._brief(self.data(k)) for k in assumptions],
            **({"stopped_at": stopped} if levels is not None else {}),
            "steps": steps,
            "environment_not_declared": unchecked,
        }

    def _collect_environment(self, key, maker, found):
        run = self.run_of(key)
        if maker["kind"] == "execute" and run:
            facts = run["facts"]
            label = f"{facts['program']['path']} ({facts['program']['digest'][:12]})"
            found.setdefault(f"{label} on {facts['host']}, {facts['cpu']}", []).append(key)

    def _brief(self, row):
        result = {"name": row["name"], "kind": row["kind"]}
        if row["path"]:
            result["path"] = row["path"]
        else:
            result["contents"] = self.contents(row)
        for key in ("about", "withdrawn"):
            if row[key]:
                result[key] = row[key]
        return result

    def assumptions(self):
        """Every assumption in the study: data that something rests on and nothing produces."""
        links, names = Links(self), self.names()
        used = {e.follows for n in names for e in links.edges(n)}
        rows = [self.data(n) for n in sorted(names) if not self.producer(n)]
        return [self._brief(r) for r in rows if r["kind"] == "claim" or r["name"] in used]

    def affects(self, name):
        """What to reconsider if this data changes or turns out to be wrong."""
        self.data(name)
        links = Links(self)

        def changed(key):
            return [o for o, e in links.users(key) if e.input == key and not e.ignored]

        def touched(key):
            return [o for o, e in links.users(key) if e.follows == key or not e.ignored]

        changes = self._reach([name], changed) - {name}
        both = self._reach([name], touched) - {name}
        order = [k for k in self._order(self._upstream(both, links), links) if k in both]
        return {
            "data": name,
            "may_change": [k for k in order if k in changes],
            "loses_support": [k for k in order if k not in changes],
            "ignored_by": [{"data": o, "because": e.follows}
                           for o, e in links.users(name) if e.input == name and e.ignored],
        }

    # Results and their state ---------------------------------------------------

    def run_of(self, data):
        """The operation that happened and made this result, or None."""
        row = self.records.data[data]
        if row["run"] is None:
            return None
        run, port = self.records.run(row["run"]), self.records.makers[data][1]
        return {**run, "port": port, "because": row["because"], "digest": run["outputs"][port]}

    def record(self, does, inputs, outputs, facts, *, origin=None, finished=None):
        return self.records.add_run(does, inputs, outputs, {**facts, "finished": finished or time.time()}, origin)

    def bind(self, data, run, because=None):
        self.records.put_data(data, run=run, because=because or {})

    def digest_of(self, row):
        """The digest of the current bytes, or None if there are none yet."""
        if row["path"]:
            return self._file_digest(row)
        if row["kind"] == "template":
            return self._recipe(row)
        if row["kind"] == "claim" and row["lean"]:  # its formal statement counts too
            text = self.contents(row)
            return text and digest(f"{text}\n{row['lean']}")
        if row["content"]:
            return row["content"]
        run = self.run_of(row["name"])
        return run and run["digest"]

    def _file_digest(self, row):
        full = self.root / row["path"]
        try:
            stat = full.stat()
        except FileNotFoundError:
            return None
        stamp = f"{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
        known = (self.records.data[row["name"]]["stamp"] or "").split(" ")
        if known[0] == stamp:
            return known[1]
        value = hash_file(full)
        # A second edit within the clock's resolution would keep the same stamp.
        if time.time() - stat.st_mtime > 2 and time.time() - stat.st_ctime > 2:
            try:
                self.records.put_data(row["name"], stamp=f"{stamp} {value}")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode & 0xFF not in _CANNOT_WRITE:
                    raise
                self.records.data[row["name"]]["stamp"] = f"{stamp} {value}"
        return value

    def recipe(self, op):
        """What an operation does, apart from its inputs: a command by digest, or its kind."""
        return self.digest_of(self.data(op["does"])) if op["kind"] == "execute" else op["does"]

    def _recipe(self, row):
        """The digest of what matters in a template.

        Cores set the thread limits, and GPUs, nodes and ranks are visible to
        the command too. Defaults are left out. Memory, time and the
        description do not count.
        """
        spec = self._spec(row)
        if "recipe" not in spec:
            size = {k: spec["resources"].get(k, usual) for k, usual in _COUNTED.items()}
            size = {k: v for k, v in size.items() if v != _COUNTED[k]}
            spec["recipe"] = digest(dumps([spec["argv"], spec["inputs"], spec["files"], spec["outputs"], size]))
        return spec["recipe"]

    def _spec(self, row):
        """The parsed contents of a template."""
        if row["content"] not in self._specs:
            self._specs[row["content"]] = json.loads(self.blobs.read(row["content"]))
        return self._specs[row["content"]]

    def template_spec(self, name):
        row = self._find(TEMPLATE + name)
        if row is None:
            raise Error(f"There is no template named {name!r}")
        spec = self._spec(row)
        return {
            "name": name,
            "about": row["about"],
            **({"deleted": True} if row["withdrawn"] else {}),
            **{k: spec[k] for k in ("argv", "inputs", "files", "outputs", "resources")},
        }

    def spec_of(self, op):
        """The template that a command uses."""
        return self._spec(self.data(op["does"]))

    def differences(self, key, op, run, links=None):
        """Why an operation that happened no longer matches the declared one."""
        found, ports, recipe = [], set(), self.recipe(op)
        if run["recipe"] != recipe:
            found.append({"changed": "command"})
        links = links or Links(self)
        own = self.own_names(op)
        for edge in links.edges(key):
            ports.add(edge.port)
            if edge.ignored:
                continue
            now, name = links.digest(edge.input), own.get(edge.port)
            used, old = split(run["inputs"].get(edge.port))
            if now != used:
                found.append({"changed": edge.input, "used": self._show_digest(used), "now": self._show_digest(now)})
            elif name != old and run["recipe"] == recipe:  # else the template changed what counts
                found.append({"changed": f"the file name of {edge.input}", "used": old, "now": name})
        found += [{"changed": p, "now": "no longer an input"} for p in run["inputs"].keys() - ports]
        return found

    def file_names(self, op):
        """{port: file name} that a command sees for each input it gets as a path.

        The template sets it, unless the file keeps its own. That is None if
        there is none, for what Praxic keeps.
        """
        if op["kind"] != "execute":
            return {}
        spec, found = self.spec_of(op), self.own_names(op)
        for port in op["inputs"]:
            folder, _, member = port.partition("/")
            if member:
                found[port] = f"{spec['files'][folder + '/']}/{member}"
            elif port in spec["files"]:
                found[port] = spec["files"][port]
        return found

    def own_names(self, op):
        """{port: file name} where the name counts like the contents, for ``{x:path:own}``.

        Names that the template sets are part of the command already.
        """
        if op["kind"] != "execute":
            return {}
        ways = self.spec_of(op)["inputs"]
        return {p: self.own_file_name(self.records.data[d]) for p, d in op["inputs"].items() if ways.get(p) == "own"}

    def own_file_name(self, row):
        """What the file behind data is called: yours, or the one a command created."""
        source = self.producer(row["name"])
        if source and source["kind"] == "execute":
            return PurePosixPath(self.spec_of(source)["outputs"][source["port"]]).name
        return PurePosixPath(row["path"]).name if row["path"] else None

    def _show_digest(self, key):
        """Short values are easier to read than their digests."""
        if key and self.blobs.has(key) and self.blobs.path(key).stat().st_size <= 40:
            try:
                return self.blobs.read(key).decode().strip()
            except (UnicodeDecodeError, Error):
                pass
        return key and key[:12]

    def states(self, names, *, levels=None, links=None):
        """{name: {state, reasons}} for these data and everything above them."""
        links = links or Links(self, shallow=levels is not None)
        nearby = self._upstream(names, links) if levels is None else self._within(names, levels, links)
        for key in self._order({k for k in nearby if k not in links.known}, links):
            if key in nearby and key not in links.known:
                links.known[key] = self._state(key, links)
        return {key: links.known[key] for key in nearby}

    @staticmethod
    def _within(ids, levels, links):
        found = level = set(ids)
        for _ in range(levels - 1):
            level = {k for key in level for k in links.above(key)} - found
            found = found | level
        return found

    def _state(self, key, links):
        row = self.records.data[key]
        if row["withdrawn"]:
            return {"state": WITHDRAWN, "reasons": [{"withdrawn": row["withdrawn"]}]}
        op = self.producer(key)
        if op is None:
            if row["path"] and self.digest_of(row) is None:
                return {"state": MISSING, "reasons": [{"missing": row["path"]}]}
            if row["content"] and not self.blobs.has(row["content"]):
                return {"state": MISSING, "reasons": [{"lost": key}]}
            return {"state": ASSUMED if row["kind"] == "claim" else CURRENT, "reasons": []}
        run = self.run_of(key)
        reasons = self.differences(key, op, run, links) if run else []
        state = CURRENT
        if run is None:
            state = NOT_RUN
        elif reasons:
            state = REVIEW if op["kind"] == "judgment" else OUT_OF_DATE
        for edge in links.edges(key):
            needs = {edge.follows} if edge.ignored else {edge.input, edge.follows}
            for other in sorted(needs, key=lambda n: self.records.data[n]["rank"]):
                above = links.known.get(other, {"state": CURRENT})["state"]
                if above in FINE:
                    continue
                reason = {"rests_on": other, "which_is": above}
                if reason in reasons:
                    continue
                reasons.append(reason)
                if above in (WITHDRAWN, UNSUPPORTED):
                    state = UNSUPPORTED
                elif state == CURRENT:
                    state = WAITING
        return {"state": state, "reasons": reasons}

    def check(self, *names, levels=None):
        """Compare results with what the graph says now. Runs nothing.

        Without names, checks everything. ``levels=1`` compares a result with
        its own inputs only and takes those inputs as they are.
        """
        if levels is not None and levels < 1:
            raise Error("Check at least one level")
        for name in names:
            self.data(name)
        names = names or self.names()
        if levels is None:
            states = self.states(names)
        else:
            states = {n: self.states([n], levels=levels)[n] for n in names}
        shown = {n: states[n] for n in names}
        counts = defaultdict(int)
        for entry in shown.values():
            counts[entry["state"]] += 1
        return {
            "current": counts.keys() <= FINE,
            "counts": dict(counts),
            "problems": {k: v for k, v in shown.items() if v["state"] not in FINE},
        }

    def listing(self):
        data = []
        for name in self.names():
            row, maker = self.data(name), self.producer(name)
            brief = self._brief(row) if row["path"] or row["content"] else {"name": name, "kind": "file"}
            data.append({**brief, **({"from": maker["name"]} if maker else {})})
        return {
            "data": data,
            "templates": [self.template_spec(n) for n in self.templates()],
            "operations": [
                {"name": op["name"], "kind": op["kind"], **self._template_of(op),
                 "inputs": op["inputs"], "outputs": op["outputs"]}
                for op in self.operations()
            ],
        }
