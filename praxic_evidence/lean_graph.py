"""One record per Lean declaration, with scientific links only for actual uses."""

from collections import defaultdict

from . import comparator, lean_exchange, lean_project
from .records import nonempty, require, typed
from .store import Error, canonical, digest

PROJECT = "lean_project"
DECLARATION = "lean_declaration"
PROOF = "lean_proof"
AGREEMENT = "lean_agreement"
JUSTIFICATION = "science_justification"
ATTEMPT = "lean_attempt"
# Outcomes of a proof attempt that reached Lean or target matching. A toolchain
# problem is operational and leaves no history.
ATTEMPT_CODES = {"lean_import", "lean_timeout", "lean_target_mismatch"}
# Bindings that name a proposition, a helper or a group rather than one object.
# Dependency walks pass through them to whatever they actually use.
_THROUGH = {
    "negation",
    "hypothesis",
    "assumption_type",
    "conditional",
    "unfolding",
    "group",
    "group_equality",
}
_READING = {"readout", "quantity", "equality"}
FOUNDATIONS = {
    "propext": "Init.Core",
    "Classical.choice": "Init.Prelude",
    "Quot.sound": "Init.Prelude",
}


def _foundation(name, info):
    # A project with `prelude` can introduce its own axiom named propext.
    return "file" not in info and FOUNDATIONS.get(name) == info["module"]


def _goals(bindings):
    return sorted(
        n
        for n, b in bindings.items()
        if b["role"] in {"negation", "hypothesis", "conclusion", "assumption", "assumption_type"}
    )


def _matches(info, bindings):
    return {
        bindings[n]["object"]
        for n in info["matches"]
        if bindings[n]["role"] in {"hypothesis", "conclusion"}
    }


def negations(info, bindings):
    """Only kernel matches against generated negative goals count as exact negations."""
    return sorted(
        {
            bindings[n]["object"]
            for n in info.get("matches", ())
            if bindings[n]["role"] == "negation"
        }
    )


def _targets(report, bindings, requested):
    """Only a kernel type comparison can associate an existing scientific proposition."""
    targets = dict(requested)
    for name, info in report.items():
        direct = bindings.get(info.get("type_constant"))
        if (
            info["category"] == "theorem"
            and name not in bindings
            and direct
            and direct["role"] == "hypothesis"
        ):
            targets.setdefault(name, direct["object"])
    for name, target in targets.items():
        info = report.get(name, {})
        roles = (
            {"hypothesis", "conclusion"}
            if info.get("category") == "theorem"
            else {"assumption", "assumption_type"}
        )
        if not (
            name not in bindings
            and info.get("file")
            and info["category"] in {"theorem", "axiom"}
            and any(
                bindings[n]["object"] == target and bindings[n]["role"] in roles
                for n in info["matches"]
            )
        ):
            failure = Error(
                "lean_target_mismatch",
                f"{name} does not establish the exported proposition {target}",
            )
            failure.diagnostics = {
                "stage": "target",
                "outcome": "target_mismatch",
                "verdict_on_target": "none",
                "declaration": name,
                "target": target,
                "found": name in report,
                "category": info.get("category"),
                "type": info.get("type"),
                "file": info.get("file"),
                "range": info.get("range"),
                "matches": sorted(
                    {
                        bindings[n]["object"]
                        for n in info.get("matches", [])
                        if bindings[n]["role"] != "negation"
                    }
                ),
                "negations": negations(info, bindings),
                "messages": [],
            }
            raise failure
    return targets


def _premises(report, name, objects, *, type_only=False):
    """Walk through definitions. Stop at the next scientific statement or observation."""
    info = report[name]
    pending = list(info["type_uses"])
    if not type_only:
        pending.extend(info["body_uses"])
    seen, using = {name}, set()
    while pending:
        dep = pending.pop()
        if dep in seen:
            continue
        seen.add(dep)
        if dep in objects:
            using.add(objects[dep])
            continue
        row = report[dep]
        pending.extend(row["type_uses"])
        pending.extend(row["body_uses"])
    return sorted(using)


def _bound_objects(bindings):
    # A proposed proposition is a definition, never an assertion of its own truth.
    return {n: b["object"] for n, b in bindings.items() if b["role"] not in _THROUGH}


def _proof(report, name, declaration, using):
    info = report[name]
    return {
        "declaration": declaration,
        "using": using,
        "status": "incomplete" if "sorryAx" in info["axioms"] else "accepted",
        "axioms": info["axioms"],
        "conditions": info["conditions"],
        "foundations": sorted(n for n in info["axioms"] if _foundation(n, report[n])),
    }


def justify(graph, target, proof, reasoning):
    require(nonempty(reasoning), "Explain the justification")
    return graph.store.add(
        JUSTIFICATION,
        graph.study,
        {
            "target": target,
            "proof": proof,
            "reasoning": reasoning,
            "method": "lean",
            "scope": graph[target]["scope"],
        },
        parents=[target, proof],
    )["id"]


def publish(graph, view, files, scope, toolchain, targets, reasoning):
    exports, bindings = lean_exchange.recognize(view, files, scope)
    # A hand-written project can be compared with a pre-existing Praxic
    # proposition even when the author never imported a generated module.
    missing = set(targets.values()) - {bindings[n]["object"] for n in _goals(bindings)}
    for key in missing:
        lean_exchange.add_target(files, view.get(key))
    if missing:
        exports, bindings = lean_exchange.recognize(view, files, scope)
    report = lean_project.inspect(files, toolchain, goals=_goals(bindings))
    targets = _targets(report, bindings, targets)
    require(
        all(
            report.get(n, {}).get("category") == "theorem"
            and n not in bindings
            and "file" in report[n]
            for n in reasoning
        ),
        "Give reasoning for a theorem in this project",
    )
    store = graph.store
    project = store.add(
        PROJECT,
        graph.study,
        {
            "scope": scope,
            "protocol": lean_project.PROTOCOL,
            "toolchain": comparator.TOOLCHAIN,
            "files": {p: store.put_blob(data) for p, data in files.items()},
            "report": digest(canonical(report)),
            "exports": exports,
            "bindings": bindings,
            "targets": targets,
        },
    )["id"]
    declarations, assumptions, statements, proofs, justifications = {}, {}, {}, {}, {}
    objects = _bound_objects(bindings)
    for name, info in report.items():
        declaration = store.add(
            DECLARATION,
            graph.study,
            {"project": project, "name": name, "info": info},
            parents=[project],
        )["id"]
        declarations[name] = declaration
        if name in bindings or _foundation(name, info) or name == "sorryAx":
            continue
        if info["category"] == "axiom":
            kind, group = "science_assumption", assumptions
        elif info["category"] == "theorem" and "file" in info:
            kind, group = "science_statement", statements
        else:
            continue
        key = targets.get(name)
        if key is None:
            key = store.add(
                kind,
                graph.study,
                {
                    "text": name,
                    "proposition": info["type"],
                    "scope": scope,
                    "declaration": declaration,
                },
                parents=[declaration],
            )["id"]
        objects[name] = group[name] = key
    for name, target in statements.items():
        using = _premises(report, name, objects)
        fields = _proof(report, name, declarations[name], using)
        proof = store.add(PROOF, graph.study, fields, parents=[declarations[name], *using])["id"]
        proofs[name] = proof
        justifications[name] = justify(
            graph, target, proof, reasoning.get(name, f"Lean theorem {name}")
        )
    return {
        "project": project,
        "statements": statements,
        "assumptions": assumptions,
        "proofs": proofs,
        "justifications": justifications,
        "declarations": {n: k for n, k in declarations.items() if "file" in report[n]},
        "library_count": sum("file" not in d for d in report.values()),
    }


def attempt(graph, view, files, scope, targets, failure):
    """Keep a failed import as diagnostic history. It is never a premise or a refutation."""
    store = graph.store
    diagnostics = getattr(failure, "diagnostics", None) or {
        "outcome": failure.code,
        "verdict_on_target": "none",
        "messages": [],
    }
    fields = {
        "status": "diagnostic",
        "scope": scope,
        "protocol": lean_project.PROTOCOL,
        "toolchain": comparator.TOOLCHAIN,
        "files": {p: store.put_blob(data) for p, data in files.items()},
        "targets": targets,
        "code": failure.code,
        "message": str(failure)[-8192:],
        "diagnostics": {**diagnostics, "verdict_on_target": "none"},
    }
    parents = sorted({key for key in targets.values() if key in view.records})
    return store.add(ATTEMPT, graph.study, fields, parents=parents)["id"]


def _walk(report, bindings, objects, root, roots):
    """Breadth-first over elaborated constants, keeping the first path to each binding."""
    found, seen = {}, {root}
    queue = [(dep, [root, dep]) for dep in roots]
    while queue:
        following = []
        for dep, path in queue:
            if dep in seen:
                continue
            seen.add(dep)
            item = bindings.get(dep)
            if dep in objects or (item and item["role"] not in _THROUGH):
                found.setdefault(dep, path)
                continue
            if item:
                found.setdefault(dep, path)  # A group or helper: keep walking through it.
            row = report.get(dep)
            if row:
                following.extend((d, [*path, d]) for d in [*row["type_uses"], *row["body_uses"]])
        queue = following
    return found, seen


def usage(view, proof, index=None):
    """Say how one recorded derivation uses each reading, from its elaborated dependencies.

    ``value`` means the derivation reaches the reading's generated equality axiom.
    ``mention`` means it names the readout or quantity without reaching that equality.
    Earlier theorems and assumptions are listed separately. Their own proofs are
    separate derivations. A fixed-language proof reports declared premises only.
    """
    row = view.get(proof)
    if row["kind"] == "science_proof":
        binding = typed(view, row["binding"], "science_binding")
        using = binding["using"]
        kinds = {key: view.get(key)["kind"] for key in using}
        return {
            "proof": proof,
            "target": binding["target"],
            "source": "declared_premises",
            "readings": {
                key: {"usage": "declared", "roles": ["declared_premise"]}
                for key in using
                if kinds[key] == "result"
            },
            "statements": {k: {} for k in using if kinds[k] == "science_statement"},
            "assumptions": {k: {} for k in using if kinds[k] == "science_assumption"},
            "groups": {},
            "agreements": [],
        }
    require(row["kind"] == PROOF, "Select a Lean proof or a fixed-language proof")
    index = index or Index(view)
    decl = typed(view, row["declaration"], DECLARATION)
    project, _, report = index.project(decl["project"])
    bindings, objects = project["bindings"], index.objects[project["id"]]
    name = decl["name"]
    info = report[name]
    readings, statements, assumptions, groups, visited = {}, {}, {}, {}, {name}
    group_names = {n for n, b in bindings.items() if b["role"] in {"group", "group_equality"}}
    for part, roots in (("type", info["type_uses"]), ("body", info["body_uses"])):
        found, seen = _walk(report, bindings, objects, name, roots)
        visited.update(seen)
        for dep, path in found.items():
            item = bindings.get(dep)
            if item and item["role"] in {"group", "group_equality"}:
                entry = groups.setdefault(
                    dep, {**{k: item[k] for k in ("objects", "role", "shape")}, "paths": {}}
                )
                entry["paths"].setdefault(part, path)
                continue
            if dep not in objects:
                continue
            key = objects[dep]
            kind = view.get(key)["kind"]
            if kind == "result":
                role = item["role"] if item and item["role"] in _READING else "readout"
                entry = readings.setdefault(
                    key, {"roles": set(), "in_type": False, "in_body": False, "paths": {}}
                )
                entry["roles"].add(role)
                entry[f"in_{part}"] = True
                entry["paths"].setdefault(role, path)
                via = [n for n in path if n in group_names]
                if via:
                    entry.setdefault("groups", set()).update(via)
            else:
                group = statements if kind == "science_statement" else assumptions
                entry = group.setdefault(key, {"in_type": False, "in_body": False, "paths": {}})
                entry[f"in_{part}"] = True
                entry["paths"].setdefault(part, path)
    for entry in readings.values():
        entry["usage"] = "value" if "equality" in entry["roles"] else "mention"
        entry["roles"] = sorted(entry["roles"])
        if "groups" in entry:
            entry["groups"] = sorted(entry["groups"])
    rows = index.declarations[project["id"]]
    used = {rows[n]["id"] for n in visited if n in rows}
    agreements = [
        {"id": a["id"], "declaration": a["declaration"], "result": a["result"]}
        for a in view.by_kind[AGREEMENT]
        if a["declaration"] in used
    ]
    return {
        "proof": proof,
        "declaration": decl["id"],
        "name": name,
        "project": project["id"],
        "target": objects.get(name),
        "source": "elaborated_dependencies",
        "readings": readings,
        "statements": statements,
        "assumptions": assumptions,
        "groups": groups,
        "agreements": sorted(agreements, key=lambda a: a["id"]),
    }


class Index:
    """Resolve names within one exact project version, including mutually recursive definitions."""

    def __init__(self, view):
        self.view = view
        self.declarations = defaultdict(dict)
        self.objects = defaultdict(dict)
        self.checked = {}
        for row in view.by_kind[DECLARATION]:
            known = self.declarations[row["project"]].setdefault(row["name"], row)
            require(known["id"] == row["id"], "Conflicting Lean declaration records", "corrupt")
        for row in view.by_kind[PROJECT]:
            self.objects[row["id"]].update(_bound_objects(row["bindings"]) | row["targets"])
        for kind in ("science_statement", "science_assumption"):
            for row in view.by_kind[kind]:
                if "declaration" in row:
                    decl = view.records.get(row["declaration"])
                    if decl:
                        known = self.objects[decl["project"]].setdefault(decl["name"], row["id"])
                        require(known == row["id"], "Conflicting Lean object mappings", "corrupt")

    def project(self, key):
        if key not in self.checked:
            project = typed(self.view, key, PROJECT)
            files = {path: self.view.blob(blob) for path, blob in project["files"].items()}
            exports, bindings = lean_exchange.recognize(self.view, files, project["scope"])
            report = {name: d["info"] for name, d in self.declarations[key].items()}
            require(
                project["protocol"] == lean_project.PROTOCOL
                and project["toolchain"] == comparator.TOOLCHAIN
                and project["exports"] == exports
                and project["bindings"] == bindings
                and digest(canonical(report)) == project["report"]
                and _targets(report, bindings, project["targets"]) == project["targets"],
                "Lean sources, bindings or declaration records changed",
                "lean_report",
            )
            for name, info in report.items():
                if (
                    info["category"] == "axiom"
                    and not _foundation(name, info)
                    and name != "sorryAx"
                ):
                    require(name in self.objects[key], f"Missing assumption for {name}")
            self.checked[key] = (project, files, report)
        return self.checked[key]

    def inspect_statement(self, row):
        d = typed(self.view, row["declaration"], DECLARATION)
        project, _, report = self.project(d["project"])
        info = d["info"]
        require(
            self.declarations[d["project"]][d["name"]]["id"] == d["id"]
            and row["parents"] == [d["id"]]
            and row["proposition"] == info["type"]
            and canonical(row["scope"]) == canonical(project["scope"])
            and self.objects[d["project"]][d["name"]] == row["id"]
            and info["category"] == ("axiom" if row["kind"] == "science_assumption" else "theorem"),
            "Incorrect Lean statement",
        )
        return _premises(report, d["name"], self.objects[d["project"]], type_only=True)

    def agreement(self, declaration, result):
        """A checked numerical match says nothing about where the author got the value."""
        d = typed(self.view, declaration, DECLARATION)
        observation = typed(self.view, result, "result")
        project, _, report = self.project(d["project"])
        info = report[d["name"]]
        require(
            canonical(project["scope"]) == canonical(observation["scope"]),
            "Incompatible scientific scopes",
            "scope_mismatch",
        )
        require(
            info["category"] == "definition"
            and "file" in info
            and d["name"] not in project["bindings"]
            and info.get("integer") == observation["value"],
            "Choose a Lean integer literal definition equal to the recorded value",
        )
        return {
            "declaration": declaration,
            "result": result,
            "value": observation["value"],
            "scope": project["scope"],
        }

    def theorem(self, name):
        if name in self.view.records:
            return typed(self.view, name, PROOF)
        matches = [
            p for p in self.view.by_kind[PROOF] if self.view.get(p["declaration"])["name"] == name
        ]
        require(len(matches) == 1, f"Select a unique proof ID for {name}")
        return matches[0]

    def verify(self, proof, target):
        d = typed(self.view, proof["declaration"], DECLARATION)
        key, name, info = d["project"], d["name"], d["info"]
        project, _, report = self.project(key)
        claim = typed(self.view, target, "science_statement")
        using = _premises(report, name, self.objects[key])
        expected = _proof(report, name, d["id"], using)
        require(
            self.declarations[key][name]["id"] == d["id"]
            and info["category"] == "theorem"
            and name not in project["bindings"]
            and canonical(claim["scope"]) == canonical(project["scope"])
            and (
                claim.get("declaration") == d["id"] or target in _matches(info, project["bindings"])
            )
            and proof["parents"] == sorted({d["id"], *using})
            and all(proof[k] == v for k, v in expected.items()),
            "Lean proof, target or premises disagree with the inspected declaration",
            "lean_report",
        )
        return {
            **expected,
            "negates": negations(info, project["bindings"]),
            "project": key,
            "name": name,
            "toolchain": comparator.TOOLCHAIN,
            "file": info["file"],
            "range": info.get("range"),
        }

    def replay(self, audit, proof, toolchain, timeout, runs):
        """One clean compilation and kernel replay verifies the entire named declaration set."""
        try:
            data = self.verify(proof, audit["target"])
            key = data["project"]
            project, files, saved = self.project(key)
        except (Error, KeyError, TypeError, UnicodeDecodeError) as exc:
            return {**audit, "outcome": "unreplayable", "diagnostic": str(exc)}
        audit.update(
            project=key,
            declaration=proof["declaration"],
            name=data["name"],
            justification=audit["binding"],
        )
        if key not in runs:
            try:
                runs[key] = lean_project.inspect(
                    files, toolchain, goals=_goals(project["bindings"]), timeout=timeout
                )
            except Error as exc:
                if exc.code in {"lean_version", "lean_unavailable"}:
                    raise
                runs[key] = exc
        fresh = runs[key]
        if isinstance(fresh, Error):
            return {**audit, "outcome": "inconclusive", "diagnostic": str(fresh)}
        if canonical(fresh) != canonical(saved):
            return {
                **audit,
                "outcome": "report_mismatch",
                "diagnostic": "Lean produced a different declaration graph",
            }
        return {
            **audit,
            "fresh": data["status"],
            "outcome": "confirmed_" + data["status"],
            "checks": {"kernel": "success", "dependencies": "success"},
        }

    def link(self):
        for project, rows in self.declarations.items():
            bindings = self.view.get(project)["bindings"]
            for name, d in rows.items():
                deps = self.view.dependencies[d["id"]]
                if name in bindings and name in self.objects[project]:
                    deps.add(self.objects[project][name])
                for ref in d["info"]["type_uses"] + d["info"]["body_uses"]:
                    if ref in rows:
                        deps.add(rows[ref]["id"])
                    if ref in self.objects[project]:
                        deps.add(self.objects[project][ref])
                for dep in deps:
                    self.view.consumers[dep].add(d["id"])

    def source(self, key):
        row = self.view.get(key)
        if row["kind"] == JUSTIFICATION:
            require(row["method"] == "lean", "Select a Lean proof justification")
            row = self.view.get(row["proof"])
        if "declaration" in row:
            row = self.view.get(row["declaration"])
        require(row["kind"] == DECLARATION, "Select a Lean declaration, statement or proof")
        info = row["info"]
        project = self.view.get(row["project"])
        if "file" not in info:
            suffix = "/lib/lean/" + info["module"].replace(".", "/") + ".olean"
            libraries = {p: k for p, k in project["files"].items() if p.endswith(suffix)}
            return {
                "project": project["id"],
                "declaration": row["id"],
                "name": row["name"],
                "module": info["module"],
                "library": libraries,
                "source": None,
                "toolchain": project["toolchain"],
            }
        blob = project["files"][info["file"]]
        text = self.view.blob(blob).decode()
        excerpt = text
        if info.get("range"):
            start, col, end, stop = info["range"]
            lines = text.splitlines(keepends=True)[start - 1 : end]
            lines[-1] = lines[-1][:stop]
            lines[0] = lines[0][col:]
            excerpt = "".join(lines)
        return {
            "project": project["id"],
            "declaration": row["id"],
            "name": row["name"],
            "file": info["file"],
            "sha256": blob,
            "range": info.get("range"),
            "source": excerpt,
            "module_source": text,
            **{
                k: info[k]
                for k in (
                    "type",
                    "explicit_type",
                    "proof_term",
                    "value",
                    "type_uses",
                    "body_uses",
                    "source_uses",
                )
                if k in info
            },
        }
