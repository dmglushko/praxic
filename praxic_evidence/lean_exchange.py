"""Generate ordinary modules from immutable Praxic objects, and recognize them on return."""

import re
from pathlib import Path

from . import lean_project, science_lean
from .records import require, typed
from .store import Error, canonical

_MARK = b"-- Praxic export "
_TERM = b"-- Praxic proposition "
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_']*")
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
    lines.extend([f"def claim : Prop := ({row['proposition']})", f"end {module}", ""])
    role = "hypothesis" if row["kind"] == "science_statement" else "assumption_type"
    bindings[f"{module}.claim"] = {"object": key, "role": role}
    source = _TERM + key.encode() + b"\n" + "\n".join(lines).encode()
    return module, source, bindings


def add_target(files, row):
    module, data, _ = _term(row)
    _include(files, module + ".lean", data)
    _include(files, "PraxicData.lean", _CORE)
    return module


def _module(view, spec):
    """Render from pinned IDs, independently of subsequent withdrawals and new proofs."""
    module = spec["module"]
    require(_NAME.fullmatch(module) and module != "PraxicData", "Use a simple Lean module name")
    files, bindings, imports, lines = {}, {}, set(), []
    emitted = {}
    modern = True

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
        for path, blob in project["files"].items():
            if (path.endswith(".lean") and path != "lakefile.lean") or path.startswith(".lake/"):
                _include(files, path, view.blob(blob))
        # A previous proof travels with its original modules. Reuse its premises'
        # identities too, even if a later author refers to those names directly.
        original_objects = dict(project["targets"])
        for kind in ("science_statement", "science_assumption"):
            for row in view.by_kind[kind]:
                source = view.records.get(row.get("declaration"))
                if source and source["project"] == project["id"]:
                    original_objects[source["name"]] = row["id"]
        for name, key in original_objects.items():
            item = {"object": key, "role": "previous"}
            require(bindings.setdefault(name, item) == item, "Conflicting previous declarations")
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
            lines.append(f"axiom {name} : {readout} = ({row['value']} : Int)")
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
                if proof["kind"] == "lean_proof":
                    require(
                        any(
                            j["target"] == key and j.get("proof") == proof["id"]
                            for j in view.by_kind["science_justification"]
                        ),
                        "Wrong conclusion in imported proof",
                    )
                    lines.append(f"abbrev {name} := @{original(proof['declaration'])}")
                else:
                    # Reuse the checked conditional proof, specialized to these exact
                    # readouts, quantities, facts and premises. Never assert its conclusion.
                    binding = typed(view, proof["binding"], "science_binding")
                    require(binding["target"] == key, "Wrong conclusion in saved proof")
                    args = " ".join(emit(parent) for parent in binding["using"])
                    imports.add("PraxicData")
                    checked = f"checked_{key}"
                    source = view.blob(proof["solution"]).decode()
                    lines.append(source.replace("theorem calibrate ", f"theorem {checked} ", 1))
                    link(checked, key, "conditional")
                    lines.append(
                        f"theorem {name} : ({proposition(row)}) :=\n"
                        f"  ({checked} PraxicData.readout PraxicData.quantity PraxicData.fact).2 {args}"
                    )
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
            lines.append(f"theorem {alias}_eq : {alias} = ({value} : Int) := {name}")
            alias += "_eq"
        else:
            lines.append(f"abbrev {alias} := @{name}")
        link(alias, key, role)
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
    _include(files, module + ".lean", _MARK + spec["id"].encode() + b"\n" + content.encode())
    return files, bindings


def export(graph, review, directory, names, module):
    """Write reusable source files. Refuse to overwrite any existing, different file."""
    require(isinstance(names, dict) and names, "Supply Lean names and their object IDs")
    require(_NAME.fullmatch(module) and module != "PraxicData", "Use a simple Lean module name")
    require(all(_NAME.fullmatch(n) for n in names), "Supply simple Lean names")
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
            proof = next(p for p in state["proofs"] if p["current"])
            proofs[key] = proof["id"]
            if "declaration" not in proof:
                for parent in proof["using"]:
                    select(parent)
        else:
            require(
                state["status"] in {"available", "unchecked", "proposed", "unresolved", "accepted"},
                "Cannot export unavailable evidence",
            )

    for key in names.values():
        select(key)
    require(
        len({canonical(review.view.get(key)["scope"]) for key in visited}) == 1,
        "Incompatible scientific scopes",
        "scope_mismatch",
    )
    fields = {"names": names, "module": module, "proofs": proofs}
    spec = graph.store.add("lean_export", graph.study, fields, parents=[*visited, *proofs.values()])
    files, bindings = _module(review.view, spec)
    lean_project.modules(files)
    root = Path(directory).resolve()
    for name, data in files.items():
        path = root / name
        require(
            path.resolve() == path
            and (not path.exists() or path.is_file() and path.read_bytes() == data),
            f"Will not overwrite {path}",
        )
    for name, data in files.items():
        path = root / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
    return {"id": spec["id"], "module": module, "files": sorted(files), "bindings": bindings}


def infer_scope(view, files):
    for data in files.values():
        if data.startswith(_MARK):
            key = data.split(b"\n", 1)[0][len(_MARK) :].decode()
            spec = typed(view, key, "lean_export")
            return view.get(next(iter(spec["names"].values())))["scope"]


def recognize(view, files, scope):
    """A name, a matching numeral or even an export comment alone is insufficient."""
    bindings, exports = {}, []
    for path, data in files.items():
        if data.startswith(_TERM):
            key = data.split(b"\n", 1)[0][len(_TERM) :].decode()
            name, content, mapped = _term(view.get(key))
            require(
                path == name + ".lean"
                and content == data
                and files.get("PraxicData.lean") == _CORE,
                "The exported proposition changed",
                "lean_binding_mismatch",
            )
        elif data.startswith(_MARK):
            key = data.split(b"\n", 1)[0][len(_MARK) :].decode()
            spec = typed(view, key, "lean_export")
            expected, mapped = _module(view, spec)
            require(
                path == spec["module"] + ".lean"
                and all(files.get(name) == content for name, content in expected.items()),
                f"Generated Lean sources differ from export {key}",
                "lean_binding_mismatch",
            )
            exports.append(key)
        else:
            continue
        for name, item in mapped.items():
            require(
                canonical(view.get(item["object"])["scope"]) == canonical(scope),
                "Incompatible scientific scopes",
                "scope_mismatch",
            )
            require(bindings.setdefault(name, item) == item, "Ambiguous Lean binding")
    return sorted(exports), bindings
