"""The logical graph: data, operations, and which output depends on which input.

Everything lives in three tables, see records.py. There is no log of edits.
Whether a result is up to date is worked out on request, by comparing the
operation that made it with the declared one.
"""

import json
import os
import re
import time
from collections import defaultdict
from collections.abc import Mapping
from contextlib import contextmanager
from difflib import get_close_matches
from fnmatch import fnmatchcase
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath

from ..store import Blobs, Digests, Error, digest, dumps, report_read_errors
from .links import Links
from .records import TEMPLATE, Records, change, consistent, split

# States, from the most to the least serious.
WITHDRAWN = "withdrawn"
UNSUPPORTED = "unsupported"
MISSING = "missing"
NOT_RUN = "not run"
REVIEW = "needs review"
OUT_OF_DATE = "out of date"
WAITING = "waiting"
UNFOLLOWED = "not followed"  # a decision whose steps are not declared, or cannot be
UNCHOSEN = "no longer chosen"  # a step that its decision does not name any more
ASSUMED = "assumed"  # a claim that nothing supports. Fine, but not established
CURRENT = "current"
FINE = {CURRENT, ASSUMED}
_STATES = (CURRENT, ASSUMED, NOT_RUN, OUT_OF_DATE, WAITING, UNFOLLOWED, REVIEW, UNCHOSEN, WITHDRAWN,
           UNSUPPORTED, MISSING)

# How a resource changes what a command does. More memory or time does not.
_COUNTED = {"cores": 1, "gpus": 0, "nodes": 1, "ranks": 1}  # with their defaults

_NAME = re.compile(r"[^\s{}=:,][^\s{}=,]*")


def text_of(value):
    """How a command sees a value: strings as they are, anything else as JSON."""
    return value if isinstance(value, str) else dumps(value)


def check_name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise Error(f"Invalid name {name!r}. Leave out spaces, commas, '=' and braces")
    return name


def _suggest(name, candidates):
    matches = get_close_matches(name, candidates, n=3, cutoff=0.65)
    return ". Did you mean " + ", ".join(map(repr, matches)) + "?" if matches else ""


@consistent
class Graph:
    FINE = FINE

    def __init__(self, root, *, create=False, read_only=False):
        self.root = Path(root).resolve()
        self.home = self.root / ".praxic"
        path = self.home / "study.db"
        if create and read_only:
            raise Error("Cannot create a read-only study")
        if create:
            self.home.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            raise Error(f"No study in {self.root}. Create one with: praxic init")
        self.blobs = Blobs(self.home / "blobs")
        self.records = Records(path, read_only=read_only)
        self.read_only = read_only
        self.looking = self.records.looking
        self.digests = Digests(self.home / "digests.db", create=create, read_only=read_only)
        self._specs = {}  # {command: the same, parsed}

    @contextmanager
    def edit(self, *, pretend=False):
        if self.read_only:
            raise Error("This study was opened read-only")
        if not self.records.db.in_transaction:
            self._check_edit()
        with self.records.edit(pretend=pretend):
            yield

    def _check_edit(self):
        """Study refuses edits here that could collide with another host."""

    def close(self):
        self.records.db.close()
        self.digests.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # Data -----------------------------------------------------------------

    def _find(self, name):
        row = self.records.data.get(name)
        return None if row and row["kind"] == "template" else row

    def data(self, name):
        row = self._find(name)
        if row is None:
            if op := self.records.ops.get(name):
                raise Error(f"{name!r} is an operation. Name its data explicitly: "
                            + ", ".join(op["outputs"].values()))
            raise Error(f"There is no data named {name!r}" + _suggest(name, self.names()))
        return row

    def _results(self, name):
        """Expand only where the caller is asking for results, never on a destructive edit."""
        if self._find(name):
            return [name]
        if op := self.records.ops.get(name):
            return list(op["outputs"].values())
        raise Error(f"There is no data named {name!r} or operation with that name"
                    + _suggest(name, [*self.names(), *self.records.ops]))

    def _result(self, name):
        results = self._results(name)
        if len(results) != 1:
            raise Error(f"Choose one result of {name!r}: " + ", ".join(results))
        return results[0]

    def _targets(self, names):
        return [result for name in names for result in self._results(name)]

    def _unknown_name(self, name):
        candidates = set(self.names()).union(self.records.ops, self.templates())
        return Error(f"No data, operation or template named {name!r}" + _suggest(name, candidates))

    def names(self):
        """All data that a researcher named, in the order of declaration."""
        return [name for name, row in self.records.data.items() if row["kind"] != "template"]

    def operations(self, *kinds):
        """Declared operations, all or those of some kinds."""
        return [op for op in self.records.ops.values() if not kinds or op["kind"] in kinds]

    def templates(self):
        return [n.removeprefix(TEMPLATE) for n, r in self.records.data.items() if r["kind"] == "template"]

    def _put(self, name, kind, **fields):
        """Declare data, or change what is declared under the same name."""
        check_name(name)
        fields = {k: v for k, v in fields.items() if v is not None}
        if "path" in fields:
            fields["content"] = None
        elif "content" in fields:
            fields["path"] = None
        with self.edit():
            old = self._find(name)
            if old is None:
                if name in self.records.ops:
                    raise Error(f"{name!r} is already an operation")
            elif old["kind"] != kind:
                raise Error(f"{name!r} is already a {old['kind']}")
            elif kind != "claim" and self.producer(name):
                raise Error(f"{name!r} is produced by an operation")
            if old is None or any(old[k] != v for k, v in fields.items()):
                self.records.put_data(name, kind=kind, **fields)
        return name

    def file(self, name, path=None, *, about=None):
        """A file that already exists. Its current bytes count, not a saved version.

        A relative path stays relative, also outside the study. So a study can
        move together with the files next to it.
        """
        if (step := self.step(name)) and self.producer(name) is None:
            raise Error(f"{name!r} was written in {step['name']!r}, a step that {step['chosen']} chose. "
                        "Choose another name for the file")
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

    @change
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

    @change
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
            self.data(name)
            affected = self.affects(name)  # before the claims it carries stop counting
            self.records.put_data(name, withdrawn=reason)
        return affected

    @change
    def restore(self, name):
        self.data(name)
        self.records.put_data(name, withdrawn=None)

    # Templates and operations ------------------------------------------------

    def _operation(self, name):
        op = self.records.ops.get(name)
        if op is None:
            raise Error(f"There is no operation named {name!r}" + _suggest(name, self.records.ops))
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

    def step(self, data):
        """The operation that a decision chose and that makes this, or that this value was written for."""
        name = self.records.makers.get(data, (self.records.inline.get(data),))[0]
        op = self.records.ops.get(name)
        return op if op and "chosen" in op else None

    def is_part_of_step(self, data):
        """Whether only the chosen step that this value was written for uses it. Then the step says it all."""
        return data in self.records.inline and len(self.records.users[data]) == 1 and self.step(data) is not None

    def needs(self, data):
        """The inputs of its producer, and the decision without which it would not be there."""
        op, step = self.producer(data), self.step(data)
        return [*(op["inputs"].values() if op else ()), *([step["chosen"]] if step else ())]

    def is_decision(self, data):
        """Whether these contents say which steps come next."""
        op = self.producer(data)
        return bool(op and op["kind"] == "execute" and self.spec_of(op).get("chooses") == op["port"])

    def declaration(self, op):
        """All that ``use`` said about an operation, to see if someone changed it since."""
        return {"does": op["does"], "inputs": op["inputs"], "outputs": op["outputs"],
                "values": {p: self.records.data[op["inputs"][p]]["content"] for p in op.get("inline", ())}}

    def _connect(self, name, does, inputs, outputs, *, inline=(), chosen=None):
        """Create an operation, or replace the inputs of the one with this name.

        ``chosen`` is the decision that it comes from. Without one it is
        somebody's own, also if a decision chose it before.
        """
        check_name(name)
        if self._find(name):
            raise Error(f"{name!r} is already data")
        old = self.records.ops.get(name)
        kind = "execute" if does.startswith(TEMPLATE) else does
        if old and old["kind"] != kind:
            raise Error(f"{name!r} is already a {old['kind']} operation")
        for source in inputs.values():
            self.data(source)  # nothing else keeps an operation from naming what is not there
        if kind == "execute" and does not in self.records.data:
            raise Error(f"There is no template named {does.removeprefix(TEMPLATE)!r}")
        known = {d: p for p, d in old["outputs"].items()} if old else {}
        for port, target in outputs.items():
            row = self.data(target)
            if known.pop(target, None) == port:
                continue
            if maker := self.producer(target):
                dropped = "chosen" in maker and self.states([target])[target]["state"] == UNCHOSEN
                raise Error(f"{target!r} is already produced by {maker['name']!r}" + (
                    f", a step that is no longer chosen. Choose another name, or remove that step with praxic remove "
                    f"{maker['name']} --cascade" if dropped else ""))
            if row["path"] or row["kind"] == "file" and row["content"]:
                raise Error(f"{target!r} is an existing file. Choose another name for the output")
        op = self.records.put_op(name, does, inputs, outputs, inline=inline, chosen=chosen)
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
        elif self.records.users.get(name) or self.records.chosen.get(name):
            raise Error(f"{name!r} would lose its producer, but other operations use it")
        else:
            self.records.drop_data(name)

    def _drop_op(self, name):
        """Remove an operation and its rules. What it made stays, without a run."""
        for made in self.records.ops[name]["outputs"].values():
            self.records.put_data(made, run=None, because={})
        self.records.drop_op(name)
        for one in self.records.rules_of(name):
            self.records.drop_rule(one["id"])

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
            for one in self.records.rules_of(operation):
                if one["input"] == input and one["output"] in made:
                    self.records.drop_rule(one["id"])
        return self.map(operation=operation)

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
            with self.edit(pretend=True):
                return {"preview": True, **self._say(
                    depends, input, because, given, template, operation, outputs)}
        outputs, because = self._write(depends, input, because, given, template, operation, outputs)
        return {"depends": bool(depends), **self._effect(input, because, template, operation, outputs)}

    def _write(self, depends, input, because, given, template, operation, outputs, *, marked=False):
        """Write a rule for each output, with what the claim is made for as it is now."""
        with self.edit():
            spec, op, outputs = self._place(input, template, operation, outputs)
            because = because and self._result(because)
            claim = because and self.data(because)
            if claim and claim["kind"] != "claim":
                raise Error(f"{because!r} is a {claim['kind']}. Only a claim can be the reason")
            if not depends and not claim:
                raise Error("Say because of which claim")
            given = self._given(given, input, depends, spec, op) if claim else {}
            owner = operation or TEMPLATE + template
            for output in outputs:
                rule, same = {"depends": depends, "claim": because, "given": given}, None
                for one in self.records.rules_of(owner):
                    if (one["output"], one["input"]) != (output, input):
                        continue
                    if all(one[k] == v for k, v in rule.items()):
                        same = one
                    elif claim is None or one["claim"] is None or one["depends"] != depends:
                        self.records.drop_rule(one["id"])
                if same:
                    # Saying it again, as a script does, is not a new look at the claim.
                    self.records.put_rule(id=same["id"], marked=min(same["marked"], marked))
                elif claim or op:
                    self.records.put_rule(owner=owner, output=output, input=input, **rule, marked=int(marked),
                                          pinned=self._pins(owner, given) if claim else {})
        return outputs, because

    def _pins(self, owner, given):
        """What a claim is made for, as it is now: the command as '', and the given inputs."""
        command = self.recipe(self.records.ops[owner]) if owner in self.records.ops else (
            self._recipe(self.records.data[owner]))
        return {"": command, **{p: (row := self._find(d)) and self.digest_of(row) for p, d in given.items()}}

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
            row = self.data(self._result(source) if source is not None else known[port])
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
        for one in self.records.rules_of(of):
            if (one["input"] not in {*inputs, *folders} or one["output"] not in outputs
                    or not one["given"].keys() <= set(inputs)):
                self.records.drop_rule(one["id"])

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
            elif TEMPLATE + name in self.records.data:
                template = name
            elif name not in self.records.ops:
                raise self._unknown_name(name)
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
        for one in self.records.rules.values():
            if one["claim"] is None or claim not in (None, one["claim"]):
                continue
            now = self._pins(one["owner"], one["given"])
            if None not in now.values() and now != one["pinned"]:  # without contents there is nothing to look at
                found.append({**one, "pinned": now})
        return found

    # Removing ------------------------------------------------------------------------

    def _sweep_templates(self, names):
        """Of these templates, a removed one goes for good with its last operation."""
        for name in names:
            row = self.records.data.get(name)
            if row and self._spec(row).get("deleted") and all(op["does"] != name for op in self.records.ops.values()):
                for one in self.records.rules_of(name):
                    self.records.drop_rule(one["id"])
                self.records.drop_data(name)

    @change
    def remove_template(self, name):
        """Allow no new operations. It disappears when no operation uses it any more."""
        spec = {k: v for k, v in self.template_spec(name).items() if k not in ("name", "about")}
        users = [op["name"] for op in self.operations("execute") if op["does"] == TEMPLATE + name]
        with self.edit():
            self.records.put_data(TEMPLATE + name, command=json.dumps({**spec, "deleted": True}))
            self._sweep_templates([TEMPLATE + name])
        return {"template": name, "kept_for": users}

    def remove(self, name, *, cascade=False):
        """Remove data or an operation. Everything that needs it must go too."""
        with self.edit():
            records, doomed, todo = self.records, {}, [name]
            if self._find(name) is None:
                self._operation(name)
            while todo:
                if (key := todo.pop()) in doomed:
                    continue
                if row := records.data.get(key):
                    doomed[key] = row["kind"]
                    maker = records.makers.get(key) or (step := self.step(key)) and (step["name"],)
                    todo += [*records.users.get(key, ()), *records.chosen.get(key, ()), *(maker[:1] if maker else ())]
                else:
                    doomed[key] = "operation"
                    # Claims outlive their judgment or proof and become assumptions.
                    op = records.ops[key]
                    todo += [d for d in op["outputs"].values() if records.data[d]["kind"] != "claim"]
                    if "chosen" in op:  # its values came from the decision too
                        todo += [op["inputs"][port] for port in op.get("inline", ())]
            reasons = [r for r in records.rules.values() if r["claim"] in doomed and r["owner"] not in doomed]
            if reasons and not cascade:
                raise Error(f"{name!r} is a reason in the map of {reasons[0]['owner'].removeprefix(TEMPLATE)!r}")
            if len(doomed) > 1 and not cascade:
                raise Error(f"This also removes {', '.join(sorted(n for n in doomed if n != name))}")
            for one in reasons:
                if one["owner"] in records.ops:
                    # Without its claim an operation's own statement still replaces the template's.
                    records.put_rule(id=one["id"], depends=1, claim=None, given={}, pinned={})
                else:
                    records.drop_rule(one["id"])
            gone = [k for k, kind in doomed.items() if kind == "operation"]
            used = {records.ops[key]["does"] for key in gone}
            given = {d for one in records.rules.values() for d in one["given"].values()}
            for op in [records.ops[key] for key in gone]:
                # A value that was only written for this operation goes with it.
                for value in (op["inputs"][port] for port in op.get("inline", ())):
                    if records.users[value].keys() <= doomed.keys() and value not in given:
                        doomed.setdefault(value, "file")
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
    def _reach(names, step, levels=None):
        found, level = set(names), list(names)
        while level and levels != 0:
            level = {key for source in level for key in step(source) if key not in found}
            found.update(level)
            if levels is not None:
                levels -= 1
        return found

    def _require_acyclic(self, names):
        """Only real inputs and choices can form a circle. See Links.evidence for claims."""
        start = [n for n in names if self.records.users.get(n) or self.records.chosen.get(n)]
        if not start:
            return

        self._sorted({key: set(self.needs(key)) for key in self._reach(start, self.needs)})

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
        results = self._results(name)
        if len(results) > 1:
            return {"operation": name, "results": [self.trace(n, levels=levels) for n in results]}
        name = results[0]
        links = Links(self, shallow=levels is not None)
        states = self.states([name], levels=levels, links=links)
        level, seen, steps = [name], {name}, {}
        assumptions, stopped, depth = [], [], 0
        while level:
            below = []
            for key in level:
                maker, step = self.producer(key), links.step(key)
                if maker is None and step is None:
                    assumptions.append(key)
                    continue
                if levels is not None and depth >= levels:
                    stopped.append(key)
                    continue
                by = step and step["chosen"]
                if by and by not in seen:
                    seen.add(by)
                    below.append(by)
                if maker is None:
                    steps[key] = {"operation": step["name"], "kind": "value", "rests_on": [], "chosen_by": by,
                                  "contents": self.contents(self.data(key))}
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
                    **({"chosen_by": by} if by else {}),
                    **({"skipped": skipped} if skipped else {}),
                    **({"does_not_count": unused} if unused else {}),
                }
            level, depth = below, depth + 1
        return {
            "data": name,
            "state": states[name]["state"],
            "assumptions": [self._brief(self.data(k)) for k in assumptions],
            **({"stopped_at": stopped} if levels is not None else {}),
            "steps": steps,
            "environment_not_declared": self._trace_environment(steps, links),
        }

    def _trace_environment(self, steps, links):
        """Only the completed trace tells us which builds are visible to the reader."""
        found = {}
        for key, step in steps.items():
            maker = links.maker(key)
            if step["kind"] != "execute" or not (run := self.run_of(key)):
                continue
            facts = run["facts"]
            path, used = facts["program"]["path"], facts["program"]["digest"]
            machine = f"{facts['host']}, {facts['cpu']}"
            label = f"{path} ({used[:12]}) on {machine}"
            binary = self._program_input(maker, run)
            if binary in steps and binary in step["rests_on"] and (built := links.digest(binary)):
                if used == built:
                    label = machine
                else:
                    label += f" (program digest differs from {binary} {built[:12]})"
            found.setdefault(label, []).append(key)
        return found

    def _program_input(self, op, run):
        """Find the staged executable. Other files can have identical bytes."""
        path = run["facts"]["program"]["path"]
        # A newer recipe may have assigned this path to a different input.
        if not os.path.isabs(path) and run["recipe"] == self.recipe(op):
            for port, file in self.file_names(op).items():
                # With :own the build may now supply a different file name.
                _, own = split(run["inputs"].get(port))
                if (own or file) == path:
                    return op["inputs"][port]
        return None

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
        rows = [self.data(n) for n in sorted(names) if not self.producer(n) and not links.step(n)]
        return [self._brief(r) for r in rows if r["kind"] == "claim" or r["name"] in used]

    def affects(self, name, *, levels=None):
        """What to reconsider if this data changes or turns out to be wrong."""
        if levels is not None and levels < 1:
            raise Error("Follow at least one level")
        results = self._results(name)
        if len(results) > 1:
            return {"operation": name, "results": [self.affects(n, levels=levels) for n in results]}
        name = results[0]
        links = Links(self)

        def changed(key):
            return [o for o, e in links.users(key) if e.input == key and not e.ignored]

        def touched(key):
            # A step keeps its value if its decision changes, but may lose its place.
            return [*(o for o, e in links.users(key) if e.follows == key or not e.ignored), *links.chosen(key)]

        # A short path through a claim can hide a longer path through actual inputs.
        # Limit the results shown, keeping the classification of the full walk.
        changes = self._reach([name], changed)
        both = self._reach([name], touched, levels) - {name}
        if levels is None:
            order = [k for k in self._order(self._upstream(both, links), links) if k in both]
        else:
            order = self._sorted({k: links.above(k) & both for k in both})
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

    @change
    def record(self, does, inputs, outputs, facts, *, origin=None, finished=None):
        return self.records.add_run(does, inputs, outputs, {**facts, "finished": finished or time.time()}, origin)

    @change
    def bind(self, data, run, because=None):
        self.records.put_data(data, run=run, because=because or {})

    def digest_of(self, row):
        """The digest of the current bytes, or None if there are none yet."""
        if row["path"]:
            return self._file_digest(row)
        if row["kind"] == "claim" and row["lean"]:  # its formal statement counts too
            text = self.contents(row)
            return text and digest(f"{text}\n{row['lean']}")
        if row["content"]:
            return row["content"]
        run = self.run_of(row["name"])
        return run and run["digest"]

    def _file_digest(self, row):
        return self.digests.of(self.root / row["path"])

    def recipe(self, op):
        """What an operation does, apart from its inputs: a command by digest, or its kind."""
        return self._recipe(self.records.data[op["does"]]) if op["kind"] == "execute" else op["does"]

    def _recipe(self, row):
        """The digest of what matters in a template.

        Cores set the thread limits, and GPUs, nodes and ranks are visible to
        the command too. Captured environment settings count. Defaults,
        memory, time and the description do not count.
        """
        spec = self._spec(row)
        if "recipe" not in spec:
            size = {k: spec["resources"].get(k, usual) for k, usual in _COUNTED.items()}
            size = {k: v for k, v in size.items() if v != _COUNTED[k]}
            recipe = [spec["argv"], spec["inputs"], spec["files"], spec["outputs"], size]
            if spec.get("env"):
                recipe.append(spec["env"])
            spec["recipe"] = digest(dumps(recipe))
        return spec["recipe"]

    def _spec(self, row):
        """The parsed contents of a template."""
        if row["command"] not in self._specs:
            self._specs[row["command"]] = json.loads(row["command"])
        return self._specs[row["command"]]

    def template_spec(self, name):
        row = self.records.data.get(TEMPLATE + name)
        if row is None:
            raise Error(f"There is no template named {name!r}" + _suggest(name, self.templates()))
        spec = self._spec(row)
        return {
            "name": name,
            "about": row["about"],
            **({"deleted": True} if spec.get("deleted") else {}),
            **{k: spec[k] for k in ("env", "chooses", "limit", "scope") if spec.get(k)},
            **{k: spec[k] for k in ("argv", "inputs", "files", "outputs", "resources")},
        }

    def spec_of(self, op):
        """The template that a command uses."""
        return self._spec(self.records.data[op["does"]])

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
            if step := links.step(key):
                return self._by_choice(step, CURRENT, [], links)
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
                if above in FINE or "chosen" in op and self.records.inline.get(other) == op["name"] and (
                        above not in (WITHDRAWN, MISSING)):
                    continue  # the choice speaks for the values it gave
                reason = {"rests_on": other, "which_is": above}
                if reason in reasons:
                    continue
                reasons.append(reason)
                state = self._below(state, above)
        found = self._by_choice(op, state, reasons, links) if "chosen" in op else {"state": state, "reasons": reasons}
        if found["state"] == CURRENT and (why := links.steps(key)[1]):
            return {"state": UNFOLLOWED, "reasons": [{"not_followed": why}]}
        return found

    def _by_choice(self, step, state, reasons, links):
        """What the state becomes, considering whether its decision still wants this step."""
        by = step["chosen"]
        steps, why = links.steps(by)
        above = links.known.get(by, {"state": UNFOLLOWED if why else CURRENT})["state"]
        if above == UNCHOSEN or above in FINE and step["name"] not in steps:
            why = {"rests_on": by, "which_is": above} if above == UNCHOSEN else {"no_longer_chosen_by": by}
            return {"state": UNCHOSEN, "reasons": [why, *(r for r in reasons if r != why)]}
        if above not in FINE:
            return {"state": self._below(state, above), "reasons": [*reasons, {"rests_on": by, "which_is": above}]}
        return {"state": state, "reasons": reasons}

    @staticmethod
    def _below(state, above):
        """What a result becomes if something that it rests on is not fine."""
        if above in (WITHDRAWN, UNSUPPORTED, UNCHOSEN):
            return UNSUPPORTED
        return WAITING if state == CURRENT else state

    def check(self, *names, levels=None):
        """Compare results with what the graph says now. Runs nothing.

        Without names, checks everything. ``levels=1`` compares a result with
        its own inputs only and takes those inputs as they are.
        """
        return self._check_report({n: links.known[n] for n, links in self._checked(names, levels)})

    def _checked(self, names, levels):
        """Share the walk with observers. Each depth limit starts at its own target."""
        if levels is not None and levels < 1:
            raise Error("Check at least one level")
        names = self._targets(names) if names else [n for n in self.names() if not self.is_part_of_step(n)]
        if levels is None:
            links = Links(self)
            self.states(names, links=links)
            for name in names:
                yield name, links
        else:
            for name in names:
                links = Links(self, shallow=True)
                self.states([name], levels=levels, links=links)
                yield name, links

    @staticmethod
    def _check_report(shown):
        counts = defaultdict(int)
        for entry in shown.values():
            counts[entry["state"]] += 1
        return {
            "current": counts.keys() <= FINE,
            "counts": dict(counts),
            "problems": {k: v for k, v in shown.items() if v["state"] not in FINE},
        }

    @staticmethod
    def _input_mapping(inputs, example='inputs={"threads": 4}'):
        if inputs is None:
            return {}
        if not isinstance(inputs, Mapping) or not all(isinstance(k, str) for k in inputs):
            raise Error(f"Expected inputs to be a mapping from input names, for example {example}")
        return inputs

    def _select(self, template, state, inputs, name, *, table=False, only=None, report=None):
        """Filter declarations first. Compute freshness once, and only if needed."""
        spec = self.template_spec(template) if template is not None else None
        if state is not None and state not in _STATES:
            raise Error(f"Unknown state {state!r}. Choose from " + ", ".join(_STATES))
        wanted = {p: text_of(v).encode() for p, v in self._input_mapping(inputs).items()}
        for port in wanted:
            if spec and port not in spec["inputs"] and port.partition("/")[0] + "/" not in spec["inputs"]:
                raise Error(f"{template!r} has no input {port!r}")

        def matches(op):
            if not wanted.keys() <= op["inputs"].keys():
                return False
            rows = {p: self.data(op["inputs"][p]) for p in wanted}
            # Try stored digests before filters that require opening files.
            for port in sorted(rows, key=lambda p: bool(rows[p]["path"] or rows[p]["lean"])):
                as_value = op["kind"] == "execute" and self.spec_of(op)["inputs"].get(port) == "value"
                if not self._matches(rows[port], wanted[port], as_value):
                    return False
            return True

        ops, made = [], set()
        for op in self.operations():
            if only is not None and op["name"] not in only:
                continue
            if spec and op["does"] != TEMPLATE + template:
                continue
            outputs = op["outputs"].values()
            if name is not None and not fnmatchcase(op["name"], name):
                outputs = [d for d in outputs if fnmatchcase(d, name)]
            if outputs and (not wanted or matches(op)):
                ops.append(op)
                made.update(outputs)
        names = [n for n in self.names() if n in made or (
            only is None and not (spec or wanted) and n not in self.records.makers and (name is None or fnmatchcase(n, name)))]
        if table:
            states = self.states([n for op in ops for n in op["outputs"].values()])
        else:
            states = self.states(names) if state is not None or only is not None else {}
        if state is not None:
            names = [n for n in names if states[n]["state"] == state]
        selected = set(names)
        ops = [op for op in ops if any(n in selected for n in op["outputs"].values())]
        return names, ops, states

    def _matches(self, row, value, as_value):
        """Compare bytes, allowing the line ending removed by a value argument."""
        if row["path"]:
            try:
                with (self.root / row["path"]).open("rb") as source:
                    data = source.read(len(value) + 3)
            except FileNotFoundError:
                return False
            return (data.removesuffix(b"\n").removesuffix(b"\r") if as_value else data) == value
        key = self.digest_of(row)
        if not as_value:
            return key == digest(value)
        return any(key == digest(data) for ending in (b"", b"\n", b"\r", b"\r\n")
                   if (data := value + ending).removesuffix(b"\n").removesuffix(b"\r") == value)

    @report_read_errors
    def listing(self, *, template=None, state=None, inputs=None, name=None):
        """List declarations, optionally filtering by template, state, input contents and name glob."""
        templates = self.templates()
        report = {}
        names, ops, states = self._select(template, state, inputs, name, report=report)
        if template is not None or state is not None or inputs or name is not None:
            used = {op["does"] for op in ops}
            templates = [t for t in templates if TEMPLATE + t in used]
        data = []
        for name in names:
            row, maker = self.data(name), self.producer(name)
            brief = self._brief(row) if row["path"] or row["content"] else {"name": name, "kind": "file"}
            if state is not None:
                brief.update({k: v for k, v in states[name].items() if k != "reasons"})
            data.append({**brief, **({"from": maker["name"]} if maker else {})})
        return {
            **report,
            "data": data,
            "templates": [self.template_spec(n) for n in templates],
            "operations": [
                {"name": op["name"], "kind": op["kind"], **self._template_of(op),
                 "inputs": op["inputs"], "outputs": op["outputs"],
                 **({"chosen_by": op["chosen"]} if "chosen" in op else {})}
                for op in ops
            ],
        }
