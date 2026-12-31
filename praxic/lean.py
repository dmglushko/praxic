"""Use results in Lean, and put what Lean proved into the graph.

Nobody declares the inputs of a proof. Lean knows which axioms and lemmas
every theorem used, so each theorem becomes one operation with exactly those.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from .graph import CURRENT
from .store import Error, dumps

MODULE = "Praxic"
CHECKER = "lean-is-sound"
STANDARD = {"propext", "Classical.choice", "Quot.sound"}
_HEADER = "-- praxic export "
_ALIAS = re.compile(r"[A-Za-z][A-Za-z0-9_']*")
_SETUP = ("lakefile.lean", "lakefile.toml", "lake-manifest.json", "lean-toolchain")
_INSPECT = Path(__file__).with_name("Inspect.lean")


def toolchain():
    """The directory with bin/lean, from PRAXIC_LEAN or the PATH."""
    if given := os.environ.get("PRAXIC_LEAN"):
        lean = Path(given) / "bin" / "lean"
    else:
        lean = Path(shutil.which("lean") or "lean")
    if not lean.is_file():
        raise Error("Lean was not found. Set PRAXIC_LEAN to the directory that contains bin/lean")
    return lean


# Results into Lean --------------------------------------------------------------


def export(study, folder, names, *, imports=(), fields=()):
    """Write ``Praxic.lean``, which states chosen data as axioms.

    ``names`` maps a Lean name to data. A number ``err`` gives a rational and its value ``err_eq``. A
    claim ``fine`` gives the proposition ``fine`` and the axiom ``fine_holds``.
    Pick one number from a JSON result with ``data:/path/inside``. List its
    Lean name in ``fields`` to select the field even if the whole source is
    also a data name. Claims can use earlier names and modules in ``imports``.
    """
    fields = set(fields)
    if unknown := fields - names.keys():
        raise Error(f"Unknown Lean name for --field: {', '.join(sorted(unknown))}")
    for alias in names:
        if not _ALIAS.fullmatch(alias):
            raise Error(f"{alias!r} is not a simple Lean name")
    # Keep the header and proof edges tied to the selected data even if the
    # operation later changes its output name.
    names = {alias: _result_source(study, source, alias in fields) for alias, source in names.items()}
    folder = _folder(study, folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{MODULE}.lean"
    if path.exists() and _header(path) is None:
        raise Error(f"{path} was not written by Praxic")
    spec = {"names": names, "imports": list(imports)}
    result = {"file": str(path), "names": names}
    if candidates := [alias for alias, source in names.items() if ":/" in source]:
        spec["fields"] = _selected_fields(study, spec, fields)
        result["selection"] = {a: "field" if a in spec["fields"] else "literal" for a in candidates}
    rendered, _ = _render(study, spec, folder)
    path.write_text(rendered)
    return result


def _header(path):
    first = path.read_text().partition("\n")[0]
    if not first.startswith(_HEADER):
        return None
    try:
        spec = json.loads(first[len(_HEADER):])
        return {"imports": [], **spec, "names": dict(spec["names"])}
    except (ValueError, KeyError, TypeError):
        raise Error(f"The first line of {path} is damaged. Delete the file and write it again with praxic export") from None


def _readable_header(path):
    try:
        return _header(path) if path.is_file() else None
    except Error:
        return None  # obstacle says so


def _split(source):
    name, mark, pointer = source.partition(":/")
    return name, "/" + pointer if mark else ""


def _result_source(study, source, field):
    if not field and study._find(source):
        return source
    name, pointer = _split(source)
    if field and not pointer:
        raise Error(f"Expected DATA:/pointer for --field, got {source!r}")
    if not field and not study._find(name) and source in study.records.ops:
        return study._result(source)
    result = study._result(name)
    if not pointer:
        return result
    resolved = result + ":" + pointer
    if field and study.data(result)["kind"] == "claim":
        raise Error(f"{result!r} is a claim. Choose a JSON result for --field")
    if ":/" in result or (not field and study._find(resolved)):
        raise Error(f"Ambiguous JSON source {resolved!r}. Give the result a distinct name")
    return resolved


def _selected_fields(study, spec, fields=()):
    """Honor a recorded choice. Otherwise a declared name wins regardless of its contents."""
    if "fields" in spec:
        return spec["fields"]
    return [alias for alias, source in spec["names"].items()
            if ":/" in source and (alias in fields or not study._find(source))]


def _contents(study, row):
    name = row["name"]
    if row["kind"] != "claim":
        state = study._reported_states([name])[name]["state"]
        if state != CURRENT:
            raise Error(f"{name!r} is {state}. Bring it up to date before you use it in Lean")
    return study.read(name)


def _usable_field(study, name, pointer):
    row = study._find(name)
    if not row or row["kind"] == "claim":
        return False
    try:
        _number(_contents(study, row), pointer, name)
    except (Error, OSError):
        return False
    return True


def _ambiguous_export(study, spec, folder, ambiguous):
    path = _relative(study, folder)
    command = ["praxic", "export", "./" + path if path.startswith("-") else path]
    command.extend(f"{alias}={source}" for alias, source in spec["names"].items())
    for module in spec["imports"]:
        command.extend(["--import", module])
    literal = shlex.join(command)
    for alias in ambiguous:
        command.extend(["--field", alias])
    raise Error("Ambiguous old export. " + " ".join(ambiguous.values())
                + f"\nFor the data names, run in the study directory\n  {literal}"
                + f"\nAdd --field for each field you want, as in\n  {shlex.join(command)}")


def _render(study, spec, folder):
    lines = [
        # The order matters to Lean, so this is a list of pairs.
        _HEADER + dumps({**spec, "names": list(spec["names"].items())}),
        "-- Generated. Every check writes it again.",
        *(f"import {m}" for m in spec["imports"]),
        f"namespace {MODULE}",
    ]
    fields = _selected_fields(study, spec)
    names, ambiguous = {}, {}
    for alias, source in spec["names"].items():
        name, pointer = _split(source) if alias in fields else (source, "")
        names[alias] = name
        row = study.data(name)
        lines.append(_declaration(alias, source, pointer, row, _contents(study, row)))
        if "fields" not in spec and not pointer and ":/" in source:
            base, field = _split(source)
            if _usable_field(study, base, field):
                ambiguous[alias] = f"{alias} can mean data {source!r} or field {field!r} of {base!r}."
    if ambiguous:
        _ambiguous_export(study, spec, folder, ambiguous)
    return "\n".join([*lines, f"end {MODULE}", ""]), names


def _declaration(alias, source, pointer, row, data):
    note = f"/-- `{source}`"
    if row["kind"] == "claim":
        text = data.decode().replace("-/", "- /")
        definition = f"def {alias} : Prop := {row['lean']}" if row["lean"] else f"opaque {alias} : Prop"
        return f"{note}: {text} -/\n{definition}\naxiom {alias}_holds : {alias}"
    number = _number(data, pointer, source)
    top, bottom = number.numerator, number.denominator
    if abs(top) == 1 and bottom > 1:
        # Lean 4.37's grind cannot use a hypothesis like x = 1 / 1000.
        top, bottom = 10 * top, 10 * bottom
    literal = f"{top}" if bottom == 1 else f"{top} / {bottom}"
    return f"{note} -/\nopaque {alias} : Rat\naxiom {alias}_eq : {alias} = {literal}"


def _number(data, pointer, source):
    """Exact, also for decimals: 0.1 becomes 1/10."""
    try:
        value = json.loads(data, parse_float=Decimal)
        for part in pointer.split("/")[1:]:
            part = part.replace("~1", "/").replace("~0", "~")
            value = value[int(part)] if isinstance(value, list) else value[part]
        if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
            raise TypeError
        return Fraction(value)
    except (ValueError, KeyError, IndexError, TypeError, InvalidOperation):
        raise Error(f"{source!r} is not a number") from None


# Proofs into the graph -------------------------------------------------------------


def _folder(study, folder):
    path = Path(folder)
    return path if path.is_absolute() else study.root / path


def _sources(folder):
    """{module: path} of the project's own files."""
    found = {}
    for path in sorted(folder.rglob("*.lean")):
        inside = path.relative_to(folder)
        if any(p.startswith(".") for p in inside.parts) or inside.name == "lakefile.lean":
            continue
        found[".".join(inside.with_suffix("").parts)] = path
    if not found:
        raise Error(f"No Lean files in {folder}")
    return found


def exported(study, project):
    """The data that ``Praxic.lean`` names now. Without them the project does not compile."""
    path = _folder(study, project) / f"{MODULE}.lean"
    spec = _readable_header(path)
    # A name with a pointer can mean either, see _selected_fields.
    return [name for source in (spec["names"].values() if spec else ())
            for name in {source, _split(source)[0]} if study._find(name)]


def project_files(study, project):
    """Files that a check reads besides the sources, which are inputs of each proof."""
    folder = _folder(study, project)
    found = [name for name in (f"{MODULE}.lean", *_SETUP) if (folder / name).is_file()]
    # An export can import modules that no proof used when it was checked.
    spec = _readable_header(folder / f"{MODULE}.lean")
    own = _own_modules(folder, spec) if spec else {}
    return found + [os.path.join(*m.split(".")) + ".lean" for m, there in own.items() if there and m != MODULE]


def obstacle(study, op, facts, rendered):
    """Why a proof cannot be checked again here at the moment, or None.

    ``rendered`` remembers what was found out about each project. Whether the declared
    sources are there is not looked at.
    """
    project = facts["project"]
    folder = _folder(study, project)
    path = folder / f"{MODULE}.lean"
    inputs = study.inputs(op).values()
    files = [study.root / r["path"] for r in inputs if r["path"] and r["path"].endswith(".lean")]
    text = "\n".join(f.read_text() for f in files if f.is_file())
    if not path.is_file():
        return (f"{project}/{MODULE}.lean is missing. Write it again with praxic export"
                if MODULE in _imports(text) else None)
    try:
        if (spec := _header(path)) is None:
            return None
    except Error as exc:
        return str(exc)
    if lost := _lost_modules(folder, spec, facts):
        return f"{project} no longer has the module {', '.join(lost)} that {MODULE}.lean imports"
    if project not in rendered:
        try:
            _render(study, spec, folder)
            rendered[project] = None
        except (Error, OSError) as exc:
            rendered[project] = f"{project}/{MODULE}.lean cannot be written again. {exc}"
    if rendered[project]:
        return rendered[project]
    if "export" in facts:
        was = facts["export"]["names"]
        lost = [alias for alias, source in was.items() if spec["names"].get(alias) != source
                and re.search(rf"\b{re.escape(alias)}(_eq|_holds)?(?![\w'])", text)]
    else:  # checked before exports were recorded
        known = {n for source in spec["names"].values() for n in (source, _split(source)[0])}
        made = {CHECKER, *facts["introduced"], *(r["name"] for r in inputs if study.producer(r["name"])
                                                 and study.producer(r["name"])["kind"] == "lean")}
        lost = [r["name"] for r in inputs if r["name"] not in known | made
                and not (r["path"] or "").endswith(".lean")]
    return (f"{project}/{MODULE}.lean no longer exports {', '.join(lost)} as it did for this proof. "
            "Write it again with praxic export") if lost else None


def _own_modules(folder, spec):
    """Modules of the project that ``Praxic.lean`` imports, also through others. {module: whether it is there}"""
    found, todo = {}, list(spec["imports"])
    while todo:
        if (module := todo.pop()) not in found:
            path = folder / Path(*module.split(".")).with_suffix(".lean")
            found[module] = path.is_file()
            todo += _imports(path.read_text()) if found[module] else ()
    return found


def _lost_modules(folder, spec, facts):
    now = _own_modules(folder, spec)
    own = set(facts.get("export", {}).get("modules", ()))
    if not any((folder / f).exists() for f in ("lakefile.lean", "lakefile.toml")):
        # Without packages, whatever does not come with Lean has to be here.
        own |= {m for m in now if m.partition(".")[0] not in ("Init", "Lean", "Std", "Lake")}
    return sorted(m for m, there in now.items() if m in own and not there)


def packages(study, facts):
    """Lake downloads these, so a study only says which ones."""
    manifest = _folder(study, facts["project"]) / "lake-manifest.json"
    if "imported" in facts or not manifest.is_file():
        return None
    try:
        names = [p["name"] for p in json.loads(manifest.read_bytes())["packages"]]
    except (ValueError, KeyError, TypeError):
        names = ["see lake-manifest.json"]
    return f"Lean packages of {facts['project']}: {', '.join(names)}" if names else None


def _imports(text):
    return re.findall(r"^\s*(?:public\s+)?(?:meta\s+)?import\s+(?:all\s+)?(\S+)", text, re.MULTILINE)


def _call(argv, cwd, environment):
    done = subprocess.run(argv, cwd=cwd, env=environment, capture_output=True, text=True)
    if done.returncode:
        raise Error("Lean did not accept this:\n" + (done.stdout + done.stderr).strip()[-6000:])
    return done.stdout


def _compile(folder, sources, imports, lean):
    """Build and inspect. Returns the declarations of all modules."""
    environment = {**os.environ, "PATH": f"{lean.parent}:{os.environ.get('PATH', '')}"}
    if any((folder / f).exists() for f in ("lakefile.lean", "lakefile.toml")):
        _call(["lake", "build", *sources], folder, environment)
        return json.loads(
            _call(["lake", "env", "lean", "--run", str(_INSPECT), *sources], folder, environment)
        )
    try:
        order = list(TopologicalSorter(imports).static_order())
    except CycleError as exc:
        raise Error(f"Modules import each other: {' -> '.join(exc.args[1])}") from None
    with tempfile.TemporaryDirectory(prefix="praxic-lean-") as scratch:
        environment["LEAN_PATH"] = scratch
        for module in order:
            target = Path(scratch, *module.split(".")).with_suffix(".olean")
            target.parent.mkdir(parents=True, exist_ok=True)
            source = str(sources[module].relative_to(folder))
            _call([str(lean), "-o", str(target), source], folder, environment)
        return json.loads(
            _call([str(lean), "--run", str(_INSPECT), *sources], scratch, environment)
        )


def _direct(name, known):
    """The project's theorems and axioms that a declaration rests on, through definitions."""
    found, seen, todo = {}, {name}, [*known[name]["uses"]]
    while todo:
        used = todo.pop()
        if used in seen or used not in known:
            continue
        seen.add(used)
        row = known[used]
        if row["category"] == "axiom" or (row["category"] == "theorem" and not row["hidden"]):
            found[used] = row
        else:
            todo += row["uses"]
    return found


def check(study, folder, *, proves=None):
    """Compile a Lean project and record every theorem with what it used.

    A theorem whose type is an exported claim proves that claim. ``proves``
    says so for others, as ``{theorem: claim}``. New axioms in your files
    become claims without a producer, so they are assumptions.
    """
    folder, proves = _folder(study, folder), dict(proves or {})
    lean = toolchain()
    generated = folder / f"{MODULE}.lean"
    spec = _header(generated) if generated.exists() else None
    names = {}
    if spec:
        rendered, names = _render(study, spec, folder)
        generated.write_text(rendered)
    sources = _sources(folder)
    texts = {m: p.read_bytes() for m, p in sources.items()}
    imports = {m: {i for i in _imports(t.decode()) if i in sources} for m, t in texts.items()}
    start = time.monotonic()
    known = {r["name"]: r for r in _compile(folder, sources, imports, lean)}
    if any(sources[m].read_bytes() != t for m, t in texts.items()):
        raise Error("A Lean file changed during the check. Try again")
    version = _call([str(lean), "--version"], folder, None).partition(",")[0].strip("(\n ")
    theorems = [
        r for r in known.values()
        if r["category"] == "theorem" and not r["hidden"] and r["module"] != MODULE
    ]
    study.records.refresh(now=True)  # compiling can take long
    before = _recorded(study, _relative(study, folder))
    for theorem, run in before.items():  # keep what an earlier check was told
        if run["facts"]["stated"] and any(t["name"] == theorem for t in theorems):
            proves.setdefault(theorem, run["claim"])
    if unknown := proves.keys() - {t["name"] for t in theorems}:
        raise Error(f"There is no theorem {', '.join(sorted(unknown))}")
    unfinished = [t["name"] for t in theorems if "sorryAx" in t["axioms"]]
    if bad := proves.keys() & set(unfinished):
        raise Error(f"{', '.join(sorted(bad))} still contains sorry")
    theorems = [t for t in theorems if t["name"] not in unfinished]
    facts = {"lean": version, "project": _relative(study, folder),
             "seconds": round(time.monotonic() - start, 3),
             **({"export": {"names": spec["names"], "imports": spec["imports"], "modules": sorted(
                 m for m, there in _own_modules(folder, spec).items() if there)}} if spec else {})}
    def work():
        if spec and _render(study, spec, folder) != (texts[MODULE].decode(), names):
            raise Error("Something that the proofs use changed during the check. Try again")
        record = _Recorder(study, folder, sources, texts, imports, names, known, proves, facts)
        done = {t["name"]: record.theorem(t) for t in _lemmas_first(theorems, known)}
        return done, record.forget(before, done)

    done, gone = study.records.repeat(work, study.edit)
    return {"proved": done, **({"unfinished": unfinished} if unfinished else {}),
            **({"gone": gone} if gone else {})}


def _recorded(study, project):
    """{theorem: its run} for what earlier checks of this project recorded."""
    found = {}
    for op in study.operations("lean"):
        for claim in op["outputs"].values():
            run = study.run_of(claim)
            if run["facts"]["project"] == project:
                found[run["facts"]["theorem"]] = {**run, "operation": op["name"], "claim": claim}
    return found


def _relative(study, path):
    return str(path.relative_to(study.root)) if path.is_relative_to(study.root) else str(path)


def _lemmas_first(theorems, known):
    names = {t["name"] for t in theorems}
    graph = {t: {u for u in _direct(t, known) if u in names} for t in names}
    return [known[n] for n in TopologicalSorter(graph).static_order()]


class _Recorder:
    def __init__(self, study, folder, sources, texts, imports, names, known, proves, facts):
        self.study, self.folder, self.facts = study, folder, facts
        self.sources, self.texts, self.imports = sources, texts, imports
        self.names, self.known, self.proves = names, known, proves
        self.claims = {}  # theorem or axiom -> name of its claim
        self.files = {}  # module -> name of its data
        if study._find(CHECKER) is None:
            study.claim(CHECKER, "Lean accepts only valid proofs, and reports every axiom they use")

    def _file(self, module):
        if module not in self.files:
            path = _relative(self.study, self.sources[module])
            old = next((n for n, r in self.study.records.data.items() if r["path"] == path), None)
            self.files[module] = old or self.study.file(path.replace(" ", "_"), path)
        return self.files[module]

    def _modules(self, module):
        found, todo = set(), [module]
        while todo:
            if (m := todo.pop()) not in found:
                found.add(m)
                todo += self.imports[m]
        return sorted(found - {MODULE})

    def _source(self, name):
        """The data behind an axiom or a lemma, or None if it is only a definition."""
        row = self.known[name]
        if row["module"] == MODULE:
            alias = name.removeprefix(f"{MODULE}.")
            for ending in ("_eq", "_holds"):
                if alias.endswith(ending) and (source := self.names.get(alias.removesuffix(ending))):
                    return source
            return None
        if name not in self.claims:  # an axiom the author added
            old = self.study._find(name)
            if old and self.study.producer(name):
                raise Error(f"{name} was a proved theorem and is now an axiom. Remove its claim first")
            self.claims[name] = self.study.claim(name, self._statement(row))
        return self.claims[name]

    def _target(self, theorem):
        """The claim a theorem proves, and whether a person wrote it."""
        name = theorem["name"]
        if name in self.proves:
            return self.proves[name], True
        goal = theorem["goal"]
        if goal and goal.startswith(f"{MODULE}."):
            source = self.names.get(goal.removeprefix(f"{MODULE}."))
            if source and self.study.data(source)["kind"] == "claim":
                return source, True
        return self.study.claim(name, self._statement(theorem)), False

    def _statement(self, declaration, row=None):
        """What a theorem or axiom says, including arguments Lean normally hides.

        For a claim written by a person, this is the assumption about its meaning.
        Follow definitions from the type alone. A proof can use other claims too.
        """
        todo, seen, quoted = list(declaration["typeUses"]), set(), {}
        while todo:
            name = todo.pop()
            if name in seen or name not in self.known or self.known[name]["category"] != "definition":
                continue
            seen.add(name)
            todo += self.known[name]["uses"]
            if name.startswith(f"{MODULE}.") and (key := self.names.get(name.removeprefix(f"{MODULE}."))):
                source = self.study.data(key)
                if source["kind"] == "claim" and source["lean"]:
                    quoted[name] = source
        statement = declaration["type"]
        lines = [statement]
        if row:
            lines = [f"The Lean theorem {declaration['name']} : {statement} says what is meant by "
                     f"{row['name']!r}: {self.study.contents(row)}"]
            if row["lean"] and row["name"] not in {source["name"] for source in quoted.values()}:
                lines.append(f"The Lean statement of {row['name']!r} is {row['lean']}")
        if declaration["explicit"] != statement:
            lines.append(f"With all arguments shown: {declaration['explicit']}")
        lines += [f"In it, {name} stands for {source['lean']}" for name, source in sorted(quoted.items())]
        return "\n".join(lines)

    def theorem(self, theorem):
        study, name = self.study, theorem["name"]
        claim, stated = self._target(theorem)
        row = study.data(claim)
        if row["kind"] != "claim":
            raise Error(f"{claim!r} is a {row['kind']}, not a claim")
        self.claims[name] = claim
        inputs = {self._file(m): self._file(m) for m in self._modules(theorem["module"])}
        files = list(inputs)
        for used in sorted(_direct(name, self.known)):
            if source := self._source(used):
                inputs[source] = source
        for used in theorem["axioms"]:
            # For example the trust in compiled code that native_decide adds.
            if used not in self.known and used not in STANDARD:
                inputs[used] = study.claim(used, f"The Lean axiom {used}")
        if stated:
            meaning = f"meaning:{claim}"
            study.claim(meaning, self._statement(theorem, row), about="")
            inputs[meaning] = meaning
        maker = study.producer(claim)
        same = study.records.ops.get(f"lean:{name}")
        for old in filter(None, (maker, same)):
            if old["kind"] == "lean":
                target = next(iter(old["outputs"].values()), None)
                other = target and study.run_of(target)["facts"]["project"]
                if other and other != self.facts["project"]:
                    raise Error(f"{name!r} or {claim!r} is already proved in {other}. Rename one")
        if maker and maker["name"] != f"lean:{name}":
            # A proof replaces a judgment, or the theorem was renamed.
            study._drop_op(maker["name"])
        op = study._connect(f"lean:{name}", "lean", inputs, {"claim": claim})
        for port in files:
            study._write(1, port, CHECKER, {}, None, f"lean:{name}", None)
        study._require_acyclic([claim])
        used = {}
        for port, source in study.inputs(op).items():
            used[port] = study._keep(source)
        for module in self._modules(theorem["module"]):
            used[self._file(module)] = study.blobs.put(self.texts[module])
        introduced = [
            i for i in inputs if i == f"meaning:{claim}" or i in self.known or i in theorem["axioms"]
        ]
        facts = {**self.facts, "stated": stated, "introduced": introduced, "theorem": name, "statement": theorem["type"],
                 "standard_axioms": sorted(STANDARD & set(theorem["axioms"])),
                 "judged": study.judged(claim, study.inputs(op))}
        run = study.record("lean", used, {"claim": study._keep(study.data(claim))}, facts)
        study.bind(claim, run)
        return {"claim": claim, "uses": [i for i in inputs if i not in files]}

    def forget(self, before, done):
        """Theorems that left the project support nothing. Drop what only served them."""
        study, gone = self.study, sorted(before.keys() - done.keys())
        for name in gone:
            if before[name]["operation"] in study.records.ops:
                study._drop_op(before[name]["operation"])
        aside = {n for run in before.values() for n in run["facts"]["introduced"]}
        aside |= {run["claim"] for run in before.values() if not run["facts"]["stated"]}
        records = study.records
        reasons = {rule["claim"] for rule in records.rules.values()}
        for name in aside:
            row = study._find(name)
            if row and row["kind"] == "claim" and not (
                    records.users.get(name) or name in records.makers or name in reasons):
                records.drop_data(name)
        return gone
