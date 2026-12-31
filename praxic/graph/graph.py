"""The logical graph: data, operations, and which output depends on which input.

Everything lives in three tables, see records.py. There is no log of edits.
Whether a result is up to date is worked out on request, by comparing the
operation that made it with the declared one.
"""

import functools
import json
import os
import re
import time
from collections import Counter, defaultdict
from collections.abc import Mapping
from difflib import get_close_matches
from fnmatch import translate
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from ..store import Blobs, Digests, Error, block, digest, dumps, report_read_errors
from .links import Links
from .records import TEMPLATE, Records, change, consistent, split
from .select import HIDDEN, STALE, asked, check_tag, decide, parse, word_of

# States, from the most to the least serious.
WITHDRAWN = "withdrawn"
UNSUPPORTED = "unsupported"
MISSING = "missing"
NOT_RUN = "not run"
REVIEW = "needs review"
OUT_OF_DATE = "out of date"
WAITING = "waiting"
AWAITING = "awaiting-input"  # work in a batch that waits for what another batch computes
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


class Aim(NamedTuple):
    """The data that a command is about, see ``Graph._aim``."""

    names: list
    hidden: list = []  # these match too, but a tag leaves them out
    needed: list = []  # a tag hides these, but they have a problem and something visible rests on them
    every: bool = False  # nobody named or chose anything
    chosen: bool = False  # by a condition
    include_hidden: bool = False  # even when looking again after new steps were declared


@consistent
class Graph:
    FINE = FINE
    WORDS = (*map(word_of, _STATES), STALE)  # what a condition calls the states

    def __init__(self, root, *, create=False, read_only=False):
        self.root = Path(root).resolve()
        self.home = self.root / ".praxic"
        if create and read_only:
            raise Error("Cannot create a read-only study")
        if create:
            self.home.mkdir(parents=True, exist_ok=True)
        elif not any((self.home / name).exists() for name in ("changes", "study.db")):
            raise Error(f"No study in {self.root}. Create one with: praxic init")
        self.blobs = Blobs(self.home / "blobs")
        self.records = Records(self.home, create=create, read_only=read_only)
        self.read_only = read_only
        self.looking = self.records.looking
        self.digests = Digests(self.home / "digests.json")
        self._specs = {}  # {command: the same, parsed}

    @block
    def edit(self, *, pretend=False):
        """Keep all changes in the block, or none.

        If another machine changes the study before the block ends, this raises
        ``Conflict`` and saves nothing. Then run the block again.
        """
        if self.read_only:
            raise Error("This study was opened read-only")
        if not self.records.db.in_transaction:
            self._check_edit()
        with self.records.edit(pretend=pretend, ask=True):
            yield

    def _check_edit(self):
        """Study refuses edits here while an older version still has work."""

    def close(self):
        self.records.close()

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

    @change
    def _put(self, name, kind, **fields):
        """Declare data, or change what is declared under the same name."""
        check_name(name)
        fields = {k: v for k, v in fields.items() if v is not None}
        if "path" in fields:
            fields["content"] = None
        elif "content" in fields:
            fields["path"] = None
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

    @change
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

    @change
    def withdraw(self, name=None, reason=None, *, select=None, include_hidden=False):
        if not reason or not reason.strip():
            raise Error("Say why you withdraw it")
        with self.edit():
            if select is None and name is not None:
                self.data(name)
                affected = self.affects(name)  # before the claims it carries stop counting
                self.records.put_data(name, withdrawn=reason)
                self.records.decided_here(name)
                return affected
            report = self._each(name, select, include_hidden, self.affects, acting=True)
            for one in report["results"]:
                self.records.put_data(one["data"], withdrawn=reason)
                self.records.decided_here(one["data"])
        return report

    @change
    def restore(self, name=None, *, select=None, include_hidden=False):
        if select is None and name is not None:
            self.data(name)
            self.records.put_data(name, withdrawn=None)
            self.records.decided_here(name)
            return {"restored": [name]}
        found = self._each(name, select, include_hidden, lambda n, _links: n, acting=True)
        for one in found["results"]:
            self.records.put_data(one, withdrawn=None)
            self.records.decided_here(one)
        return {"restored": found.pop("results"), **found}

    # Tags ---------------------------------------------------------------------------

    @change
    def tag(self, tag, *names, select=None, include_hidden=False, hide=None, about=None):
        """Mark data with a word of your own. Nothing about a result depends on it.

        An operation stands for all its results. ``hide=True`` leaves data with
        this tag out of views by default, and ``hide=False`` shows it again.
        """
        if tag not in self.records.tags:  # an import may have brought one that you could not choose
            check_tag(tag, self.WORDS)
        records, settings = self.records, {k: v for k, v in (("hidden", hide), ("about", about)) if v is not None}
        if names or select is not None:
            aim = self._aim(names, select, include_hidden, acting=True)
        elif settings:
            aim = Aim([])
        else:
            raise Error("Name what to tag, or choose it with a condition")
        report = {"tag": tag}
        if select is not None:
            self._mention(report, aim, aim.names)
            report["selected"] = len(aim.names)
            if not aim.names:  # then nothing happens, also not to the tag itself
                return {**report, "added": 0, **self.tags().get(tag, {})}
        new = tag not in records.tags
        report.update({"new": True} if new else {})
        if new and (similar := get_close_matches(tag, records.tags, n=3, cutoff=0.65)):
            report["similar"] = similar
        if new or any(records.tags[tag][k] != v for k, v in settings.items()):
            records.put_tag(tag, **settings)
        # Also if an import put it there, so that it stays when the other study drops it.
        added = [n for n in dict.fromkeys(aim.names) if "" not in records.tagged.get(n, {}).get(tag, ())]
        for name in added:
            records.attach(name, tag)
        return {**report, "added": len(added), **self.tags()[tag]}

    @change
    def untag(self, tag, *names, select=None, include_hidden=False):
        """Take a tag off data."""
        self._known_tag(tag)
        if not names and select is None:
            raise Error(f"Name what to take {tag!r} off. To forget the tag: praxic remove --tag {tag}")
        aim = self._aim(names, select, include_hidden, acting=True)
        report = {"tag": tag} if select is None else self._mention({"tag": tag}, aim, aim.names)
        gone = [n for n in dict.fromkeys(aim.names) if tag in self.records.tagged.get(n, ())]
        for name in gone:
            self.records.detach(name, tag)
        return {**report, **({"selected": len(aim.names)} if select is not None else {}),
                "taken_off": len(gone), **self.tags()[tag]}

    def tags(self):
        """{tag: how many data have it, whether it hides them by default, and what it means}"""
        counts = Counter(tag for tags in self.records.tagged.values() for tag in tags)
        return {tag: {"items": counts[tag], "hides": row["hidden"], **({"about": row["about"]} if row["about"] else {})}
                for tag, row in sorted(self.records.tags.items())}

    @change
    def remove_tag(self, tag):
        """Forget a tag, also on everything that has it. The data stay."""
        self._known_tag(tag)
        count = self.tags()[tag]["items"]
        self.records.drop_tag(tag)
        return {"tag": tag, "removed_from": count}

    def _known_tag(self, tag):
        if tag not in self.records.tags:
            raise Error(f"There is no tag {tag!r}" + _suggest(str(tag), self.records.tags))

    # Choosing data --------------------------------------------------------------------

    @report_read_errors
    def _aim(self, names=(), select=None, include_hidden=False, links=None, *, among=None, acting=False, words=None,
             known_tags=()):
        """What a command is about: named data, what a condition matches, or everything.

        Named data are never left out. Otherwise data with a tag that hides them
        are, unless they match because of one of those tags. If hidden data have a
        problem and anything visible rests on them, they are ``needed``. A view shows
        these. With ``acting`` they stay out, since nobody asked to touch them.
        """
        if names:
            if select is not None:
                raise Error("Name data or give a condition, not both. A condition can say name:NAME. "
                            "In a shell, quote a condition of several words")
            return Aim(self._targets(names))
        links = links or Links(self)
        found, by = self.names() if among is None else among, {}
        if select is not None:
            condition = self._condition(select, known_tags)
            found, by = self._matching(condition, found, links, words)
        every = select is None
        if include_hidden or not any(row["hidden"] for row in self.records.tags.values()):
            return Aim(found, every=every, chosen=not every, include_hidden=include_hidden)
        hidden = {n for n in found if (own := self._hiding(n)) and not by.get(n, set()) & {*own, HIDDEN}}
        states = self._observed(hidden, links) if hidden else {}
        if needed := {n for n in hidden if _troubled(states[n])}:
            needed &= self._reach([n for n in self.names() if not self._hiding(n)], links.needs)
            hidden -= set() if acting else needed
        return Aim([n for n in found if n not in hidden], [n for n in found if n in hidden],
                   [n for n in found if n in needed], every, not every)

    def _condition(self, text, known_tags=()):
        """Validate a condition. A tag removed during a call still means a tag, now on nothing."""
        records = self.records
        try:
            condition = parse(text)
            for term in condition.terms():
                value = term.value
                if (term.kind == "word" and value not in known_tags and value not in records.tags
                        and value not in (*self.WORDS, HIDDEN)):
                    if value in records.data or value in records.ops:
                        raise Error(f"{value!r} is not a tag or a state. For the data or operation: name:{value}")
                    if ":" in value and not value.endswith(":"):
                        raise Error(f"There is no tag {value!r}. Tags and states are written alone, like final or "
                                    "stale. The others are name:PATTERN, template:NAME and input:PORT=TEXT")
                    raise Error(f"{value!r} is neither a tag nor a state"
                                + (_suggest(value, [*records.tags, *self.WORDS, HIDDEN])
                                   or f". Tags: {', '.join(sorted(records.tags)) or 'none yet'}. "
                                      f"States: {', '.join(self.WORDS)}, {HIDDEN}"))
                if term.kind == "template":
                    self.template_spec(value)
                if term.kind == "name" and not any(map(_pattern(value, self), [*self.names(), *records.ops])):
                    raise Error(f"No data or operation is called {value!r}"
                                + _suggest(value, [*self.names(), *records.ops]))
                if term.kind == "input":
                    ports = {port for op in records.ops.values() for port in op["inputs"]}
                    if term.port not in ports:
                        raise Error(f"No operation has an input {term.port!r}" + _suggest(term.port, ports))
        except Error as exc:
            spaced = [s for s in self.WORDS if "-" in s and re.search(rf"\b{s.replace('-', ' ')}\b", str(text))]
            hint = f". The state is written with hyphens: {', '.join(spaced)}" if spaced else ""
            raise Error(f"{exc}{hint}") from None
        return condition

    def _matching(self, condition, names, links, words):
        """The data that match, and {hidden data: the words it matches by}.

        Decides with what is cheap to know first: names and tags, stored inputs, files, then freshness.
        """
        records, known = self.records, {}

        def observe(candidates):
            if new := [n for n in candidates if n not in words]:
                states = self._observed(new, links)
                words.update((n, _words(states[n])) for n in new)

        has_state = any(term.value in self.WORDS for term in condition.terms("word"))
        if words is None:
            words = {}
        elif has_state:
            # Even data without a matching tag can acquire it before the next reservation.
            observe(names)
        patterns = {term: _pattern(term.value, self) for term in condition.terms("name")}
        step = 0

        def truth(term):
            op = maker and records.ops[maker]
            if term.kind == "name":
                return patterns[term](name) or bool(op) and patterns[term](maker)
            if term.kind == "template":
                return bool(op) and op["does"] == TEMPLATE + term.value
            if term.kind == "input":
                if not op or term.port not in op["inputs"]:
                    return False
                if (term, maker) not in known:
                    row = records.data[op["inputs"][term.port]]
                    if step < (2 if row["path"] or row["lean"] else 1):
                        return None
                    as_value = op["kind"] == "execute" and self.spec_of(op)["inputs"].get(term.port) == "value"
                    known[term, maker] = self._matches(row, term.value.encode(), as_value)
                return known[term, maker]
            if term.value == HIDDEN:
                return bool(self._hiding(name))
            if term.value not in self.WORDS:
                return term.value in records.tagged.get(name, ())
            return term.value in words[name] if step == 3 else None

        answers, todo = {}, names
        for step in range(4):
            if step == 3:
                observe(todo)
            for name in todo:
                maker = records.makers.get(name, (None,))[0]
                answers[name] = decide(condition.tree, truth)
            todo = [n for n in todo if answers[n] is None]
        found, by = [n for n in names if answers[n]], {}
        hiding = [n for n in found if self._hiding(n)]
        if has_state:
            observe(hiding)
        for name in hiding:
            maker = records.makers.get(name, (None,))[0]
            by[name] = asked(condition.tree, truth)
        return found, by

    def _hiding(self, name):
        """The tags that hide this data by default.

        A value given inside an operation has no life of its own. It hides once
        everything it was used for does, or a dead end would leave its settings behind.
        """
        records = self.records
        if own := [t for t in records.tags_of(name) if records.tags[t]["hidden"]]:
            return own
        users = [records.ops[op] for op in records.users.get(name, ())]
        if not any(op["inputs"][port] == name for op in users for port in op.get("inline", ())):
            return []
        made = [[t for t in records.tags_of(d) if records.tags[t]["hidden"]]
                for op in users for d in op["outputs"].values()]
        return sorted({t for tags in made for t in tags}) if all(made) else []

    def _mention(self, report, aim, touched=(), links=None, *, states=None):
        """The one place that accounts for hidden data in an answer.

        ``touched`` is what the answer has or what an action did something to.
        Everything else that matched and is hidden counts as left out.
        """
        included = {n: tags for n in touched if (tags := self._hiding(n))}
        left = [n for n in dict.fromkeys(aim.hidden) if n not in included]
        if not left and not included:
            return report
        links = links or Links(self)
        states = {**(states or {}), **self._observed([n for n in (*left, *included) if n not in (states or {})], links)}

        def named(names):
            return {n: {"tags": self._hiding(n), "state": _standing(states[n])} for n in names}

        needed = sorted(set(aim.needed).intersection(left))
        report["hidden"] = {
            "left_out": len(left),
            "tags": dict(Counter(tag for n in left for tag in self._hiding(n))),
            "states": dict(Counter(_standing(states[n]) for n in left)),
            **({"needed": named(needed)} if needed else {}),
            **({"included": named(included)} if included else {})}
        return report

    def _each(self, name, select, include_hidden, look, *, acting=False):
        """The same question about everything that a condition chooses."""
        links = Links(self)
        aim = self._choice(name, select, include_hidden, links, acting=acting)
        report = {"results": [look(n, _links=links) for n in aim.names], "selected": len(aim.names)}
        return self._mention(report, aim, aim.names if acting else aim.needed, links)

    def _choice(self, name, select, include_hidden, links=None, *, acting=True):
        """What a condition chooses, for a command that does not mean everything without one."""
        if name is None and select is None:
            raise Error("Name data, or choose it with a condition")
        return self._aim((name,) if name is not None else (), select, include_hidden, links, acting=acting)

    def _observe(self, report, names, *, links=None, states=None):
        """Study adds what it knows about work in progress and failed attempts."""

    def _observed(self, names, links=None, *, report=None, fresh=True):
        """The states of these data as a researcher sees them. Without ``fresh``, only fill the report."""
        links = links or Links(self)
        names = list(names)
        states = self.states(names, links=links) if fresh else {}
        self._observe({} if report is None else report, names, links=links, states=states)
        return states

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

    @change
    def inherit(self, input, *, operation, outputs=None):
        """Forget what an operation says about an input. Its template counts again."""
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

    @change
    def _write(self, depends, input, because, given, template, operation, outputs, *, marked=False):
        """Write a rule for each output, with what the claim is made for as it is now."""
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
        self.records.put_data(TEMPLATE + name, command=json.dumps({**spec, "deleted": True}))
        self._sweep_templates([TEMPLATE + name])
        return {"template": name, "kept_for": users}

    @change
    def remove(self, name=None, *, cascade=False, select=None, include_hidden=False):
        """Remove data or an operation. Everything that needs it must go too.

        Data that a tag hides are removed only if you name or choose them, or
        say ``include_hidden``.
        """
        with self.edit():
            records, doomed, report, aim = self.records, {}, {}, Aim([])
            if select is None and name is not None:
                asked = {name}
                if self._find(name) is None:
                    self._operation(name)
                    asked.update(records.ops[name]["outputs"].values())
                chosen = {name}
            else:
                aim = self._choice(name, select, include_hidden)
                report = {"selected": len(aim.names)}
                asked = chosen = set(aim.names)
                # An operation goes along if you chose all it makes.
                chosen = chosen | {op["name"] for op in records.ops.values() if chosen.issuperset(op["outputs"].values())}
            todo = sorted(chosen)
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
                        inline = [op["inputs"][port] for port in op.get("inline", ())]
                        todo += inline
                        if key in asked or set(op["outputs"].values()) <= asked:
                            asked.update(n for n in inline if not any(
                                records.tags[t]["hidden"] for t in records.tags_of(n)))
            reasons = [r for r in records.rules.values() if r["claim"] in doomed and r["owner"] not in doomed]
            if reasons and not cascade:
                owner = reasons[0]["owner"].removeprefix(TEMPLATE)
                raise Error(f"{reasons[0]['claim']!r} is a reason in the map of {owner!r}. "
                            "Change the map first or repeat with --cascade to remove the reason too")
            if (others := sorted(doomed.keys() - chosen)) and not cascade:
                raise Error(f"This also removes {', '.join(others)}. Repeat with --cascade to remove them too")
            unseen = [f"{n} ({', '.join(tags)})" for n in others if n not in asked and (tags := self._hiding(n))]
            if unseen and not include_hidden:
                raise Error(f"This also removes data that a tag hides: {', '.join(unseen)}. "
                            "Nothing was removed. Repeat with --include-hidden if that is fine")
            self._mention(report, aim, [n for n in doomed if n in records.data])
            for one in reasons:
                if one["owner"] in records.ops:
                    # Without its claim an operation's own statement still replaces the template's.
                    records.put_rule(id=one["id"], depends=1, claim=None, given={}, pinned={})
                else:
                    records.drop_rule(one["id"])
            gone = [k for k, kind in doomed.items() if kind == "operation"]
            used = {records.ops[key]["does"] for key in gone}
            for key in gone:
                self._drop_op(key)
            for key in [k for k, kind in doomed.items() if kind != "operation"]:
                records.drop_data(key)
            self._sweep_templates(used)
        return {"removed": sorted(doomed), **report}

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

    def trace(self, name=None, *, levels=None, select=None, include_hidden=False, exclude_hidden=False, _links=None):
        """What a result rests on. Goes to a claim where it speaks for an input.

        Leaves nothing out, unless you ask for that with ``exclude_hidden``. Then
        ``hidden`` counts the data that a tag hides, and what lies behind them stays.
        """
        if include_hidden and exclude_hidden:
            raise Error("Choose either to include or to exclude hidden data")
        options = {"levels": levels, "exclude_hidden": exclude_hidden}
        if select is not None or name is None:
            return self._each(name, select, include_hidden, functools.partial(self.trace, **options))
        results = self._results(name)
        full = _links or Links(self)
        if len(results) > 1:
            return {"operation": name, "results": [self.trace(n, _links=full, **options) for n in results]}
        name = results[0]
        links = Links(self, shallow=True) if levels is not None else full
        state = self.states([name], levels=levels, links=links)[name]["state"]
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
        report = {
            "data": name,
            "state": state,
            "assumptions": [self._brief(self.data(k)) for k in assumptions],
            **({"stopped_at": stopped} if levels is not None else {}),
            "steps": steps,
            "environment_not_declared": self._trace_environment(steps, links),
        }
        # A depth limit takes what lies above as current. That is not good enough to leave it out.
        return self._shorten(report, full) if exclude_hidden else report

    def _shorten(self, report, links):
        """Leave out of a trace what a tag hides, but no doubt and nothing that lies behind it."""
        steps, assumptions = report["steps"], [a["name"] for a in report["assumptions"]]
        found = [n for n in dict.fromkeys((*steps, *assumptions, *report.get("stopped_at", ())))
                 if n != report["data"] and self._hiding(n)]
        states = self._observed(found, links)
        stopped = set(report.get("stopped_at", ()))
        gone = {n for n in found if n not in stopped and not _troubled(states[n])
                and "does_not_count" not in steps.get(n, {})}

        def sources(step):
            return [*step.get("rests_on", ()), *([step["chosen_by"]] if "chosen_by" in step else [])]

        def behind(names):
            """The first data beyond these that stay in the trace."""
            seen, todo, reached = set(names), list(names), {}
            while todo:
                for other in sources(steps.get(todo.pop(), {})):
                    if other not in gone:
                        reached[other] = None
                    elif other not in seen:
                        seen.add(other)
                        todo.append(other)
            return list(reached)

        shown = {}
        for name, step in steps.items():
            if name in gone:
                continue
            if passed := [n for n in sources(step) if n in gone]:
                further = behind(passed)
                step = {**step, "rests_on": [n for n in step["rests_on"] if n not in gone], "left_out": len(passed),
                        **({"through_hidden": further} if further else {})}
                if step.get("chosen_by") in gone:
                    del step["chosen_by"]
            shown[name] = step
        report["steps"] = shown
        report["assumptions"] = [a for a in report["assumptions"] if a["name"] not in gone]
        if count := len(gone.intersection(assumptions)):
            report["assumptions_left_out"] = count
        aim = Aim([], [n for n in found if n in gone])
        return self._mention(report, aim, [n for n in found if n not in gone], links, states=states)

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
        return {**result, **self._tags(row["name"])}

    def _tags(self, name):
        return {"tags": tags} if (tags := self.records.tags_of(name)) else {}

    def assumptions(self):
        """Every assumption in the study: data that something rests on and nothing produces. Hides none."""
        links, names = Links(self), self.names()
        used = {e.follows for n in names for e in links.edges(n)}
        rows = [self.data(n) for n in sorted(names) if not self.producer(n) and not links.step(n)]
        return [self._brief(r) for r in rows if r["kind"] == "claim" or r["name"] in used]

    def affects(self, name=None, *, levels=None, select=None, include_hidden=False, _links=None):
        """What to reconsider if this data changes or turns out to be wrong. Never leaves anything out."""
        if levels is not None and levels < 1:
            raise Error("Follow at least one level")
        if select is not None or name is None:
            return self._each(name, select, include_hidden, functools.partial(self.affects, levels=levels))
        results = self._results(name)
        if len(results) > 1:
            return {"operation": name, "results": [self.affects(n, levels=levels) for n in results]}
        name = results[0]
        links = _links or Links(self)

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

    def digest_of(self, row, text=None):
        """The digest of the current bytes, or None if there are none yet.

        ``text`` saves reading the text of a claim again.
        """
        if row["path"]:
            return self._file_digest(row)
        if row["kind"] == "claim" and row["lean"]:  # its formal statement counts too
            # A command that gets the claim sees both like this. What a judgment or a proof
            # was about needs more, because this does not show where the statement starts.
            text = text or self.contents(row)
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
        judged = run["facts"].get("judged")  # see judged()
        for edge in links.edges(key):
            ports.add(edge.port)
            if edge.ignored:
                continue
            # For a cited Lean claim, the combined digest would require reading the text.
            if judged and edge.port in judged.get("texts", {}):
                source = self.records.data[edge.input]
                if source["content"] == judged["texts"][edge.port] and source["lean"] == judged["inputs"][edge.port]:
                    continue
            now, name = links.digest(edge.input), own.get(edge.port)
            used, old = split(run["inputs"].get(edge.port))
            if now != used:
                found.append({"changed": edge.input, "used": self._show_digest(used), "now": self._show_digest(now)})
            elif name != old and run["recipe"] == recipe:  # else the template changed what counts
                found.append({"changed": f"the file name of {edge.input}", "used": old, "now": name})
            elif op["kind"] != "execute" and (source := self.records.data[edge.input])["kind"] == "claim":
                then = judged["inputs"].get(edge.port) if judged else None
                if judged and then != (source["lean"] or None):
                    found.append({"changed": f"the Lean statement of {edge.input}", "used": then,
                                  "now": source["lean"] or None})
                elif not judged and self._unclear(source, links):
                    found.append({"unclear": edge.input})
        found += [{"changed": p, "now": "no longer an input"} for p in run["inputs"].keys() - ports]
        row = self.records.data[key]
        if row["kind"] == "claim":
            if judged:
                same = (judged["text"], judged["lean"]) == (row["content"], row["lean"] or None)
            else:
                same = links.digest(key) == run["digest"]
            if not same:
                found.insert(0, self._reworded(row, run))
            elif not judged and self._unclear(row, links):
                found.insert(0, {"unclear": key})
        return found

    def judged(self, claim, inputs):
        """What a judgment or a proof keeps to tell the text of each claim from its Lean statement.

        The digests in its inputs and outputs are of both together, in studies of every format.
        """
        row = self.records.data[claim]
        cited = {p: r for p, r in inputs.items() if r["kind"] == "claim" and r["lean"]}
        return {"text": row["content"], "lean": row["lean"] or None,
                "inputs": {p: r["lean"] for p, r in cited.items()},
                "texts": {p: r["content"] for p, r in cited.items()}}

    @staticmethod
    def _unclear(row, links):
        """Whether an old record of these words also fits another text with another Lean statement."""
        return bool(row["lean"]) and "\n" in row["lean"] + (links.text(row) or "")

    def _readings(self, run):
        """Every (text, Lean statement) that someone may have judged or proved. Old records can allow several."""
        words = self.contents({"content": run["digest"]})
        if words is None:
            return []
        if judged := run["facts"].get("judged"):
            lean = judged["lean"]
            return [(words.removesuffix(f"\n{lean}") if lean else words, lean)]
        lines = words.split("\n")
        return [(words, None), *(("\n".join(lines[:i]), "\n".join(lines[i:])) for i in range(1, len(lines)))]

    def _reworded(self, row, run):
        """How a claim differs from what someone judged or proved."""
        text, lean = self.contents(row), row["lean"] or None
        readings = self._readings(run)
        if len(readings) > 1 and lean:  # show the one that differs least
            readings.sort(key=lambda one: (one[0] != text, one[1] != lean))
        then = readings[0] if readings else (run["digest"][:12], None)
        if then[0] == text:
            return {"changed": f"the Lean statement of {row['name']}", "used": then[1], "now": lean}
        return {"changed": f"the text of {row['name']}", "used": then[0], "now": text}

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
            for other in sorted(edge.needs, key=lambda n: self.records.data[n]["rank"]):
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

    def check(self, *names, levels=None, select=None, include_hidden=False):
        """Compare results with what the graph says now. Runs nothing.

        Without names or a condition, checks everything. ``levels=1`` compares
        a result with its own inputs only and takes those inputs as they are.

        A tag that hides data shortens ``problems``. It never changes
        ``current`` or ``counts``, which always cover the hidden data too.
        """
        links = Links(self)
        aim = self._aim(names, select, include_hidden, links)
        return {**self._check(aim, levels, links), **({"selected": len(aim.names)} if select is not None else {})}

    def _check(self, aim, levels=None, links=None):
        links = links or Links(self)
        shown = {n: own.known[n] for n, own in self._checked([*aim.names, *aim.hidden], levels, links)}
        report, counts, hidden = {}, defaultdict(int), set(aim.hidden)
        self._observe(report, aim.names, links=links, states=shown)
        self._observe({}, aim.hidden, links=links, states=shown)
        for entry in shown.values():
            counts[entry["state"]] += 1
        found = {
            "current": counts.keys() <= FINE,
            "counts": dict(counts),
            "problems": {k: v for k, v in shown.items() if v["state"] not in FINE and k not in hidden},
            **report,
        }
        return self._mention(found, aim, aim.needed, links, states=shown)

    def _checked(self, names, levels, links):
        """Share the walk with observers. Each depth limit starts at its own target."""
        if levels is not None and levels < 1:
            raise Error("Check at least one level")
        if levels is None:
            self.states(names, links=links)
            for name in names:
                yield name, links
        else:
            for name in names:
                links = Links(self, shallow=True)
                self.states([name], levels=levels, links=links)
                yield name, links

    @staticmethod
    def _input_mapping(inputs, example='inputs={"threads": 4}'):
        if inputs is None:
            return {}
        if not isinstance(inputs, Mapping) or not all(isinstance(k, str) for k in inputs):
            raise Error(f"Expected inputs to be a mapping from input names, for example {example}")
        return inputs

    def _select(self, select, include_hidden, *, template=None, report):
        """(names, operations, states) for a list, or with ``template`` for a table of its operations.

        States come with a table, or if the condition is about one.
        """
        links, among = Links(self), None
        if template is not None:
            self.template_spec(template)
            among = [d for op in self.operations("execute") if op["does"] == TEMPLATE + template
                     for d in op["outputs"].values()]
        aim = self._aim((), select, include_hidden, links, among=among)
        names, extra = aim.names, []
        chosen = {self.records.makers[n][0] for n in names if n in self.records.makers}
        ops = [op for op in self.operations() if op["name"] in chosen]
        if select is not None:
            report["selected"] = len(names)
        fresh = template is not None or select is not None and any(
            term.value in self.WORDS for term in parse(select).terms("word"))
        if template is not None:
            names = [d for op in ops for d in op["outputs"].values()]
            if not include_hidden:  # a row has all outputs of its operation, also hidden ones
                extra = set(names).difference(aim.names)
        states = self._observed(names, links, report=report, fresh=fresh)
        self._mention(report, aim, [*aim.needed, *extra], links)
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
    def listing(self, *, select=None, include_hidden=False):
        """List declarations: all, or those that a condition like ``"final and out-of-date"`` matches."""
        report = {}
        names, ops, states = self._select(select, include_hidden, report=report)
        used = {op["does"] for op in ops}
        data = []
        for name in names:
            row, maker = self.data(name), self.producer(name)
            brief = self._brief(row) if row["path"] or row["content"] else {
                "name": name, "kind": "file", **self._tags(name)}
            brief.update({k: v for k, v in states.get(name, {}).items() if k != "reasons"})
            data.append({**brief, **({"from": maker["name"]} if maker else {})})
        return {
            **report,
            "data": data,
            "templates": [self.template_spec(t) for t in self.templates() if select is None or TEMPLATE + t in used],
            "operations": [
                {"name": op["name"], "kind": op["kind"], **self._template_of(op),
                 "inputs": op["inputs"], "outputs": op["outputs"],
                 **({"chosen_by": op["chosen"]} if "chosen" in op else {})}
                for op in ops
            ],
        }


def _words(entry):
    """Everything a condition can call this result: its state, its last attempt and work in progress."""
    words = {word_of(entry["state"]), entry.get("last_outcome")}
    if entry["state"] not in FINE:
        words.add(STALE)
    if pending := entry.get("pending"):
        words |= {"pending", pending["state"]}  # also a failure that nobody collected yet
        if "waiting" in pending:
            words.add(AWAITING)
    return words


def _troubled(entry):
    return entry["state"] not in FINE or bool(_words(entry) & {"failed", "blocked"})


def _standing(entry):
    """One label for a count. A good result whose last repeat failed is not simply current."""
    words = _words(entry)
    outcome = next((w for w in ("failed", "blocked") if w in words), entry["state"])
    label = entry["state"] if outcome == entry["state"] else f"{entry['state']}, last attempt {outcome}"
    return f"{label}, awaiting input" if AWAITING in words else label


def _pattern(text, graph):
    """How ``name:`` compares. An exact name wins over reading it as a shell pattern."""
    if not set("*?[") & set(text) or text in graph.records.data or text in graph.records.ops:
        return text.__eq__
    match = re.compile(translate(text)).match
    return lambda name: match(name) is not None
