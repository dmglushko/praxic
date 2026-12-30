"""Parts of a study as studies of their own, and studies inside other studies.

Both copy records between two studies and leave the source as it is. A part keeps
all names and gets its own copy of every file. An import puts a prefix before the
names and leaves the files where they are.
"""

import json
import os
import platform
import secrets
import shutil
import time
from pathlib import Path
from typing import NamedTuple

from . import lean
from .graph import FINE, TEMPLATE, Links, check_name, split
from .store import Error, digest, dumps, hash_file
from .workflow import failures

_NOTE = "part.json"
_COPIED = "run import "  # how the origin of a copied run starts


class _Records(NamedTuple):
    """What to copy. Rows and operations stay in the order of declaration."""

    rows: list
    ops: list
    runs: dict  # {data: the run its result came from}
    spare: list  # earlier runs without a name in the graph that a plan would reuse
    failures: dict  # {operation: its last failure, if that still says something}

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
    # What is wanted decides which runs fit, so also ask for every result on its own account.
    plans = [study._plan(*names)] if names else []
    if made := [d for op in ops if op["kind"] == "execute" for d in op["outputs"].values()]:
        plans.append(study._plan(*made))
    spare = [run for plan in plans for key, _ in plan["reused"].values() if (run := study.records.run(key))]
    return _Records(rows, ops, {r["name"]: run for r in rows if (run := study.run_of(r["name"]))}, spare,
                    {name: latest[name] for name, match in matches.items() if match and name in kept})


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


def _copy(source, target, keys):
    """Copy stored bytes. Returns those that are gone, and those that are damaged."""
    gone, damaged = set(), set()
    for key in keys:
        if target.has(key):
            continue
        try:
            if target.put_file(source.path(key), key) != key:
                damaged.add(key)
        except FileNotFoundError:
            gone.add(key)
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
    ran = {run["id"]: here.logs.put_file(path) for run in records.happened()
           if _sound(there, path := there.log_of(run))}
    failed = {name: {file: here.logs.put_file(path) for file in entry.get("logs", ())
                     if _sound(there, path := failures.log(there.home, entry, file))}
              for name, entry in records.failures.items()}
    return ran, failed


# Records ----------------------------------------------------------------------


def _shape(study, name, *, renamed=lambda name: name, placed=lambda row: row["path"],
           label=lambda run: run["origin"] or f"#{run['id']}", latest=None):
    """What a study says about data, a template or an operation, in a form that two studies can compare."""
    if op := study.records.ops.get(name):
        shape = {"is": [renamed(op["does"]) if op["kind"] == "execute" else op["does"],
                        *({p: renamed(d) for p, d in op[k].items()} for k in ("inputs", "outputs")),
                        sorted(op.get("inline", ()))],
                 "failure": _failure_id(latest.get(name), renamed)}
    elif row := study.records.data.get(name):
        if row["kind"] != "template":
            run = study.run_of(name)
            return {"is": [row["kind"], placed(row) if row["path"] else None, row["content"], row["lean"]],
                    "about": row["about"], "withdrawn": row["withdrawn"], "run": run and label(run)}
        shape = {"is": [row["command"]], "about": row["about"]}
    else:
        return None
    rules = [[r["output"], r["input"], int(r["depends"]), r["claim"] and renamed(r["claim"]),
              {p: renamed(d) for p, d in r["given"].items()}, r["pinned"], int(r["marked"])]
             for r in study.records.rules_of(name)]
    return {**shape, "rules": sorted(rules, key=dumps)}


def _failure_id(entry, renamed):
    """Tells attempts apart. Where an entry keeps its logs differs between studies."""
    if entry is None:
        return None
    cause = entry.get("blocked_by")
    return digest(dumps([entry["batch"], entry["inputs"], entry.get("error"), cause and renamed(cause)]))


def _brought(study):
    """{name: (prefix, shape)}: what imports brought, as it was there."""
    known = study.records.imported()
    if known is not None:
        return known
    # Before format 12 only an import could label a run like this, and nothing else was recorded.
    records, latest = study.records, study.batches.state.failures()

    def imported(data):
        return (run := study.run_of(data)) and (run["origin"] or "").startswith(_COPIED)

    prefixes = {name.partition("/")[0] + "/" for name in study.names() if imported(name)}
    ops = [op for op in study.operations() if any(imported(d) for d in op["outputs"].values()) or (
        op["name"].startswith(tuple(prefixes)) and not any(study.run_of(d) for d in op["outputs"].values()))]
    mine = [op for op in study.operations() if op not in ops]
    local = {d for op in mine for d in (op["name"], *op["outputs"].values())}
    local |= {op["inputs"]["reasoning"] for op in mine if op["kind"] == "judgment"}
    names = [op["name"] for op in ops] + [n for n in records.data if n not in local
                                          and n.removeprefix(TEMPLATE).startswith(tuple(prefixes))]
    found = {}
    for name in names:
        shape = _shape(study, name, latest=latest)
        if "withdrawn" in shape:
            shape["withdrawn"] = None  # if it was done here, the next import must not undo it
        found[name] = name.removeprefix(TEMPLATE).removeprefix("judge:").partition("/")[0], shape
    return found


class _Copy:
    """Declares records of ``there`` in ``here``. Use it inside ``edit``, so all of it happens or nothing.

    ``renamed`` gives the name here, ``placed`` the path of a file, and ``project`` the
    facts of a proof.

    An import can meet work that was done here since the last one. For every name we
    know what was brought then. Where only one side changed since, that side counts. Where both
    did, one of them would be lost, so the import is refused. The exception is a result of a
    command, see ``_choose``. The run that loses stays stored, and the report names the result.
    """

    def __init__(self, here, there, records, logs, *, renamed, placed, project, prefix=None):
        self.here, self.there, self.records, self.prefix = here, there, records, prefix
        self.renamed = renamed
        self.logs, self.failed_logs = logs
        self.latest = here.batches.state.failures()
        self.runs = {run["id"]: self._copied(run, project) for run in records.happened()}
        # Later judgments of a claim look for this name.
        self.ops = {op["name"]: f"judge:{renamed(op['outputs']['claim'])}" if op["kind"] == "judgment"
                    else renamed(op["name"]) for op in records.ops}
        self.makers = {renamed(d): self.ops[op["name"]] for op in records.ops for d in op["outputs"].values()}
        names = [*((r["name"], renamed(r["name"])) for r in records.rows), *self.ops.items()]
        self.theirs = {new: _shape(there, old, renamed=renamed, placed=placed, latest=records.failures,
                                   label=lambda run: f"run {self.runs[run['id']][0]}") for old, new in names}
        self.owners = {new: old for old, new in names}
        self.labels = {n: shape["run"] for n, shape in self.theirs.items() if "run" in shape}
        self.brought = _brought(here) if prefix else {}
        self.base = {name: was for name, (_, was) in self.brought.items()}
        self.mine = {n: _shape(here, n, latest=self.latest) for n in (*here.records.data, *here.records.ops)}
        self.kept, self.released, self.replaced = set(), {}, []

    def _copied(self, run, project):
        """The same operation that happened there, as one that happened here."""
        facts = {k: v for k, v in run["facts"].items() if k != "log_copy"}
        if "project" in facts:
            facts = project(facts)
        # The log does not tell two runs apart. A run stays one, whichever way it comes.
        content = [run["recipe"], run["inputs"], run["outputs"], facts]
        return f"import {digest(dumps([*content, run['finished']]))}", content, run["finished"]

    # Whose version counts

    def _take(self, name, part, conflict):
        """Whether to take their version of this part."""
        mine, base, theirs = self.mine.get(name), self.base.get(name), self.theirs[name]
        if mine is None or mine[part] == theirs[part] or base and mine[part] == base[part]:
            return True
        if base and theirs[part] == base[part]:
            self.kept.add(name)
            return False
        return conflict(name)

    def _refuse(self, name):
        name = name.removeprefix(TEMPLATE)
        if name in self.base or TEMPLATE + name in self.base:
            raise Error(f"{name!r} changed there and also here since the last import. Nothing was imported. "
                        "To take theirs, undo your change or remove yours. To keep yours, give it a name "
                        f"outside {self.prefix}/")
        raise Error(f"{name!r} was made here, and now also comes from there. Nothing was imported. "
                    f"Remove yours, or give it a name outside {self.prefix}/")

    def _ours(self, op):
        """Whether somebody here made this operation, or judged or proved again with it."""
        base, mine = self.base.get(op["name"]), self.mine[op["name"]]
        return base is None or mine["is"] != base["is"] or op["kind"] != "execute" and any(
            self.mine[d]["run"] != self.base[d]["run"] for d in op["outputs"].values() if d in self.base)

    # Declarations

    def write(self):
        here = self.here
        here.records.require_current()
        self._release()
        for row in self.records.rows:
            self._template(row) if row["kind"] == "template" else self._data(row)
        ops = [(op, self.ops[op["name"]]) for op in self.records.ops]
        yours = set()
        for _, name in ops:
            does, inputs, outputs, inline = self.theirs[name]["is"]
            if self._take(name, "is", self._refuse):
                here._connect(name, does, inputs, outputs, inline=inline)
            elif self.mine[name]["is"][2] != outputs:
                self._refuse(name)
            else:
                yours.add(name)
        for row in self.records.rows:
            if row["kind"] == "template" and self._template_taken(name := self.renamed(row["name"])):
                # A removed one can go for good only now that its operations are here.
                here.records.put_data(name, command=row["command"])
        for name in {self.renamed(r["name"]) for r in self.records.rows if r["kind"] == "template"}:
            here._require_ports(name)
        for name, shape in self.theirs.items():
            if "rules" in shape and name not in yours and self._take(name, "rules", self._refuse):
                self._rules(name)
        ops = [(op, name) for op, name in ops if name not in yours]
        self._results(ops)
        self._failures(ops)
        names = {self.renamed(r["name"]) for r in self.records.rows if r["kind"] != "template"}
        here._require_acyclic(names)
        if self.prefix:
            here.records.put_imported({
                **(self.brought if here.records.imported() is None else {n: self.brought[n] for n in self.shrunk}),
                **{n: (self.prefix, shape) for n, shape in self.theirs.items()}})
        return names

    def _release(self):
        """Let go of results that an operation from an earlier import no longer makes there."""
        here, self.shrunk = self.here, set()
        for row in self.records.rows:
            name = self.renamed(row["name"])
            op = here.producer(name) if row["kind"] != "template" else None
            if op is None or self.makers.get(name) == op["name"]:
                continue
            if self._ours(op):
                if row["kind"] == "claim" and name not in self.makers:
                    self.kept.add(name)  # somebody here supports it
                    continue
                self._refuse(name)
            self.released[name] = op["name"]
            rest = {p: d for p, d in op["outputs"].items() if d != name}
            if rest:
                here.records.put_data(name, run=None, because={})
                here.records.put_op(op["name"], op["does"], op["inputs"], rest, inline=op.get("inline", ()))
                here._drop_rules(op["name"], op["inputs"], rest)
                self.shrunk.add(op["name"])
                for shape in (self.base[op["name"]], self.mine[op["name"]]):
                    shape["is"][2] = rest
            else:
                here._drop_op(op["name"])
                here._sweep_templates([op["does"]])
                self.shrunk.discard(op["name"])

    def _template_taken(self, name):
        return self._take(name, "is", self._refuse)

    def _template(self, row):
        name = self.renamed(row["name"])
        if self._template_taken(name):
            spec = {k: v for k, v in self.there._spec(row).items() if k not in ("recipe", "deleted")}
            self.here.records.put_data(name, kind="template", command=json.dumps(spec))
        if self._take(name, "about", lambda name: True):
            self.here.records.put_data(name, about=row["about"])

    def _data(self, row):
        here, name = self.here, self.renamed(row["name"])
        kind, path, content, lean_text = self.theirs[name]["is"]
        if self._take(name, "is", self._refuse):
            if not (here._find(name) and here.producer(name) and not path and not content):
                here._put(name, kind, path=path, content=content)
                here.records.put_data(name, path=path, content=content, lean=lean_text)
        elif kind != "claim" and name in self.makers:
            self._refuse(name)
        if self._take(name, "about", lambda name: True):
            here.records.put_data(name, about=row["about"])
        # Taken back on either side means taken back.
        if self._take(name, "withdrawn", lambda name: row["withdrawn"] is not None):
            here.records.put_data(name, withdrawn=row["withdrawn"])

    def _rules(self, owner):
        records = self.here.records
        for one in records.rules_of(owner):
            records.drop_rule(one["id"])
        for one in self.there.records.rules_of(self.owners[owner]):  # in this order, which decides between equals
            records.put_rule(**{**one, "id": None, "owner": owner, "claim": one["claim"] and self.renamed(one["claim"]),
                                "given": {p: self.renamed(d) for p, d in one["given"].items()}})

    # What happened

    def _results(self, ops):
        here, ids, ran_here = self.here, {}, []
        for key, (origin, content, finished) in self.runs.items():
            ids[key] = here.record(*content, finished=finished, origin=origin)
            if key in self.logs:
                here.records.add_log(ids[key], self.logs[key])
        self.bindings = {self.renamed(d): (run and ids[run["id"]], {
            p: self.renamed(c) for p, c in run["because"].items()} if run else None)
            for op, _ in ops for d in op["outputs"].values() for run in [self.records.runs.get(d)]}
        for op, _ in ops:
            for name in map(self.renamed, op["outputs"].values()):
                mine, base = (known.get(name, {}).get("run") for known in (self.mine, self.base))
                if name in self.released or here.run_of(name) is None or mine in (base, self.theirs[name]["run"]):
                    here.bind(name, *self.bindings[name])
                elif op["kind"] == "execute":
                    ran_here.append(name)
                elif self._take(name, "run", self._refuse):
                    here.bind(name, *self.bindings[name])
        if ran_here:
            self._choose(ran_here)

    def _choose(self, names):
        """Between a run that somebody made here and what the other study has now.

        Inputs first, because one of these results can be made from another. A plan
        still finds the run that loses.
        """
        here, links = self.here, Links(self.here)
        for name in here._order(here._upstream(names, links), links):
            if name not in names:
                continue
            maker, was, theirs = self.makers[name], self.base.get(name), self.bindings[name][0]
            fits = self._fits(name, here.run_of(name))
            if theirs:
                old = was is not None and was["run"] == self.theirs[name]["run"]
                if fits and (old or not self._fits(name, here.records.run(theirs))):
                    self.kept.add(name)
                    continue
                self.replaced.append(name)
            else:
                now, before = self.theirs[maker], self.base.get(maker)
                changed = not (was and before) or was["run"] or now["is"] != before["is"] or now["failure"]
                if fits or not changed:
                    self.kept.add(name)
                    continue
            here.bind(name, *self.bindings[name])

    def _fits(self, name, run):
        return not self.here.differences(name, self.here.producer(name), run)

    def _failures(self, ops):
        state = self.here.batches.state
        for op, name in ops:
            entry, theirs, base = self.records.failures.get(op["name"]), self.theirs[name], self.base.get(name)
            mine = (self.mine.get(name) or theirs)["failure"]
            brought = mine is None or mine == theirs["failure"] or base and mine == base["failure"]
            ran = [d for d in map(self.renamed, op["outputs"].values())
                   if (run := self.here.run_of(d)) and run["origin"] != self.labels.get(d) and self._fits(d, run)]
            if not brought and (entry is None or base and base["failure"] == theirs["failure"] or self.here._last_failure(
                    self.here.records.ops[name], self.latest[name], Links(self.here))):
                continue  # an attempt here
            if entry and not ran:
                cause = entry.get("blocked_by")
                state.set_failure(name, {
                    **entry, "declaration": self.here._attempt_basis(self.here.records.ops[name]),
                    "copies": self.failed_logs[op["name"]], **({"blocked_by": self.renamed(cause)} if cause else {})})
            elif mine:
                state.clear_failure(name)


# A study inside another one -----------------------------------------------------


def bring(study, folder, prefix):
    """See ``Study.import_study``."""
    check_name(prefix)
    if study.read_only:
        raise Error("This study was opened read-only")
    study.batches.check_host()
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

        def project(facts):  # its proofs are checked there, not here
            return {**facts, "project": f"{prefix}: {facts['project']}", "imported": str(other.root)}

        records = _records(other)
        lacking, damaged = _copy(other.blobs, study.blobs, _contents(records))
        if damaged:
            raise Error(f"A stored copy in {other.root} is damaged. Run praxic verify there")
        logs = _copy_logs(other, study, records)
        with study.edit():
            copy = _Copy(study, other, records, logs, renamed=renamed, placed=placed, project=project, prefix=prefix)
            names = copy.write()
            gone = [n for n, (whose, _) in study.records.imported().items()
                    if whose == prefix and n not in names and study._find(n)]
    return {"imported": prefix, "data": len(names), "copies_missing_there": len(lacking),
            "no_longer_there": sorted(gone), "released": copy.released, "replaced_results": sorted(copy.replaced),
            "kept_from_here": sorted(n.removeprefix(TEMPLATE) for n in copy.kept)}


# A part as a study --------------------------------------------------------------


def extract(study, folder, names=None):
    """See ``Study.extract``."""
    if names is not None:
        names = list(dict.fromkeys(study._targets([names] if isinstance(names, str) else names)))
        if not names:
            raise Error("Name the results to take out, or leave the names out for the whole study")
    target = _destination(study, folder)
    records = _records(study, names)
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
            **part.verify(),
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
        # The part can go on importing where this study would.
        part.records.put_imported({n: (prefix, _moved(was, files)) for n, (prefix, was) in _brought(study).items()
                                   if n in part.records.data or n in part.records.ops})
    work = {}
    study._observe(work, [r["name"] for r in records.rows if r["kind"] != "template"])
    stored = study._stored_copies()
    note = {
        "from": str(study.root), "host": platform.node(), "taken": time.strftime("%Y-%m-%d %H:%M:%S"),
        "results": names,
        # What the records of the part cannot show.
        "unfinished": {name: {**entry, "had": _had(part, name)} for name, entry in work.get("pending", {}).items()},
        "unknown_pools": sorted(study.batches.progress().unreadable),
        "damaged": {key: stored.get(key, key) for key in sorted(damaged)},
        "earlier": read_note(study),
    }
    (part.home / _NOTE).write_text(json.dumps({k: v for k, v in note.items() if v}, indent=2))
    if not damaged:
        there, here = study.states(part.names()), part.states(part.names())
        if changed := [n for n in part.names() if there[n]["state"] != here[n]["state"]]:
            raise Error(f"{', '.join(changed[:5])} changed while it was taken out. Try again")


def _moved(shape, files):
    if len(shape["is"]) == 4 and "run" in shape and shape["is"][1]:
        kind, path, *rest = shape["is"]
        return {**shape, "is": [kind, files.moved(path), *rest]}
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
    if latest := study.batches.state.failures():
        for name, match in study._outcomes(set(latest), latest, Links(study)).items():
            if match and "blocked_by" not in match and (match.get("log_unavailable") or not all(
                    _sound(study, study.root / log) for log in match["logs"])):
                logs.append(name)
    note = read_note(study)
    return {"missing_logs": logs, "missing_commands": commands, "installed_programs": programs,
            "unchecked_proofs": proofs, **({"part": note} if note else {})}


def lacks(report):
    """One line for each kind of thing that ``verify`` found missing, so that nobody has to know all fields."""
    note, found = report.get("part", {}), []
    for items, what in (
            (report["missing_sources"], "Declared files that are missing"),
            (report["deleted"], "Stored copies that were deleted"),
            (report["damaged"], "Stored copies that are damaged"),
            (report["missing_logs"], "Results or failures without an intact log"),
            (report["missing_commands"], "Results without a recorded command"),
            (report["installed_programs"], "Programs or packages installed on the machine and not included"),
            (report["unchecked_proofs"], "Proofs that cannot be checked again here"),
            (note.get("unfinished"), "Operations that were unfinished when this part was taken"),
            (note.get("unknown_pools"), "Pools that could not be read when this part was taken")):
        if items:
            found.append(f"{what}: {len(items)}")
    return found
