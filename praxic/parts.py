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
    failures: dict  # {operation: its last failure, if that still says something}


def _records(study, names=None):
    """The records of the whole study, or of these data and everything they rest on."""
    latest = study.batches.state.failures()
    matches = study._outcomes(set(latest), latest, Links(study)) if latest else {}
    found, ops = (None, study.operations()) if names is None else _closure(study, names, matches)
    rows = [r for name, r in study.records.data.items() if found is None or name in found]
    kept = {op["name"] for op in ops}
    return _Records(rows, ops, {r["name"]: run for r in rows if (run := study.run_of(r["name"]))},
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
            made = target.put_file(source.path(key))
        except FileNotFoundError:
            gone.add(key)
            continue
        if made != key:
            damaged.add(key)
            target.path(made).unlink()
    return gone, damaged


def _contents(records, extra=()):
    """The digests of all stored bytes that these records mention."""
    keys = {r["content"] for r in records.rows if r["content"]}
    for run in (*records.runs.values(), *extra):
        keys |= {split(k)[0] for k in (*run["inputs"].values(), *run["outputs"].values())}
    return keys - {None}


def _copy_logs(there, here, records, extra=()):
    """Keep the logs that still exist. Returns {run ID: digest} and {operation: {file: digest}}."""
    ran = {run["id"]: here.logs.put_file(path) for run in (*records.runs.values(), *extra)
           if (path := there.log_of(run))}
    failed = {name: {file: here.logs.put_file(path) for file in entry.get("logs", ())
                     if (path := failures.log(there.home, entry, file))}
              for name, entry in records.failures.items()}
    return ran, failed


# Records ----------------------------------------------------------------------


def _write(here, there, records, logs, *, renamed, placed, project, extra=()):
    """Declare all of it in ``here``. Call it inside ``edit``, so it happens completely or not at all.

    ``renamed`` gives the name here, ``placed`` the path of a file, and ``project`` the
    facts of a proof.
    """
    ran, failed = logs

    def copied(run):
        """The same operation that happened there, as one that happened here."""
        facts = {k: v for k, v in run["facts"].items() if k != "log_copy"}
        if "project" in facts:
            facts = project(facts)
        # The log does not tell two runs apart. A run stays one, whichever way it comes.
        content = [run["recipe"], run["inputs"], run["outputs"], facts]
        log = {"log_copy": ran[run["id"]]} if run["id"] in ran else {}
        return here.record(*content[:3], {**facts, **log}, finished=run["finished"],
                           origin=f"import {digest(dumps([*content, run['finished']]))}")

    ops, makers = {}, {}
    for op in records.ops:
        # Later judgments of a claim look for this name.
        ops[op["name"]] = (f"judge:{renamed(op['outputs']['claim'])}" if op["kind"] == "judgment"
                           else renamed(op["name"]))
        makers |= {renamed(d): ops[op["name"]] for d in op["outputs"].values()}
    _release(here, records.rows, renamed, makers)
    for row in records.rows:
        name = renamed(row["name"])
        if row["kind"] == "template":
            # Removed ones too, but only for good once their operations are here.
            spec = {k: v for k, v in there._spec(row).items() if k not in ("recipe", "deleted")}
            here.records.put_data(name, kind="template", command=json.dumps(spec), about=row["about"])
            continue
        if row["path"]:
            here._put(name, "file", path=placed(row), about=row["about"])
        elif row["content"]:
            here._put(name, row["kind"], content=row["content"], lean=row["lean"], about=row["about"])
        elif not here._find(name) or not here.producer(name):
            here._put(name, "file")
            here.records.put_data(name, path=None, content=None)
        if row["withdrawn"]:
            here.records.put_data(name, withdrawn=row["withdrawn"])
    for op in records.ops:
        inputs, outputs = ({p: renamed(d) for p, d in op[k].items()} for k in ("inputs", "outputs"))
        does = renamed(op["does"]) if op["kind"] == "execute" else op["does"]
        here._connect(ops[op["name"]], does, inputs, outputs, inline=op.get("inline", ()))
    templates = {r["name"]: renamed(r["name"]) for r in records.rows if r["kind"] == "template"}
    for name, new in templates.items():
        here.records.put_data(new, command=there.records.data[name]["command"])
        here._require_ports(new, except_for=ops.values())
    for old, new in {**ops, **templates}.items():
        for one in here.records.rules_of(new):
            here.records.drop_rule(one["id"])
        for one in there.records.rules_of(old):
            here.records.put_rule(**{**one, "id": None, "owner": new, "claim": one["claim"] and renamed(one["claim"]),
                                     "given": {p: renamed(d) for p, d in one["given"].items()}})
    for name, run in records.runs.items():
        here.bind(renamed(name), copied(run), {p: renamed(c) for p, c in run["because"].items()})
    for run in extra:
        copied(run)
    if records.failures:
        here.records.require_current()  # the table for them came with a later format
    for name, entry in records.failures.items():
        cause = entry.get("blocked_by")
        if any(here.run_of(renamed(d)) and d not in records.runs for d in there.records.ops[name]["outputs"].values()):
            continue  # it ran here since
        here.batches.state.set_failure(ops[name], {
            **entry, "declaration": here._attempt_basis(here.records.ops[ops[name]]), "copies": failed[name],
            **({"blocked_by": ops.get(cause, renamed(cause))} if cause else {})})
    names = {renamed(r["name"]) for r in records.rows if r["kind"] != "template"}
    here._require_acyclic(names)
    return names


def _release(here, rows, renamed, makers):
    """Let go of results that an earlier copy got from an operation which no longer makes them.

    Otherwise a claim would keep a judgment that was taken back there. What
    somebody judged or proved here stays.
    """
    for row in rows:
        name = renamed(row["name"])
        op = here.producer(name) if row["kind"] != "template" else None
        if op is None or makers.get(name) == op["name"]:
            continue
        run = here.run_of(name)
        if row["kind"] == "claim" and run and not (run["origin"] or "").startswith(_COPIED):
            continue
        rest = {p: d for p, d in op["outputs"].items() if d != name}
        if rest:
            here.records.put_data(name, run=None, because={})
            here.records.put_op(op["name"], op["does"], op["inputs"], rest, inline=op.get("inline", ()))
            here._drop_rules(op["name"], op["inputs"], rest)
        else:
            here._drop_op(op["name"])
            here._sweep_templates([op["does"]])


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
            names = _write(study, other, records, logs, renamed=renamed, placed=placed, project=project)
    old = [n for n in study.names() if n.startswith(f"{prefix}/") and n not in names]
    return {"imported": prefix, "data": len(names), "copies_missing_there": len(lacking),
            "no_longer_there": sorted(old)}


# A part as a study --------------------------------------------------------------


def extract(study, folder, names=None):
    """See ``Study.extract``."""
    target = Path(os.path.normpath(study.root / folder))
    if target.is_relative_to(study.home):
        raise Error(f"{target} belongs to Praxic. Choose another folder")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise Error(f"{target} already exists. Choose a new folder, so that nothing done there is lost")
    if names is not None:
        names = list(dict.fromkeys(study._targets([names] if isinstance(names, str) else names)))
        if not names:
            raise Error("Name the results to take out, or leave the names out for the whole study")
    records = _records(study, names)
    files = _Files(study, records)
    # Nobody should find half a part, so it gets its name when it is complete.
    draft = target.with_name(f".{target.name}.{secrets.token_hex(4)}")
    draft.mkdir(parents=True)
    try:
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


def _fill(part, study, records, files, names):
    # Earlier runs that a plan would reuse have no name in the graph.
    reused = study._plan(*names or ())["reused"].values()
    spare = [run for key, _ in reused if (run := study.records.run(key))]  # unless just cleaned away
    _, damaged = _copy(study.blobs, part.blobs, _contents(records, spare))
    logs = _copy_logs(study, part, records, spare)
    files.copy(part.root)
    with part.edit():
        _write(part, study, records, logs, renamed=lambda name: name, placed=lambda row: files.moved(row["path"]),
               project=lambda f: f if "imported" in f else {**f, "project": files.moved(f["project"])}, extra=spare)
    work = {}
    study._observe(work, [r["name"] for r in records.rows if r["kind"] != "template"])
    stored = study._stored_copies()
    note = {
        "from": str(study.root), "host": platform.node(), "taken": time.strftime("%Y-%m-%d %H:%M:%S"),
        "results": names,
        # What the records of the part cannot show.
        "unfinished": work.get("pending", {}),
        "unknown_pools": sorted(study.batches.progress().unreadable),
        "damaged": sorted(stored.get(key, key) for key in damaged),
        "earlier": read_note(study),
    }
    (part.home / _NOTE).write_text(json.dumps({k: v for k, v in note.items() if v}, indent=2))
    if not damaged:
        there, here = study.states(part.names()), part.states(part.names())
        if changed := [n for n in part.names() if there[n]["state"] != here[n]["state"]]:
            raise Error(f"{', '.join(changed[:5])} changed while it was taken out. Try again")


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
    """What was written down when this study was taken out of another one, or None."""
    try:
        return json.loads((study.home / _NOTE).read_bytes())
    except FileNotFoundError:
        return None


def gaps(study):
    """What results rest on, or a reviewer would ask for, that is not in the study."""
    logs, commands, programs, proofs = [], [], {}, {}
    for op in study.operations("execute", "lean"):
        for name in op["outputs"].values():
            if not (run := study.run_of(name)):
                continue
            facts = run["facts"]
            if op["kind"] == "lean":
                programs.setdefault(facts["lean"].replace("(version ", ""), []).append(name)
                if "imported" in facts:
                    proofs[name] = f"It can only be checked again in {facts['imported']}"
                elif why := lean.obstacle(study, op, facts["project"]):
                    proofs[name] = why
                if packages := lean.packages(study, facts):
                    programs.setdefault(packages, []).append(name)
                continue
            if not study.log_of(run):
                logs.append(name)
            if not facts.get("argv"):
                commands.append(name)
            program = facts["program"]
            if os.path.isabs(program["path"]):
                programs.setdefault(f"{program['path']} ({program['digest'][:12]})", []).append(name)
    if latest := study.batches.state.failures():
        for name, match in study._outcomes(set(latest), latest, Links(study)).items():
            if match and match.get("log_unavailable"):
                logs.append(name)
    note = read_note(study)
    return {"missing_logs": logs, "missing_commands": commands, "installed_programs": programs,
            "unchecked_proofs": proofs, **({"part": note} if note else {})}
