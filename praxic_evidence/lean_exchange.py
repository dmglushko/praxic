"""Generate ordinary modules from immutable Praxic objects, and recognize them on return."""

import os
import re
import tempfile
from pathlib import Path

from . import lean_project, science_lean
from .json_codec import integer_text
from .records import nonempty, require, typed
from .store import SCHEMA, Error, canonical, digest, parse

_MARK = b"-- Praxic export "
_TERM = b"-- Praxic proposition "
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_']*")
# Version 2 adds proposition-only targets, ordered groups and restated lemmas.
# Exports recorded without a version keep their original rendering byte for byte.
VERSION = 2
_INTERNAL = re.compile(r"(?:object|readout|quantity|checked|target)_[0-9a-f]{64}")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_'!?.]*")
_EXACT = re.compile(rf"(?<![A-Za-z0-9_'.]){science_lean._SYMBOL.pattern}(?![A-Za-z0-9_'!?])")
_KEYWORDS = frozenset(
    [
        "at",
        "by",
        "do",
        "else",
        "end",
        "fun",
        "from",
        "have",
        "if",
        "in",
        "let",
        "match",
        "mut",
        "namespace",
        "open",
        "section",
        "show",
        "then",
        "theorem",
        "lemma",
        "def",
        "abbrev",
        "axiom",
        "example",
        "instance",
        "opaque",
        "structure",
        "class",
        "inductive",
        "where",
        "with",
        "variable",
        "universe",
        "import",
        "export",
        "private",
        "protected",
        "public",
        "noncomputable",
        "partial",
        "unsafe",
        "calc",
        "deriving",
        "extends",
        "mutual",
        "termination_by",
        "decreasing_by",
        "Type",
        "Prop",
        "Sort",
        "forall",
        "exists",
        "module",
        "meta",
        "macro",
        "syntax",
        "notation",
        "infix",
        "infixl",
        "infixr",
        "prefix",
        "postfix",
        "attribute",
        "set_option",
        "PraxicData",
    ]
)
_CORE = """module
public section
namespace PraxicData
opaque readout : Nat → Int
opaque quantity : Nat → Int
opaque fact : Nat → Prop
end PraxicData
""".encode()


def _include(files, path, data):
    require(files.setdefault(path, data) == data, f"Two versions of {path} in the same project")


def _text(row):
    """Lean syntax of a proposition. Lean reads ASCII != as Boolean inequality."""
    text = row["proposition"]
    # Leave every other proposition byte for byte, so recorded projects still match.
    return text if row.get("language") == "lean" else text.replace("!=", "≠")


def _term(row):
    """Elaborate the target separately so an alias in another file cannot change its meaning."""
    require(
        row["kind"] in {"science_statement", "science_assumption"} and "declaration" not in row,
        "Use a Praxic proposition for the target",
    )
    key = row["id"]
    module = f"PraxicTerm_{key}"
    lines = [
        "module",
        "public import PraxicData",
        "public section",
        "@[expose] section",
        "set_option autoImplicit false",
        f"namespace {module}",
    ]
    bindings = {}
    for kind, rid in sorted(set(science_lean._SYMBOL.findall(row["proposition"]))):
        symbol = f"{kind}_{rid}"
        lines.append(f"abbrev {symbol} := PraxicData.{kind} {int(rid, 16)}")
        if kind != "fact":
            bindings[f"{module}.{symbol}"] = {"object": rid, "role": kind}
    lines.extend([f"def claim : Prop := ({_text(row)})", f"end {module}", ""])
    role = "hypothesis" if row["kind"] == "science_statement" else "assumption_type"
    bindings[f"{module}.claim"] = {"object": key, "role": role}
    source = _TERM + key.encode() + b"\n" + "\n".join(lines).encode()
    return module, source, bindings


def add_target(files, row):
    module, data, _ = _term(row)
    _include(files, module + ".lean", data)
    _include(files, "PraxicData.lean", _CORE)
    return module


def _objects(item):
    """A group binding names its ordered members. Every other binding names one object."""
    return item["objects"] if "objects" in item else [item["object"]]


def _restate(text, symbols, reserved):
    """Spell a raw proposition with the export's aliases, or None if a name could be captured."""
    if len(_EXACT.findall(text)) != len(science_lean._SYMBOL.findall(text)):
        return None
    for word in _WORD.findall(science_lean._SYMBOL.sub(" ", text)):
        if word in reserved or word.split(".")[0] in reserved:
            return None

    def name(match):
        kind, key = match.groups()
        return symbols.get((kind, key)) or f"(_root_.PraxicData.{kind} {int(key, 16)})"

    return science_lean._SYMBOL.sub(name, text)


def local_names(view, project):
    """Resolve declarations and their own scientific objects within this project version."""
    declarations, names = {}, {}
    for row in view.related("lean_declaration", project["id"]):
        require(
            row["project"] == project["id"] and nonempty(row.get("name")),
            "Invalid Lean declaration name or project",
            "corrupt",
        )
        name = row["name"]
        require(name not in declarations, "Conflicting Lean declaration records", "corrupt")
        declarations[name] = row
        names[row["id"]] = name
    objects = dict(project["targets"])
    for kind in ("science_statement", "science_assumption"):
        for row in view.related_many(kind, names):
            require(
                row.get("declaration") in names,
                "Invalid Lean object declaration",
                "corrupt",
            )
            known = objects.setdefault(names[row["declaration"]], row["id"])
            require(known == row["id"], "Conflicting Lean object mappings", "corrupt")
    return declarations, objects


def _module(view, spec, origins=None):
    """Render from pinned IDs, independently of subsequent withdrawals and new proofs."""
    module = spec["module"]
    require(_NAME.fullmatch(module) and module != "PraxicData", "Use a simple Lean module name")
    files, bindings, imports, lines = {}, {}, set(), []
    emitted = {}
    carried = set()
    modern = True
    current = spec.get("version") == VERSION

    def link(name, key, role):
        bindings[f"{module}.{name}"] = {"object": key, "role": role}

    def symbol(kind, key):
        name = f"{kind}_{key}"
        if name not in emitted:
            imports.add("PraxicData")
            lines.append(f"abbrev {name} := PraxicData.{kind} {int(key, 16)}")
            emitted[name] = name
            typed(view, key, "result")
            link(name, key, kind)
        return name

    def proposition(row):
        # Even a plain proposition like False can be shadowed by a local alias.
        original = add_target(files, row)
        imports.add(original)
        return f"_root_.{original}.claim"

    def original(declaration):
        nonlocal modern
        decl = typed(view, declaration, "lean_declaration")
        project = typed(view, decl["project"], "lean_project")
        require(not decl["info"]["private"], "Choose a public declaration for export")
        modern = modern and decl["info"]["module_system"]
        if project["id"] not in carried:
            carried.add(project["id"])
            for path, blob in project["files"].items():
                source = path.endswith(".lean") and path != "lakefile.lean"
                if source or path.startswith(".lake/"):
                    _include(files, path, view.blob(blob))
                    if origins is not None:
                        origins.setdefault(path, project["id"])
            # Carry the identities of the previous project's premises too.
            _, original_objects = local_names(view, project)
            for name, key in original_objects.items():
                item = {"object": key, "role": "previous"}
                require(
                    bindings.setdefault(name, item) == item, "Conflicting previous declarations"
                )
        imports.add(decl["info"]["module"])
        return "_root_." + decl["name"]

    def emit(key):
        if key in emitted:
            return emitted[key]
        row = view.get(key)
        name = "object_" + key
        kind = row["kind"]
        if kind == "result":
            readout = symbol("readout", key)
            symbol("quantity", key)
            lines.append(f"axiom {name} : {readout} = ({integer_text(row['value'])} : Int)")
            role = "equality"
        elif kind == "science_assumption":
            if "declaration" in row:
                lines.append(f"abbrev {name} := @{original(row['declaration'])}")
            else:
                lines.append(f"axiom {name} : ({proposition(row)})")
            role = "assumption"
        elif kind == "science_statement":
            if key not in spec["proofs"]:
                # Extract only the type of an unfinished theorem. A later
                # proof need never mention the original proof or its holes.
                prop = (
                    f"type_of% (@{original(row['declaration'])})"
                    if "declaration" in row
                    else proposition(row)
                )
                lines.append(f"def {name} : Prop := ({prop})")
                role = "hypothesis"
            else:
                proof = view.get(spec["proofs"][key])
                require(
                    proof["kind"] == "lean_proof"
                    and any(
                        j["target"] == key and j.get("proof") == proof["id"]
                        for j in view.related("science_justification", key)
                    ),
                    "Wrong conclusion in imported proof",
                )
                lines.append(f"abbrev {name} := @{original(proof['declaration'])}")
                role = "conclusion"
        else:
            raise Error("invalid_record", "Export an integer Result, Assumption or statement")
        emitted[key] = name
        link(name, key, role)
        return name

    for key in spec["names"].values():
        emit(key)
    for alias, key in spec["names"].items():
        require(_NAME.fullmatch(alias), f"Invalid Lean alias {alias!r}")
        name = emitted[key]
        role = bindings[f"{module}.{name}"]["role"]
        if role == "equality":
            for suffix, kind in (("", "readout"), ("_quantity", "quantity")):
                lines.append(f"abbrev {alias}{suffix} := {kind}_{key}")
                link(alias + suffix, key, kind)
            value = view.get(key)["value"]
            lines.append(f"theorem {alias}_eq : {alias} = ({integer_text(value)} : Int) := {name}")
            alias += "_eq"
        else:
            lines.append(f"abbrev {alias} := @{name}")
        link(alias, key, role)
    if current:
        _additions(view, spec, module, lines, bindings, imports, link, original, proposition)
    if "PraxicData" in imports:
        _include(files, "PraxicData.lean", _CORE)
    header = [f"import {m}" for m in sorted(imports)]
    # Lean's module system cannot publicly import an older-style file.
    if modern:
        header = ["module", *("public " + s for s in header), "public section", "@[expose] section"]
    content = "\n".join(
        [
            *header,
            "set_option autoImplicit false",
            "",
            f"namespace {module}",
            *lines,
            f"end {module}",
            "",
        ]
    )
    require(
        module + ".lean" not in files,
        f"An earlier project in this export already has a module {module}. Choose another name",
    )
    _include(files, module + ".lean", _MARK + spec["id"].encode() + b"\n" + content.encode())
    return files, bindings


def _additions(view, spec, module, lines, bindings, imports, link, original, proposition):
    """Version 2: proposition-only targets, ordered groups and lemmas spelled with aliases."""
    names, targets, groups = spec["names"], spec["targets"], spec["groups"]
    for key in dict.fromkeys(targets.values()):
        row = view.get(key)
        require(row["kind"] == "science_statement", "Export a statement as a target")
        # Only the proposition. Neither an earlier proof nor an assertion of it.
        prop = (
            f"type_of% (@{original(row['declaration'])})"
            if "declaration" in row
            else proposition(row)
        )
        lines.append(f"def target_{key} : Prop := ({prop})")
        link(f"target_{key}", key, "hypothesis")
    for alias, key in targets.items():
        lines.append(f"abbrev {alias} := @target_{key}")
        link(alias, key, "hypothesis")
        lines.append(f"def {alias}_neg : Prop := _root_.Not target_{key}")
        link(alias + "_neg", key, "negation")
    for group, members in groups.items():
        triples = isinstance(members[0], list)
        flat = [a for m in members for a in m] if triples else list(members)
        keys = [names[a] for a in flat]
        values = [view.get(k)["value"] for k in keys]
        require(all(type(v) is int for v in values), "Group members must be integer Results")
        if triples:
            kind = "List (Int × Int × Int)"
            terms = ", ".join("(" + ", ".join(m) + ")" for m in members)
            literal = ", ".join(
                "(" + ", ".join(integer_text(v) for v in values[i : i + 3]) + ")"
                for i in range(0, len(values), 3)
            )
        else:
            kind = "List Int"
            terms = ", ".join(members)
            literal = ", ".join(integer_text(v) for v in values)
        rewrites = ", ".join(dict.fromkeys(a + "_eq" for a in flat))
        # Derived from the scalar equalities by rewriting. No list axiom is added.
        # Unfold by definitional equality, so Lean adds no equation lemma to this module.
        lines.append(f"def {group} : {kind} := [{terms}]")
        lines.append(
            f"theorem {group}_eq : {group} = ([{literal}] : {kind}) := by\n"
            f"  show ([{terms}] : {kind}) = _\n"
            f"  simp only [{rewrites}]"
        )
        item = {"objects": keys, "role": "group", "shape": "triples" if triples else "list"}
        bindings[f"{module}.{group}"] = item
        bindings[f"{module}.{group}_eq"] = {**item, "role": "group_equality"}
    symbols = {}
    for alias, key in names.items():
        if view.get(key)["kind"] == "result":
            symbols.setdefault(("readout", key), alias)
            symbols.setdefault(("quantity", key), alias + "_quantity")
    prefix = module + "."
    reserved = {n[len(prefix) :] for n in bindings if n.startswith(prefix)}
    reserved.update(a + "_spec" for a in [*names, *targets])
    for alias, key in [*names.items(), *targets.items()]:
        row = view.get(key)
        role = bindings[prefix + alias]["role"]
        if "declaration" in row or role not in {"assumption", "hypothesis"}:
            continue
        text = _restate(_text(row), symbols, reserved)
        if text is None:
            continue
        imports.add("PraxicData")
        if role == "assumption":
            lines.append(f"theorem {alias}_spec : ({text}) := {alias}")
            link(alias + "_spec", key, "assumption")
        else:
            lines.append(f"theorem {alias}_spec : {alias} ↔ ({text}) := Iff.rfl")
            link(alias + "_spec", key, "unfolding")


def _declared(view, names, targets, groups):
    """Short names the generated module declares in its namespace, to refuse collisions."""
    seen = []
    for alias, key in names.items():
        seen.append(alias)
        kind = view.get(key)["kind"]
        if kind == "result":
            seen.extend([alias + "_quantity", alias + "_eq"])
        else:
            seen.append(alias + "_spec")
    for alias in targets:
        seen.extend([alias, alias + "_spec", alias + "_neg"])
    for group in groups:
        seen.extend([group, group + "_eq"])
    return seen


def _write(root, files, created):
    """Create each new file whole, never replacing one that appeared meanwhile.

    Appends every directory and file this call creates to ``created``, in order.
    """
    for name, data in files.items():
        path = root / name
        if path.exists():
            # Checked before writing, but another writer may have added it since.
            require(path.is_file() and path.read_bytes() == data, f"Will not overwrite {path}")
            continue
        missing = []
        for parent in path.parents:
            if parent.exists():
                break
            missing.append(parent)
        for parent in reversed(missing):
            try:
                parent.mkdir()
            except FileExistsError:
                continue
            created.append((parent, parent.lstat(), None))
        fd, temp = tempfile.mkstemp(prefix=".praxic-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
            try:
                identity = os.lstat(temp)
                os.link(temp, path)
                created.append((path, identity, data))
            except FileExistsError:
                require(path.read_bytes() == data, f"Will not overwrite {path}")
            except OSError:
                # Some file systems cannot link. Exclusive creation still never replaces.
                with path.open("xb") as stream:
                    created.append((path, os.fstat(stream.fileno()), data))
                    stream.write(data)
        finally:
            os.unlink(temp)


def _undo(created):
    """Remove what a refused export created. Leave anything another writer added."""
    for path, identity, data in reversed(created):
        try:
            if not os.path.samestat(identity, path.lstat()):
                continue
            if data is None:
                path.rmdir()
            elif path.read_bytes() == data:
                path.unlink()
        except OSError:
            pass


def _record_id(kind, study, fields, parents):
    """The ID ``Store.add`` gives this record, computed without publishing it."""
    record = {**fields, "schema": SCHEMA, "kind": kind, "study": study}
    record["parents"] = sorted(set(parents))
    return digest(canonical(record))


def _groups(groups, names):
    require(isinstance(groups, dict), "Map group names to lists of aliases")
    result = {}
    for group, members in groups.items():
        require(
            isinstance(members, (list, tuple)) and len(members) > 0,
            f"Group {group} needs an ordered list of members",
        )
        triples = all(isinstance(m, (list, tuple)) for m in members)
        require(
            triples or all(isinstance(m, str) for m in members),
            f"Group {group} must list aliases or triples of aliases",
        )
        if triples:
            require(
                all(len(m) == 3 and all(isinstance(a, str) for a in m) for m in members),
                f"Each member of group {group} needs exactly three aliases",
            )
            members = [list(m) for m in members]
        flat = [a for m in members for a in m] if triples else list(members)
        for alias in flat:
            require(alias in names, f"Group {group} uses {alias!r}, which is not an exported name")
        result[group] = list(members)
    return result


def export(graph, review, directory, names, module, *, targets=None, groups=None):
    """Write reusable source files. Refuse to overwrite any existing, different file."""
    names = {} if names is None else names
    targets = {} if targets is None else targets
    groups = {} if groups is None else groups
    require(
        isinstance(names, dict) and isinstance(targets, dict) and (names or targets),
        "Supply Lean names and their object IDs",
    )
    require(_NAME.fullmatch(module) and module != "PraxicData", "Use a simple Lean module name")
    require(all(_NAME.fullmatch(n) for n in names), "Supply simple Lean names")
    require(
        all(isinstance(n, str) and _NAME.fullmatch(n) for n in [*targets, *groups])
        and all(isinstance(k, str) for k in [*names.values(), *targets.values()]),
        "Supply simple Lean names and object IDs",
    )
    groups = _groups(groups, names)
    aliases = [*names, *targets, *groups]
    require(
        not any(n in _KEYWORDS or _INTERNAL.fullmatch(n) for n in aliases),
        "Choose names that are not Lean keywords or generated names",
    )
    review.view.require_complete()
    proofs, visited = {}, set()

    def select(key):
        if key in visited:
            return
        visited.add(key)
        state = review.status(key)
        require(
            state["kind"] in {"science_statement", "science_assumption", "result"},
            "Export an integer Result, Assumption or statement",
        )
        if state["role"] == "Conclusion":
            require(state["supports"], "Cannot export an unsupported conclusion")
            proofs[key] = next(p for p in state["proofs"] if p["current"])["id"]
        else:
            require(
                state["status"] in {"available", "unchecked", "proposed", "unresolved", "accepted"},
                "Cannot export unavailable evidence",
            )

    for key in names.values():
        select(key)
    for key in targets.values():
        # A target exports the proposition alone, so its support state is irrelevant.
        # A withdrawn statement can never regain support. Target its replacement.
        state = review.status(key)
        require(state["kind"] == "science_statement", "Export only a statement as a target")
        require(
            state["status"] not in {"retracted", "superseded"},
            "Cannot export a withdrawn statement as a target",
        )
        require("issue" not in state, f"Statement {key} failed inspection: {state.get('issue')}")
        visited.add(key)
    for group, members in groups.items():
        flat = [a for m in members for a in m] if isinstance(members[0], list) else members
        for alias in flat:
            row = review.view.get(names[alias])
            require(
                row["kind"] == "result" and type(row.get("value")) is int,
                f"Group {group} member {alias} must be an integer Result",
            )
    declared = _declared(review.view, names, targets, groups)
    require(len(declared) == len(set(declared)), "Two exported names would collide in Lean")
    require(
        len({canonical(review.view.get(key)["scope"]) for key in visited}) == 1,
        "Incompatible scientific scopes",
        "scope_mismatch",
    )
    fields = {
        "names": names,
        "module": module,
        "proofs": proofs,
        "version": VERSION,
        "targets": targets,
        "groups": groups,
    }
    parents = [*visited, *proofs.values()]
    # Render, validate and write before publishing, so a refused export leaves the
    # record inventory and its snapshot unchanged. The generated module names the
    # export's ID, so compute it from the same content Store.add will hash.
    spec = {
        **parse(canonical(fields)),
        "id": _record_id("lean_export", graph.study, fields, parents),
    }
    origins = {}
    files, bindings = _module(review.view, spec, origins)
    lean_project.modules(files)
    root = Path(directory).resolve()
    require(not root.exists() or root.is_dir(), f"Will not overwrite {root}")
    for name, data in files.items():
        path = root / name
        require(
            path.resolve() == path
            and all(not p.exists() or p.is_dir() for p in path.parents)
            and (not path.exists() or path.is_file() and path.read_bytes() == data),
            f"Will not overwrite {path}",
        )
    created = []
    try:
        _write(root, files, created)
        recorded = graph.store.add("lean_export", graph.study, fields, parents=parents)
        require(recorded["id"] == spec["id"], "The export record changed while it was written")
    except BaseException:
        _undo(created)
        raise
    return {
        "id": spec["id"],
        "module": module,
        "files": sorted(files),
        "bindings": bindings,
        "carried": {path: origins[path] for path in sorted(origins)},
    }


def infer_scope(view, files):
    for data in files.values():
        if data.startswith(_MARK):
            key = data.split(b"\n", 1)[0][len(_MARK) :].decode()
            spec = typed(view, key, "lean_export")
            keys = [*spec["names"].values(), *spec.get("targets", {}).values()]
            return view.get(keys[0])["scope"]


def _mismatch(message, code, **details):
    failure = Error(code, message)
    failure.diagnostics = {
        "stage": "recognize",
        "outcome": code.removeprefix("lean_"),
        "verdict_on_target": "none",
        "messages": [],
        **details,
    }
    return failure


def recognize(view, files, scope):
    """A name, a matching numeral or even an export comment alone is insufficient."""
    bindings, exports = {}, []
    for path, data in files.items():
        if data.startswith(_TERM):
            key = data.split(b"\n", 1)[0][len(_TERM) :].decode()
            name, content, mapped = _term(view.get(key))
            if not (
                path == name + ".lean" and content == data and files.get("PraxicData.lean") == _CORE
            ):
                raise _mismatch(
                    "The exported proposition changed",
                    "lean_binding_mismatch",
                    file=path,
                    proposition=key,
                )
        elif data.startswith(_MARK):
            key = data.split(b"\n", 1)[0][len(_MARK) :].decode()
            spec = typed(view, key, "lean_export")
            expected, mapped = _module(view, spec)
            changed = sorted(n for n, content in expected.items() if files.get(n) != content)
            if path != spec["module"] + ".lean" or changed:
                raise _mismatch(
                    f"Generated Lean sources differ from export {key}",
                    "lean_binding_mismatch",
                    file=path,
                    export=key,
                    changed=changed,
                )
            exports.append(key)
        else:
            continue
        for name, item in mapped.items():
            for obj in _objects(item):
                if canonical(view.get(obj)["scope"]) != canonical(scope):
                    raise _mismatch(
                        "Incompatible scientific scopes",
                        "scope_mismatch",
                        file=path,
                        binding=name,
                        object=obj,
                    )
            require(bindings.setdefault(name, item) == item, "Ambiguous Lean binding")
    return sorted(exports), bindings
