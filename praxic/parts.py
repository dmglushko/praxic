"""Parts of a study as studies of their own, and studies inside other studies.

Both copy records between two studies and leave the source as it is. A part keeps
all names and gets its own copy of every file. An import puts a prefix before the
names and leaves the files where they are.
"""

import errno
import json
import os
import platform
import secrets
import shutil
import sqlite3
import time
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple

from . import choices, history, lean, machine
from .graph import FINE, TEMPLATE, Aim, Links, check_name, split
from .store import Error, digest, dumps, hash_file
from .workflow import failures

_NOTE = "part.json"
_TIME = "%Y-%m-%d %H:%M:%S UTC"  # so that later times compare as greater


class _Records(NamedTuple):
    """What to copy. Rows and operations stay in the order of declaration."""

    rows: list
    ops: list
    runs: dict  # {data: the run its result came from}
    spare: list  # earlier runs without a name in the graph that a plan would reuse
    failures: dict  # {operation: its last failure, if that still says something}
    tags: dict  # {tag: whether it hides data, and what it means}. Unused ones only for the whole study

    def happened(self):
        """All runs, oldest first. Of equal ones the latest is reused, so the order has to stay."""
        return [run for _, run in sorted({r["id"]: r for r in (*self.runs.values(), *self.spare)}.items())]


def _records(study, names=None):
    """The records of the whole study, or of these data and everything they rest on."""
    latest = study.batches.state.failures()
    matches = study._outcomes(set(latest), latest, Links(study)) if latest else {}
    found, ops = (None, study.operations()) if names is None else _closure(study, names, matches)
    rows = [r for name, r in study.records.data.items() if found is None or name in found]
    kept = {op["name"] for op in ops}
    spare = [run for _, run in reusable(study, ops, names)]
    failures = {}
    for name in kept & latest.keys():
        entry = latest[name]
        if matches.get(name):
            failures[name] = entry
        elif entry.get("operation") == study.records.op_ids[name]:
            # The command is still known to follow, but it no longer marks this result.
            failures[name] = {**entry, "declaration": None}
    return _Records(rows, ops, {r["name"]: run for r in rows if (run := study.run_of(r["name"]))}, spare,
                    failures,
                    {tag: row for tag, row in study.records.tags.items() if found is None or any(
                        tag in study.records.tagged.get(name, ()) for name in found)})


def reusable(study, ops, names=None):
    """Pairs of a result of these operations and an earlier run that a plan would take it from.

    What is asked for together decides which runs fit. One command makes all its outputs, so an
    earlier run can fit one of them and not a plan for all. This covers each result alone, all, and ``names``.
    """
    made = [d for op in ops if op["kind"] == "execute" for d in op["outputs"].values()]
    if not made:
        return []
    links = Links(study)
    _, alone, _ = study._settle(study._order(study._upstream(made, links), links), {}, {}, (), links, (), (), {})
    found = {(name, key) for reused in (alone, *(study._plan(*some)["reused"] for some in (made, names) if some))
             for name, (key, _) in reused.items()}
    return [(name, run) for name, key in sorted(found) if (run := study.records.run(key))
            and study.blobs.has(run["outputs"][study.producer(name)["port"]])]


def _closure(study, names, matches):
    """Everything that can change an answer about these data.

    An operation comes whole, with all its outputs, because running it again makes
    them all. A template comes with everything said about it, and a claim with
    what it was made for, whether or not it counts at the moment.
    """
    records, found, ops, todo = study.records, set(), set(), list(names)
    while todo:
        name = todo.pop()
        if name in found or name not in records.data:  # a claim behind an old run may be gone
            continue
        found.add(name)
        owner = name
        if step := study.step(name):
            todo.append(step["chosen"])
            todo += step["outputs"].values()
        # The decision says which steps it chose. Earlier choices explain what it dropped.
        said = records.data[name]["followed"] or {}
        for chosen in {*records.chosen.get(name, ()), *said.get("steps", ())}:
            if chosen in records.ops:
                todo += records.ops[chosen]["outputs"].values()
        if op := study.producer(name):
            owner = op["name"]
            ops.add(owner)
            todo += [*op["inputs"].values(), *op["outputs"].values()]
            if op["kind"] == "execute":
                todo.append(op["does"])
            # Two operations can share one command, and only one of them has its failure.
            if cause := (matches.get(owner) or {}).get("blocked_by"):
                todo += records.ops[cause]["outputs"].values() if cause in records.ops else ()
            if run := study.run_of(name):
                todo += run["because"].values()
                if op["kind"] == "lean" and "imported" not in run["facts"]:
                    todo += lean.exported(study, run["facts"]["project"])
        for rule in records.rules_of(owner):
            todo += [*filter(None, [rule["claim"]]), *rule["given"].values()]
    return found, [op for op in study.operations() if op["name"] in ops]


# Contents ---------------------------------------------------------------------


def _copy_one(target, locate, expected=None):
    """Retry a missing or stale name and an incomplete read, also when a pool moves to history."""
    for attempt in range(3):
        path = None
        try:
            path = locate()
            if path is None:
                return None
            found = target.put_file(path, expected)
            if expected in (None, found) or attempt == 2:
                return found
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ESTALE):
                raise
            if attempt == 2:
                return None
        if path is not None:
            machine.look_again(path.parent)
        time.sleep(0.02)


def _copy(source, target, keys):
    """Copy stored bytes. Returns those that are gone, and those that are damaged."""
    gone, damaged = set(), set()
    for key in keys:
        if target.has(key, sure=True):
            continue
        found = _copy_one(target, lambda key=key: source.path(key), key)
        if found is None:
            gone.add(key)
        elif found != key:
            damaged.add(key)
    return gone, damaged


def _contents(records):
    """The digests of all stored bytes that these records mention."""
    keys = {r["content"] for r in records.rows if r["content"]}
    for run in records.happened():
        keys |= {split(k)[0] for k in (*run["inputs"].values(), *run["outputs"].values())}
    return keys - {None}


def _sound(study, log):
    """Whether a log is what it was. Only copies are named by their digest."""
    return log is not None and (log.parent != study.logs.directory or hash_file(log) == log.name)


def _copy_logs(there, here, records):
    """Keep the logs that still exist. Returns {run ID: digest} and {operation: {file: digest}}."""
    def keep(locate, key):
        found = _copy_one(here.logs, locate, key)
        return found if key in (None, found) else None

    ran = {run["id"]: key for run in records.happened()
           if (key := keep(lambda run=run: there.log_of(run), run["facts"].get("log_copy")))}
    failed = {name: {file: key for file in entry.get("logs", ())
                     if (key := keep(lambda e=entry, f=file: failures.log(there.home, e, f), entry.get("copies", {}).get(file)))}
              for name, entry in records.failures.items()}
    return ran, failed


# Records ----------------------------------------------------------------------


def _identity(run):
    """Tells what happened apart from anything else that happened, in every study.

    A log can be lost, and the place of a Lean project differs between studies.
    """
    facts = {k: v for k, v in run["facts"].items() if k not in ("log_copy", "project", "imported")}
    return digest(dumps([run["recipe"], run["inputs"], run["outputs"], facts, run["finished"]]))


def _shape(study, name, *, renamed=lambda name: name, placed=lambda row: row["path"], seen=lambda row: None,
           latest=None, prefix=None):
    """What a study declares under this name, in a form that two studies can compare.

    ``is`` and ``rules`` are one decision, so they hold all that belongs together. The rules of
    an operation come with it, and a judgment or proof with its claim.
    """
    records = study.records

    def rules(owner):
        found = [[r["output"], r["input"], int(r["depends"]), r["claim"] and renamed(r["claim"]),
                  {p: renamed(d) for p, d in r["given"].items()}, r["pinned"], int(r["marked"])]
                 for r in records.rules_of(owner)]
        return sorted(found, key=lambda rule: rule[:2])  # of equal ones the first counts, so their order stays

    def ports(op, side):
        return {p: renamed(d) for p, d in op[side].items()}

    if op := records.ops.get(name):
        if op["kind"] != "execute":
            return None  # see its claim
        return {"is": ["operation", renamed(op["does"]), ports(op, "inputs"), ports(op, "outputs"),
                       sorted(op.get("inline", ())), *([renamed(op["chosen"])] if "chosen" in op else [])],
                "rules": rules(name), "failure": _failure_id((latest or {}).get(name), renamed)}
    row = records.data.get(name)
    if row is None:
        return None
    if row["kind"] == "template":
        command = row["command"]
        if renamed(name) != name and {"chooses", "scope"} & (spec := json.loads(command)).keys():
            command = json.dumps({**spec, "scope": renamed(spec.get("scope", ""))})
        return {"is": ["template", command], "rules": rules(name), "about": row["about"]}
    shape = {"rules": [], "about": row["about"], "withdrawn": row["withdrawn"], "tags": records.tags_of(name)}
    op, run = study.producer(name), study.run_of(name)
    if row["kind"] == "claim":
        by = op and [_maker(op, renamed), op["does"], ports(op, "inputs"), run and _identity(run)]
        return {**shape, "is": ["claim", row["content"], row["lean"], by], "rules": rules(op["name"]) if op else []}
    if op:
        if said := row["followed"]:
            # The same run can have been followed in one study and refused in the other.
            shape["followed"] = digest(dumps(choices.renamed(said, prefix) if prefix else said))
        return {**shape, "is": ["result", renamed(op["name"]), op["port"]], "run": run and _identity(run)}
    path = row["path"] and placed(row)
    return {**shape, "is": ["file", path, row["content"]], **({"seen": seen(row)} if path else {})}


def _maker(op, renamed):
    """The name of an operation after a copy. Later judgments of a claim look for theirs."""
    return f"judge:{renamed(op['outputs']['claim'])}" if op["kind"] == "judgment" else renamed(op["name"])


def _failure_id(entry, renamed):
    """Tells attempts apart. Where an entry keeps its logs differs between studies."""
    if entry is None:
        return None
    cause = entry.get("blocked_by")
    return digest(dumps([entry["batch"], entry["inputs"], entry.get("error"), cause and renamed(cause)]))


def _same(a, b):
    """Whether two studies, or one at two times, declare the same thing."""
    return a["is"] == b["is"] and a["rules"] == b["rules"]


def _dangling(study, renamed=lambda name: name):
    """{(operation or template, a name it needs that does not exist)}"""
    records, found = study.records, set()
    for op in records.ops.values():
        needs = [*([op["chosen"]] if "chosen" in op else []), *op["inputs"].values(), *op["outputs"].values(), *([op["does"]] if op["kind"] == "execute" else [])]
        found |= {(_maker(op, renamed), renamed(d)) for d in needs if d not in records.data}
    for one in records.rules.values():
        needs = [*filter(None, [one["claim"]]), *one["given"].values()]
        found |= {(renamed(one["owner"]), renamed(d)) for d in needs if d not in records.data}
        if one["owner"] not in records.ops and one["owner"] not in records.data:
            found.add((renamed(one["owner"]), renamed(one["owner"])))
    return {(user.removeprefix(TEMPLATE), name.removeprefix(TEMPLATE)) for user, name in found}


class _Refused(Error):
    """The declarations do not fit together under this import policy."""


class _Copy:
    """Declares records of ``there`` in ``here``. Use it inside ``edit``, so all of it happens or nothing.

    ``renamed`` gives the name here, ``placed`` the path of a file, and ``project`` the
    facts of a proof.

    An import can meet work that was done here since the last one. So every name has three
    shapes: ``base`` is what the last import brought, ``mine`` what is here now, and ``theirs`` what comes.
    ``_decide`` compares them and says for each name whether theirs counts, or refuses. A name that is
    missing here has nothing to lose, so theirs comes back. Only then does anything change:
    ``_clear`` takes away all that gives way, ``_declare`` adds theirs, and ``_check`` looks at the outcome.

    Some things are no declarations, and have rules of their own: a withdrawal
    (``_withdrawal``), a note (``_note``), tags (``_tags``) and the result of a command (``_results``).
    """

    def __init__(self, here, there, records, logs, *, renamed, placed, project, prefix=None, taken="",
                 partial=False, discard_changes=False):
        self.here, self.there, self.records = here, there, records
        self.renamed, self.project, self.prefix, self.taken = renamed, project, prefix, taken
        self.partial, self.discard_changes = partial, discard_changes
        self.removed, self.replaced_here = set(), set()
        self.logs, self.failed_logs = logs
        self.latest = here.batches.state.failures()
        self.withdrew = {}  # {name: whether this import withdrew it}
        self.source = {renamed(r["name"]): r for r in records.rows}
        self.ops = {_maker(op, renamed): op for op in records.ops}  # {name here: operation there}

        def shape(name):
            return _shape(there, name, prefix=prefix, renamed=renamed, placed=placed, latest=records.failures,
                          seen=lambda row: [Path(row["path"]).name, there.digests.of(there.root / row["path"])]
                          if prefix else None)

        self.theirs = {renamed(n): was for n in (*(op["name"] for op in records.ops), *(r["name"] for r in records.rows))
                       if (was := shape(n))}
        self.brought = here.records.imported() if prefix else {}
        self.base = {name: row["was"] for name, row in self.brought.items()}
        self.mine = {n: was for n in (*here.records.data, *here.records.ops) if (was := _shape(here, n, latest=self.latest))}
        self.kept, self.released, self.replaced, self.back = set(), {}, set(), set()
        self.tagged = {name: {t: set(by) for t, by in tags.items()} for name, tags in here.records.tagged.items() if tags}
        self.kept_tags, self.lost_tags, self.created_tags = set(), {}, []

    def write(self):
        self.here.records.require_current()
        self.dangling = _dangling(self.here) | _dangling(self.there, self.renamed)
        if self.discard_changes:
            self.take = set(self.theirs)
            self._discard()
        else:
            self._decide()
        self.new = {n for n in self.take if n not in self.mine or not _same(self.mine[n], self.theirs[n])}
        self._clear()
        self._declare()
        self._check()
        self._tags()
        self._results()
        self._failures()
        self._remember()

    # Whose version counts

    def _decide(self):
        """Sets ``take``, the names where theirs counts in an ordinary import."""
        # A result is no decision of its own. It goes with the operation that makes it there.
        self.take = {n for n, was in self.theirs.items() if was["is"][0] != "result" and self._wins(n)}
        for name, was in self.theirs.items():
            if was["is"][0] != "result":
                continue
            maker, differs = was["is"][1], name in self.mine and self.mine[name]["is"] != was["is"]
            if maker in self.take:
                if differs and not self._unchanged(name):
                    self._refuse(name)
                self.take.add(name)
            elif differs and self.base.get(name, {"is": None})["is"] != was["is"]:
                self._refuse(maker, f"changed here, but {name!r} comes from it there now. Undo your change or remove "
                                    "it here first")
        self.back |= {n for n in self.take if n in self.base and n not in self.mine}

    def _would_remove(self, name):
        """What discarding changes removes if it is absent from the source."""
        return name.removeprefix(TEMPLATE).startswith(self.prefix + "/") and not (self.partial and name in self.base)

    def _discard(self):
        """Replace the prefix. A part leaves out some names that an earlier import brought."""
        here, prefix = self.here, self.prefix + "/"
        self.removed = {n for n in self.mine.keys() - self.theirs.keys() if self._would_remove(n)}
        fields = ("about", "withdrawn", "run", "followed", "failure")
        for name in self.mine.keys() & self.theirs.keys():
            mine, theirs = self.mine[name], self.theirs[name]
            if (not _same(mine, theirs) or any(mine.get(k) != theirs.get(k) for k in fields)
                    or set(mine.get("tags", ())) != {prefix + t for t in theirs.get("tags", ())}):
                self.replaced_here.add(name)

        # A later collection must not put a local result back over an incoming one.
        affected = self.removed | self.replaced_here | (self.theirs.keys() - self.mine.keys())
        for name in here.batches.holding(here.records.ops):
            op = here.records.ops[name]
            if op["does"] in affected or not affected.isdisjoint(here._upstream(op["outputs"].values())):
                affected.add(name)
        here.batches.refuse_overlap(affected | self.ops.keys())

    def _unchanged(self, name):
        """Whether nothing here would be lost."""
        mine, base = self.mine.get(name), self.base.get(name)
        return mine is None or base is not None and _same(mine, base)

    def _wins(self, name):
        mine, base, theirs = self.mine.get(name), self.base.get(name), self.theirs[name]
        if self._unchanged(name) or _same(mine, theirs):
            return True
        if base:
            if self._only_lacks_judgment(mine, base):
                if theirs["is"][0] == "claim" and theirs["is"][3]:
                    self.back.add(theirs["is"][3][0])
                return True
            # The same file can lie in another place in every part.
            if _same(base, theirs) or theirs.get("seen") and base.get("seen") == theirs["seen"]:
                self.kept.add(name)
                return False
        return self._refuse(name)

    @staticmethod
    def _only_lacks_judgment(mine, base):
        return mine["is"][0] == base["is"][0] == "claim" and mine["is"][3] is None and mine["is"][:3] == base["is"][:3]

    def _refuse(self, name, why=None):
        what = name.removeprefix(TEMPLATE)
        if why:
            raise _Refused(f"{what!r} {why}. Nothing was imported")
        mine, base = self.mine[name], self.base.get(name)
        how = "undo your change or remove yours"
        if base and mine["is"][0] == base["is"][0] == "claim" and mine["is"][3] and mine["is"][:3] == base["is"][:3]:
            how = f"use: praxic remove {mine['is'][3][0]}"
        both = "changed there and also here since the last import" if base else "was made here, and now also comes from there"
        raise _Refused(f"{what!r} {both}. Nothing was imported. To take theirs, {how}. To keep yours, give it a name "
                    f"outside {self.prefix}/{'' if base else self._unrecorded(name)}")

    def _unrecorded(self, name):
        """What else is in the way that no import is known to have brought."""
        more = [repr(n.removeprefix(TEMPLATE)) for n, was in self.theirs.items() if n != name and n in self.mine
                and n not in self.base and was["is"][0] != "result" and not _same(self.mine[n], was)]
        text = f". The same goes for {', '.join(more[:20])}{f' and {len(more) - 20} more' * (len(more) > 20)}" if more else ""
        if not any(row["prefix"] == self.prefix for row in self.brought.values()):
            text += (f". There is no record of an import under {self.prefix}/. If an earlier Praxic imported yours, "
                     "first import that version again, or use another prefix")
        return text

    # Making room

    def _clear(self):
        """Take away what theirs replaces. What is left can then be asked who still needs a name."""
        here, records = self.here, self.here.records
        self.had = {(op["name"], port): (run["id"], run["because"]) for op in here.operations("execute")
                    for port, name in op["outputs"].items() if (run := here.run_of(name))}
        smaller, templates = {}, set()
        vanish = dict.fromkeys(self.removed & records.data.keys())
        for name in self.take | self.removed:
            op = here.producer(name) if self.mine.get(name, {"is": ["template"]})["is"][0] != "operation" else None
            maker = op and op["name"]
            if op is None or maker in self.removed or (name in self.take and maker == self._maker_there(name)):
                continue
            self.released[name] = maker
            if op["kind"] == "execute" and maker not in self.theirs:
                if self.discard_changes:
                    self._refuse(maker, f"still makes {name!r} here. Change that operation first")
                if not self._unchanged(maker):
                    self._refuse(maker, f"changed here, and there {name!r} no longer comes from it. "
                                        "Undo your change or remove it here first")
                smaller.setdefault(maker, []).append(name)
            elif op["kind"] == "execute" and maker not in self.take:
                self._refuse(maker)
        changing = self.new | self.removed
        old = {n: records.ops[n] for n in changing if n in records.ops}
        for name, op in old.items():
            for made in op["outputs"].values():
                if made not in self.theirs:
                    if self.discard_changes and made not in self.removed:
                        self._refuse(name, f"would stop making {made!r} outside this import. Change that operation first")
                    vanish[made] = self.released[made] = name
        for name in [n for n in changing if self.mine.get(n, {"is": [None]})["is"][0] == "claim"]:
            if op := here.producer(name):
                old[op["name"]] = op
        # First forget who made something, then say it anew. So the order does not matter.
        for name, op in old.items():
            for made in op["outputs"].values():
                records.put_data(made, run=None, because={})
            for one in records.rules_of(name):
                records.drop_rule(one["id"])
            templates.add(op["does"])
            if self.theirs.get(name, {"is": [None]})["is"][0] == "operation":
                records.put_op(name, op["does"], {}, {})  # the same operation, declared again
            else:
                records.drop_op(name)
                here.batches.state.clear_failure(name)
        for name in changing:
            if name.startswith(TEMPLATE):
                for one in records.rules_of(name):
                    records.drop_rule(one["id"])
        for name, lost in smaller.items():
            op = records.ops[name]
            rest = {p: d for p, d in op["outputs"].items() if d not in lost}
            for made in lost:
                records.put_data(made, run=None, because={})
            if rest:
                records.put_op(name, op["does"], op["inputs"], rest, inline=op.get("inline", ()), chosen=op.get("chosen"))
                here._drop_rules(name, op["inputs"], rest)
            else:
                here._drop_op(name)
                here.batches.state.clear_failure(name)
                templates.add(op["does"])
        self.smaller, self.templates = smaller, templates
        for name in self.new:
            row, theirs = here._find(name), self.theirs[name]["is"][0]
            if row and theirs != "template" and row["kind"] != {"claim": "claim", "operation": None}.get(theirs, "file"):
                vanish.setdefault(name, None)
        for name, maker in vanish.items():
            self._drop(name, maker)

    def _maker_there(self, name):
        """The name of the operation that makes this there, as it will be here."""
        match self.theirs[name]["is"]:
            case ["result", maker, _]:
                return maker
            case ["claim", _, _, [maker, *_]]:
                return maker
        return None

    def _drop(self, name, maker):
        records = self.here.records
        why = f"is no longer made by {maker!r} there" if maker else "is something else there now"
        if name in self.removed:
            why = "would disappear"
        users = [op for op in records.users.get(name, ()) if op not in self.ops or self._decision(op) not in self.take]
        users += [one["owner"].removeprefix(TEMPLATE) for one in records.rules.values() if one["claim"] == name]
        if users:
            self._refuse(name, f"{why}, but {users[0]!r} still uses it here. Remove {users[0]!r} here first, or let "
                               "it use something else")
        if records.data[name]["withdrawn"] and not self.discard_changes and not self.brought.get(name, {}).get("withdrew"):
            self._refuse(name, f"{why}, but you withdrew it here. Restore it first")
        records.drop_data(name)

    # Theirs

    def _declare(self):
        here, records = self.here, self.here.records
        for name, row in self.source.items():
            theirs = self.theirs[name]
            if name in self.new:
                match theirs["is"]:
                    case ["template", command]:
                        records.put_data(name, kind="template", command=command)
                    case ["claim", content, lean_text, _]:
                        records.put_data(name, kind="claim", path=None, content=content, lean=lean_text)
                    case ["file", path, content]:
                        records.put_data(name, kind="file", path=path, content=content)
                    case ["result", *_]:
                        records.put_data(name, kind="file", path=None, content=None)
            if name in records.data:
                self._note(name, row)
        made = {n: op for n, op in self.ops.items() if self._decision(n) in self.new}
        for name, op in made.items():
            for source in map(self.renamed, op["inputs"].values()):
                if not here._find(source):
                    self._refuse(name, f"needs {source!r} there, which is not made here since you changed "
                                       f"{self._maker_there(source)!r}. Undo that change or remove it first")
            if name in records.data or name in records.ops and op["kind"] != "execute":
                self._refuse(name, "already means something else here. Remove it first")
            records.put_op(name, self.renamed(op["does"]) if op["kind"] == "execute" else op["does"],
                           {p: self.renamed(d) for p, d in op["inputs"].items()},
                           {p: self.renamed(d) for p, d in op["outputs"].items()}, inline=op.get("inline", ()),
                           chosen=self.renamed(op["chosen"]) if "chosen" in op else None)
        owners = {**{n: op["name"] for n, op in made.items()},
                  **{n: self.source[n]["name"] for n in self.new if n.startswith(TEMPLATE)}}
        for name, owner in owners.items():
            for one in self.there.records.rules_of(owner):  # in this order, which decides between equals
                claim = one["claim"] and self.renamed(one["claim"])
                if claim and here.data(claim)["kind"] != "claim":
                    self._refuse(claim, f"is a claim that {name.removeprefix(TEMPLATE)!r} needs. Yours is something "
                                        "else. Remove it first")
                records.put_rule(**{**one, "id": None, "owner": name, "claim": claim,
                                    "given": {p: self.renamed(d) for p, d in one["given"].items()}})
        here._sweep_templates([*self.templates, *(n for n in self.take if n.startswith(TEMPLATE))])

    def _decision(self, name):
        """The name under which it was decided about this operation of theirs. For a judgment or proof, its claim."""
        op = self.ops[name]
        return name if op["kind"] == "execute" else self.renamed(next(iter(op["outputs"].values())))

    def _note(self, name, row):
        """A note decides nothing, so it is never a reason to refuse. Yours stays if both changed."""
        records, theirs = self.here.records, self.theirs[name]
        mine, base = self.mine.get(name) or {}, self.base.get(name) or {}
        if self.discard_changes or mine.get("about", theirs["about"]) in (base.get("about", ""), theirs["about"]):
            records.put_data(name, about=row["about"])
        else:
            records.put_data(name, about=mine["about"])  # it may be something else now
            self.kept.add(name)
        if "withdrawn" in theirs:
            self._withdrawal(name, theirs["withdrawn"], mine.get("withdrawn"), base.get("withdrawn"))

    def _withdrawal(self, name, theirs, mine, base):
        """By default what was withdrawn here stays withdrawn until it is restored here.

        ``withdrew`` tells the withdrawals that an import made from those made here.
        """
        brought = self.brought.get(name, {}).get("withdrew")
        restored = name in self.mine and mine is None and base is not None and theirs == base
        if not self.discard_changes and (mine is not None and not brought or restored):
            if mine != theirs:
                self.kept.add(name)
            self.withdrew[name] = False
        else:
            self.here.records.put_data(name, withdrawn=theirs)
            self.withdrew[name] = theirs is not None

    def _tags(self):
        """In an ordinary import tags never cause a refusal. What was changed here stays.

        A part keeps them as they are. An import puts its prefix before theirs, so the same word on
        both sides never becomes one tag. ``tagged`` says who made each entry, and only
        entries of this import change.
        """
        here, there, prefix = self.here.records, self.there.records, self.prefix
        if not prefix:
            for tag, row in self.records.tags.items():
                here.put_tag(tag, **row)
            for name in self.source:
                for tag, sources in there.tagged.get(name, {}).items():
                    for source in sources:
                        here.attach(name, tag, source)
            return
        if self.discard_changes:
            self._discard_tags()
            return
        for name, tags in self.tagged.items():
            if name in here.data:  # it may be something else now, and still what you marked
                for tag, sources in tags.items():
                    for source in sources:
                        here.attach(name, tag, source)
            elif own := sorted(tag for tag, sources in tags.items() if "" in sources):
                self.lost_tags[name] = own
        incoming = {f"{prefix}/{tag}": row for tag, row in self.records.tags.items()}
        wanted_by_tag = {tag: set() for tag in incoming}
        add = []
        for name, row in self.source.items():
            wanted = {f"{prefix}/{tag}" for tag in there.tagged.get(row["name"], ())}
            for tag in wanted:
                wanted_by_tag[tag].add(name)
            if name not in here.data:
                continue
            has = {tag for tag, sources in here.tagged.get(name, {}).items() if prefix in sources}
            base = self.base.get(name, {}).get("tags", ()) if name in self.mine else ()
            off = wanted.intersection(f"{prefix}/{tag}" for tag in base) - has  # taken off here
            add += [(name, tag) for tag in wanted - has - off]
            for tag in has - wanted:
                here.detach(name, tag, prefix)
        new = {tag for _, tag in add}
        for tag, row in incoming.items():
            mine = here.tags.get(tag)
            if mine is None and (tag in new or not wanted_by_tag[tag]):
                here.put_tag(tag, **row)
                self.created_tags.append(tag)
            elif mine and row["about"] and not mine["about"]:
                here.put_tag(tag, about=row["about"])
        for name, tag in add:
            here.attach(name, tag, prefix)

        # A selected part says nothing about assignments from earlier imports on data it omits.
        actual = {tag: set() for tag in incoming}
        for name, tags in here.tagged.items():
            for tag in tags.keys() & incoming.keys():
                if self.partial and name not in self.source and tags[tag] == {prefix}:
                    continue
                actual[tag].add(name)
        self.kept_tags = {tag for tag, row in incoming.items()
                          if here.tags.get(tag) != row or actual[tag] != wanted_by_tag[tag]}
        # A tag used outside the import can still differ after discarding local changes.
        self.local_tag_changes = any(
            here.tags.get(t) != incoming[t] or any(n in self.source or self._would_remove(n)
                                                  for n in actual[t] ^ wanted_by_tag[t])
            for t in self.kept_tags)

    def _discard_tags(self):
        """Replace assignments on the incoming data alone. A tag can also hide data outside the import."""
        here, there = self.here.records, self.there.records
        prefix = self.prefix + "/"
        incoming = {prefix + tag: row for tag, row in self.records.tags.items()}
        keep = set()
        if self.partial:
            # Omitted data can also carry local tags or belong to a nested import.
            for n, row in self.brought.items():
                if n.startswith(prefix) and n not in self.theirs:
                    keep.update(row["prefix"] + "/" + t for t in row["was"].get("tags", ()))
                    keep.update(here.tagged.get(n, ()))
        for tag in list(here.tags):
            if not tag.startswith(prefix) or tag not in incoming and tag in keep:
                continue
            if here.tags[tag] == incoming.get(tag):
                continue
            for name, tags in here.tagged.items():
                if tag in tags and name not in self.source and not name.startswith(prefix):
                    self._refuse(tag, f"would change the tag on {name!r} outside the import. Untag it first")
            if tag in incoming:
                self.replaced_here.add(f"tag {tag}")
            else:
                self.removed.add(f"tag {tag}")
                here.drop_tag(tag)
        for tag, row in incoming.items():
            here.put_tag(tag, **row)
        for name, row in self.source.items():
            for tag in here.tags_of(name):
                here.detach(name, tag)
            for tag in there.tags_of(row["name"]):
                here.attach(name, prefix + tag, self.prefix)

    def _check(self):
        """Theirs and what stayed here must fit together."""
        here = self.here
        for user, name in sorted(_dangling(here) - self.dangling):
            raise Error(f"{user!r} needs {name!r}, which is gone there. Nothing was imported. Remove {user!r} here first, "
                        "or let it use something else")
        here._require_ports({n for n in here.records.data if n.startswith(TEMPLATE)})
        for one in here.records.rules.values():
            if one["claim"] in self.theirs:
                self._check_reason(one["owner"], one["claim"])
        try:
            here._require_acyclic(here.names())
        except Error as exc:
            raise Error(f"Theirs and yours do not fit together. {exc}. Nothing was imported") from None

    def _check_reason(self, owner, claim):
        """A rule was made for a claim as it read then. It must not go on with another statement."""
        def statement(side):
            return side[claim]["is"][1:3] if claim in side else None

        theirs, mine = statement(self.theirs), statement(self.mine)
        if theirs == mine:
            return
        what, op = owner.removeprefix(TEMPLATE), self.here.records.ops.get(owner)
        if op and op["kind"] != "execute":  # it was decided together with its claim
            owner = next(iter(op["outputs"].values()))
        if claim not in self.take:
            if owner in self.new:
                self._refuse(claim, f"says something else here, but {what!r} there relies on it. Undo your change "
                                    f"or remove {claim!r} first")
        elif mine and owner not in self.take:
            other = "" if owner in self.theirs else f"Import a part that has {what!r} too, if it is still there. Or remove"
            self._refuse(claim, f"says something else there now, and {what!r} relies on it here. {other or 'Remove'} "
                                f"{what!r} or its rule first, import, and then decide again")

    # What happened

    def history(self, copied, selected=None):
        def log(row, entry):
            if row["run"] in self.logs:
                return self.logs[row["run"]]
            expected = entry.get("log_copy")
            key = _copy_one(self.here.logs, lambda: history._log(self.there, entry), expected)
            return key if expected in (None, key) else None

        history.transfer(self.there, self.here, self.ids, self.renamed, log, selected=selected, copied=copied)

    def _results(self):
        """Point results at runs.

        If somebody ran a command here that also ran there, theirs counts if it is new since the last import
        and up to date, or if the one here is out of date. A plan still finds the other one.
        """
        here, records, ids = self.here, self.here.records, {}
        for run in self.records.happened():
            facts = {k: v for k, v in run["facts"].items() if k != "log_copy"}
            ids[run["id"]] = here.record(run["recipe"], run["inputs"], run["outputs"],
                                         self.project(facts) if "project" in facts else facts,
                                         finished=run["finished"], origin=f"import {_identity(run)}")
            if run["id"] in self.logs:
                records.add_log(ids[run["id"]], self.logs[run["id"]])
        self.ids = ids
        ran_here = {}
        for name in self.take:
            theirs = self.theirs[name]
            if theirs["is"][0] == "result" or name in self.new and self._maker_there(name):
                run = self.records.runs.get(self.source[name]["name"])
                bound = run and ids[run["id"]], run and {p: self.renamed(c) for p, c in run["because"].items()}
                had = self.had.get(tuple(theirs["is"][1:])) if theirs["is"][0] == "result" else None
                if not self.discard_changes and had and _identity(records.run(had[0])) not in (
                        theirs["run"], self._brought_run(*theirs["is"][1:])):
                    ran_here[name] = had, bound
                    bound = had
                here.bind(name, *bound)
        links = Links(here)
        for name in here._order(here._upstream(ran_here, links), links) if ran_here else ():
            if name not in ran_here:
                continue
            had, (run, because) = ran_here[name]
            fits = self._fits(name, had[0])
            is_new = self.theirs[name]["run"] != self._brought_run(*self.theirs[name]["is"][1:])
            if run is None or fits and not (is_new and self._fits(name, run)):
                self.kept.add(name)
            else:
                self.replaced.add(name)
                here.bind(name, run, because)

        for name in self.take:
            theirs = self.theirs[name]
            if theirs["is"][0] != "result" or name in ran_here and name not in self.replaced:
                continue
            mine, base = self.mine.get(name, {}), self.base.get(name, {})
            # Older imports remembered only the run. With no evidence of a change
            # to the choice there, keep the steps declared here for that same run.
            before = base.get("followed", theirs.get("followed"))
            if (not self.discard_changes and mine and base and "steps" in (records.data[name]["followed"] or {})
                    and mine.get("followed") not in (before, theirs.get("followed"))):
                if mine.get("run") == theirs["run"] == base.get("run") and theirs.get("followed") == before:
                    self.kept.add(name)
                    continue
                self.replaced.add(name)
            said = self.source[name]["followed"]
            records.put_data(name, followed=choices.renamed(said, self.prefix) if self.prefix else said)

    def _brought_run(self, op, port):
        """The run that the last import brought for this output, whatever the result was called then."""
        was = self.base.get(op, {"is": [None]})["is"]
        return self.base.get(was[3].get(port), {}).get("run") if was[0] == "operation" else None

    def _fits(self, name, run):
        op = self.here.producer(name)
        return not self.here.differences(name, op, {**self.here.records.run(run), "port": op["port"]})

    def _failures(self):
        here, state = self.here, self.here.batches.state
        for name, op in self.ops.items():
            if op["kind"] != "execute" or name not in self.take:
                continue
            entry, theirs, base = self.records.failures.get(op["name"]), self.theirs[name], self.base.get(name, {})
            mine = self.mine.get(name, {}).get("failure")
            brought = mine in (None, theirs["failure"], base.get("failure"))
            if not self.discard_changes and not brought and (
                    entry is None or base.get("failure") == theirs["failure"]
                    or here._last_failure(here.records.ops[name], self.latest[name], Links(here))):
                continue  # an attempt here
            ran = any((run := here.run_of(d)) and _identity(run) != self.theirs[d]["run"] and self._fits(d, run["id"])
                      for d in here.records.ops[name]["outputs"].values())
            if entry and not ran:
                cause = entry.get("blocked_by")
                state.set_failure(name, {
                    **entry, "declaration": entry["declaration"] and here._attempt_basis(here.records.ops[name]),
                    **({"operation": here.records.op_ids[name]} if "operation" in entry else {}),
                    "copies": self.failed_logs[op["name"]], **({"blocked_by": self.renamed(cause)} if cause else {})})
            elif mine:
                state.clear_failure(name)

    # For the next import

    def _remember(self):
        if not self.prefix:
            return
        here, records = self.here, self.here.records
        # What was removed here is still remembered, to say so if it comes back.
        known = {n: row for n, row in self.brought.items()
                 if n in records.data or n in records.ops or n not in self.mine}
        if self.discard_changes and not self.partial:
            known = {n: row for n, row in known.items() if not n.removeprefix(TEMPLATE).startswith(self.prefix + "/")}
        for name in self.smaller.keys() & known.keys():  # it was as brought until now, and still is
            known[name] = {**known[name], "was": _shape(here, name, latest=here.batches.state.failures())}
        records.put_imported({**known, **{n: {"prefix": self.prefix, "was": was, "taken": self.taken,
                                              "withdrew": self.withdrew.get(n, False)} for n, was in self.theirs.items()}})

    def report(self):
        def plain(names):
            return sorted(n.removeprefix(TEMPLATE) for n in names)

        if self.discard_changes:
            return {"replaced": sorted(self.replaced_here), "removed": sorted(self.removed)}
        here = self.here
        gone = plain(n for n, row in here.records.imported().items() if row["prefix"] == self.prefix
                     and n not in self.theirs and here._find(n))
        last = max((row["taken"] for n, row in self.brought.items() if n in self.theirs), default="")
        return {"released": self.released, "replaced_results": sorted(self.replaced), "kept_from_here": plain(self.kept),
                "came_back": plain(self.back), "gone": gone, "no_longer_withdrawn": sorted(
                    n for n, was in self.mine.items() if was.get("withdrawn") is not None
                    and here.records.data.get(n, {}).get("withdrawn") is None),
                "kept_tags": sorted(self.kept_tags), "lost_tags": self.lost_tags, "created_tags": sorted(self.created_tags),
                **({"older": {"taken": self.taken, "last": last}} if self.taken < last else {})}


# A study inside another one -----------------------------------------------------


def bring(study, folder, prefix, *, discard_changes=False):
    """See ``Study.import_study``."""
    check_name(prefix)
    if not isinstance(discard_changes, bool):
        raise Error("Use discard_changes=True to replace the prefix and remove local additions")
    if study.read_only:
        raise Error("This study was opened read-only")
    if study.records.db.in_transaction:
        raise Error("Import outside study.edit(). Otherwise half an import could stay after an error")
    source = Path(folder) if Path(folder).is_absolute() else study.root / folder

    def renamed(name):
        if name.startswith(TEMPLATE):
            return f"{TEMPLATE}{prefix}/{name.removeprefix(TEMPLATE)}"
        return f"{prefix}/{name}"

    with type(study)(source, read_only=True) as other, other.looking():
        if other.root == study.root:
            raise Error("A study cannot import itself")
        if other.batches.active():
            raise Error(f"{other.root} has unfinished batches. Collect them there first")

        def placed(row):
            path = Path(row["path"])
            return study._stored(other.root / path, path.is_absolute())

        def project(facts):  # its proofs are checked where they were made, not here
            return {**facts, "project": f"{prefix}: {facts['project']}",
                    "imported": facts.get("imported", str(other.root))}

        note = read_note(other) or {}
        partial = any("results" in one for one in _notes(note))
        # Copies stay out of sight until nothing can refuse the import any more.
        with study.blobs.staging(), study.logs.staging():
            records = _records(other)
            keys, removals = _contents(records), study.records.removals

            def copies():
                missing, damaged = _copy(other.blobs, study.blobs, keys)
                if damaged:
                    raise Error(f"A stored copy in {other.root} is damaged. Run praxic verify there. Nothing was imported")
                return missing

            lacking = copies()
            logs = _copy_logs(other, study, records)
            taken = note.get("taken") or time.strftime(_TIME, time.gmtime())

            def compare(discard_changes):
                copy = _Copy(study, other, records, logs, renamed=renamed, placed=placed, project=project,
                             prefix=prefix, partial=partial,
                             taken=taken, discard_changes=discard_changes)
                copy.write()
                return copy, copy.report()

            hint = (f"To take their version and remove your additions under {prefix}/, "
                    "repeat with --discard-changes (discard_changes=True in Python)")

            def alternative():
                # Do not recommend an import that would break a local dependency or overwrite active work.
                with suppress(Error, sqlite3.OperationalError), study.edit(pretend=True):
                    _, trial = compare(True)
                    return trial

            copied = {}

            def bring_records():
                copy, report = compare(discard_changes)
                if not discard_changes and (copy.kept or copy.local_tag_changes or (report["gone"] and not partial)):
                    trial = alternative()
                    if trial and (trial["replaced"] or trial["removed"]):
                        report["warnings"] = [hint]
                if not study.records.in_changes:
                    return copy, report
                copy.history(copied)
                study.blobs.publish(before=study.batches.still_ours)
                study.logs.publish(before=study.batches.still_ours)
                return copy, report

            try:
                if not study.records.in_changes:
                    # A rejected import leaves a single-file study in its original format.
                    with suppress(sqlite3.OperationalError), study.edit(pretend=True):
                        bring_records()
                with study._batch_lock():
                    # A clean or drop before we got the claim may have taken copies away.
                    if removals != study.records.removals:
                        lacking = copies()
                    copy, report = study.records.repeat(bring_records, study.edit)
            except _Refused as exc:
                if not discard_changes and alternative():
                    raise Error(f"{exc}. {hint}") from None
                raise
    if not discard_changes:
        gone = report.pop("gone")
        report.update(no_longer_there=[] if partial else gone, not_in_this_part=gone if partial else [])
    names = [n for n in copy.source if study._find(n)]
    return study._mention({
        "imported": prefix, "data": len(copy.source.keys() - {n for n in copy.source if n.startswith(TEMPLATE)}),
        "copies_missing_there": len(lacking),
        **({"part": note} if note else {}), **report}, Aim([]), names)


# A part as a study --------------------------------------------------------------


def extract(study, folder, names=None, *, select=None, include_hidden=False):
    """See ``Study.extract``."""
    aim = Aim([])
    if names is not None or select is not None:
        if not names and select is None:
            raise Error("Name the results to take out, or leave the names out for the whole study")
        aim = study._aim([names] if isinstance(names, str) else names or (), select, include_hidden, acting=True)
        names = list(dict.fromkeys(aim.names))
        if not names:
            tags = ", ".join(sorted({tag for n in aim.hidden for tag in study._hiding(n)}))
            why = f"Everything that matches is hidden by a tag ({tags}). Add --include-hidden to take it" if tags else (
                "Nothing matches the condition")
            raise Error(f"{why}. No part was written")
    target = _destination(study, folder)
    records = _records(study, names)
    # Copied data can be hidden, and matches can stay behind for the same reason. Say both.
    shaped = study._mention({"selected": len(names)} if select is not None else {}, aim,
                            [r["name"] for r in records.rows if r["kind"] != "template"])
    files = _Files(study, records)
    # Nobody should find half a part, so it gets its name when it is complete.
    draft = target.with_name(f".{target.name}.{secrets.token_hex(4)}")
    try:
        draft.mkdir(parents=True)
        with type(study)(draft, create=True) as part:
            _fill(part, study, records, files, names)
        draft.rename(target)
    except OSError as exc:
        raise Error(f"Could not write {target}: {exc}") from None
    finally:
        shutil.rmtree(draft, ignore_errors=True)  # gone already if it was renamed
    with type(study)(target, read_only=True) as part:
        states = part._reported_states(names or part.names())
        return {
            "folder": str(target), "results": names, "data": len(part.names()), "operations": len(records.ops),
            "not_current": {n: states[n]["state"] for n in names or part.names() if states[n]["state"] not in FINE},
            **part.verify(), **shaped,
        }


def _destination(study, folder):
    """Where to write, unless that would change what this study says. Follows links."""
    target = (study.root / folder).resolve()
    if ".praxic" in target.parts or target.is_relative_to(study.home.resolve()):
        raise Error(f"{target} belongs to Praxic. Choose another folder")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise Error(f"{target} already exists. Choose a new folder, so that nothing done there is lost")
    declared = {}  # {place: what it is for}. A missing file counts too, since a new one there would replace it
    for name in study.names():
        if path := study.data(name)["path"]:
            declared[Path(os.path.normpath(study.root / path))] = declared[(study.root / path).resolve()] = name
    for place, name in declared.items():
        if place.is_relative_to(target) or target.is_relative_to(place):
            raise Error(f"{target} is where this study expects its file {name!r}. Choose another folder")
    for op in study.operations("lean"):
        for name in op["outputs"].values():
            facts = run["facts"] if (run := study.run_of(name)) else {"imported": True}
            if "imported" not in facts and target.is_relative_to((study.root / facts["project"]).resolve()):
                raise Error(f"{target} is inside the Lean project {facts['project']}, which would then include it. "
                            "Choose another folder")
    return target


def _fill(part, study, records, files, names):
    _, damaged = _copy(study.blobs, part.blobs, _contents(records))
    logs = _copy_logs(study, part, records)
    files.copy(part.root)
    with part.edit():
        copy = _Copy(part, study, records, logs, renamed=lambda name: name, placed=lambda row: files.moved(row["path"]),
                     project=lambda f: f if "imported" in f else {**f, "project": files.moved(f["project"])})
        copy.write()
        part.records.db.execute("INSERT INTO retention VALUES (1, ?)", (history.limit(study.records),))
        selected = {r["name"] for r in (*records.rows, *records.ops)} if names else None
        copy.history({}, selected)
        # The part can go on importing where this study would.
        part.records.put_imported({n: {**row, "was": _moved(row["was"], files)} for n, row in study.records.imported().items()
                                   if n in part.records.data or n in part.records.ops or not (
                                       n in study.records.data or n in study.records.ops)})
    history.dispose(part.records, part.home)
    work = {}
    progress = study.batches.progress()
    study._observe(work, [r["name"] for r in records.rows if r["kind"] != "template"], progress=progress)
    unfinished = {}
    for name, entry in work.get("pending", {}).items():
        pool = progress.pools[entry["batch"].partition(".")[0]]
        unfinished[name] = {**entry, "had": _had(part, name), "machine": pool.get("machine")}
    stored = study._stored_copies()
    note = {
        "from": str(study.root), "host": platform.node(), "taken": time.strftime(_TIME, time.gmtime()),
        "results": names,
        # What the records of the part cannot show.
        "unfinished": unfinished,
        "unknown_pools": sorted(progress.unreadable),
        "damaged": {key: stored.get(key, key) for key in sorted(damaged)},
        "earlier": read_note(study),
    }
    (part.home / _NOTE).write_text(json.dumps({k: v for k, v in note.items() if v}, indent=2))
    if not damaged:
        there, here = study.states(part.names()), part.states(part.names())
        if changed := [n for n in part.names() if there[n]["state"] != here[n]["state"]]:
            raise Error(f"{', '.join(changed[:5])} changed while it was taken out. Try again")


def _moved(shape, files):
    match shape["is"]:
        case ["file", str(path), content]:
            return {**shape, "is": ["file", files.moved(path), content]}
    return shape


def _had(study, operation):
    """The runs behind the results of an operation, to tell whether it ran again since."""
    return {d: (run := study.run_of(d)) and run["origin"] for d in study.records.ops[operation]["outputs"].values()}


class _Files:
    """Where the researcher's files go. Those outside the study have no place in it yet."""

    def __init__(self, study, records):
        self.study = study
        self.paths = [r["path"] for r in records.rows if r["path"]]
        projects = {run["facts"]["project"] for run in records.runs.values()
                    if "project" in run["facts"] and "imported" not in run["facts"]}
        self.paths += [os.path.join(p, f) for p in sorted(projects) for f in lean.project_files(study, p)]
        taken = {Path(p).parts[0] for p in self.paths if self._inside(p)}
        self.outside = "outside"
        while self.outside in taken:
            self.outside += "-"

    def _full(self, path):
        return Path(os.path.normpath(self.study.root / path))

    def _inside(self, path):
        full = self._full(path)
        return full.is_relative_to(self.study.root) and not full.is_relative_to(self.study.home)

    def moved(self, path):
        """The path in the part. The end of it stays, since commands can see a file name."""
        full = self._full(path)
        if self._inside(path):
            return os.path.relpath(full, self.study.root)
        return os.path.join(self.outside, full.relative_to("/"))

    def copy(self, root):
        for path in dict.fromkeys(self.paths):
            source, target = self._full(path), root / self.moved(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy(source, target)
            except FileNotFoundError:
                continue  # verify names it, there and here
            except OSError as exc:
                raise Error(f"Cannot copy {source}: {exc}") from None
            if hash_file(target) != self.study.digests.of(source):
                raise Error(f"{source} changed while it was copied. Try again")


# What a study does not hold -------------------------------------------------------


def read_note(study):
    """What was written down when this study was taken out of another one, or None. Leaves out what is settled."""
    try:
        note = json.loads((study.home / _NOTE).read_bytes())
    except FileNotFoundError:
        return None
    return _open(study, note)


def _open(study, note):
    waiting = {name: entry for name, entry in note.get("unfinished", {}).items()
               if name in study.records.ops and _had(study, name) == entry["had"]}
    damaged = {key: name for key, name in note.get("damaged", {}).items() if not study.blobs.has(key)}
    earlier = note.get("earlier")
    note = {**note, "unfinished": waiting, "damaged": damaged, "earlier": earlier and _open(study, earlier)}
    return {k: v for k, v in note.items() if v}


def _notes(note):
    """The note of a part, and those of the parts it was taken from."""
    while note:
        yield note
        note = note.get("earlier")


def gaps(study):
    """What results rest on, or a reviewer would ask for, that is not in the study."""
    logs, commands, programs, proofs, rendered = [], [], {}, {}, {}
    for op in study.operations("execute", "lean"):
        for name in op["outputs"].values():
            if not (run := study.run_of(name)):
                continue
            facts = run["facts"]
            if op["kind"] == "lean":
                programs.setdefault(facts["lean"].replace("(version ", ""), []).append(name)
                if "imported" in facts:
                    proofs[name] = f"It can only be checked again in {facts['imported']}"
                elif why := lean.obstacle(study, op, facts, rendered):
                    proofs[name] = why
                if packages := lean.packages(study, facts):
                    programs.setdefault(packages, []).append(name)
                continue
            if not _sound(study, study.log_of(run)):
                logs.append(name)
            if not facts.get("argv"):
                commands.append(name)
            program = facts["program"]
            if os.path.isabs(program["path"]):
                programs.setdefault(f"{program['path']} ({program['digest'][:12]})", []).append(name)
            elif interpreter := _interpreter(study, program["digest"]):
                programs.setdefault(f"{interpreter} (in the first line of {program['path']})", []).append(name)
    if latest := study.batches.state.failures():
        for name, match in study._outcomes(set(latest), latest, Links(study)).items():
            if match and "blocked_by" not in match and (match.get("log_unavailable") or not all(
                    _sound(study, study.root / log) for log in match["logs"])):
                logs.append(name)
    note = read_note(study)
    return {"missing_logs": logs, "missing_commands": commands, "installed_programs": programs,
            "unchecked_proofs": proofs, **({"part": note} if note else {})}


def _interpreter(study, key):
    """What the first line of a script says it should run with."""
    try:
        with open(study.blobs.path(key), "rb") as script:
            first = script.readline(256)
    except FileNotFoundError:
        return None
    return first[2:].decode(errors="replace").strip() if first.startswith(b"#!") else None


def lacks(report, deleted):
    """One line for each kind of thing that ``verify`` found missing, so that nobody has to know all fields."""
    found = []
    unfinished, pools, damaged = ({item for note in _notes(report.get("part")) for item in note.get(key, ())}
                                  for key in ("unfinished", "unknown_pools", "damaged"))
    for items, what in (
            (report["missing_sources"], "Declared files that are missing"),
            (report["deleted"], "Stored copies that were deleted"),
            (report["damaged"], "Stored copies that are damaged"),
            (damaged - deleted, "Stored copies that were damaged when this part was taken"),
            (report["missing_logs"], "Results or failures without an intact log"),
            (report["missing_commands"], "Results without a recorded command"),
            (report["installed_programs"], "Programs or packages installed on the machine and not included"),
            (report["unchecked_proofs"], "Proofs that cannot be checked again here"),
            (unfinished, "Operations that were unfinished when this part was taken"),
            (pools, "Pools that could not be read when this part was taken")):
        if items:
            found.append(f"{what}: {len(items)}")
    return found
