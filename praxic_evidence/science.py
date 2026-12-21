"""Scientific statements, experiments and deductions in a Praxic project.

IDs always name immutable records. A hypothesis becomes a conclusion by acquiring
a checked proof, never by rewriting the statement or assigning a status field.
"""

import tempfile
from collections import defaultdict
from pathlib import Path

from . import (
    capture,
    experiments,
    lean_exchange,
    lean_graph,
    lean_project,
    lean_sandbox,
    lineage,
    measurements,
    records,
    stage_effects,
)
from . import science_lean as lean
from .graph import Lookup, View
from .inspection import EXTERNAL, EvidenceView
from .records import nonempty, require, typed
from .science_lean import fact, quantity, readout
from .store import METADATA, Error, Store, canonical, digest, parse

__all__ = ["Science", "fact", "quantity", "readout"]

# Scientific decisions change live support. They do not damage a replay receipt.
_DECISIONS = {"occurrence_discredited", "interpretation_withdrawn"}
_STATEMENT = "science_statement"
_ASSUMPTION = "science_assumption"
_CHANGE = "science_change"
_REFERENCE = "science_reference"
_JUSTIFICATION = lean_graph.JUSTIFICATION
_FILE = "file_result"
_DISCREDIT = "occurrence_discredit"
_PREMISES = {_STATEMENT, _ASSUMPTION, "result"}
_ROLES = {
    _STATEMENT: "Hypothesis",
    _ASSUMPTION: "Assumption",
    experiments.KIND: "Experiment",
    "experiment": "Experiment",
    "result": "Result",
    _FILE: "Result",
    "note": "Note",
    _REFERENCE: "Reference",
    _JUSTIFICATION: "Justification",
    lean_graph.PROOF: "Proof",
    lean_graph.AGREEMENT: "Agreement",
}


def _scope(scope):
    require(nonempty(scope) or (isinstance(scope, dict) and scope), "Supply a scope")
    return canonical(scope)


def _same_scope(row, scope):
    require(
        _scope(row["scope"]) == _scope(scope), "Incompatible scientific scopes", "scope_mismatch"
    )


def _proposition_refs(text, raw):
    if not raw:
        return lean.proposition(text)[1]
    require(nonempty(text), "Supply a Lean proposition")
    return sorted({key for kind, key in lean._SYMBOL.findall(text) if kind != "fact"})


def _evidence(store, assumption, evidence):
    for key in evidence:
        row = store.get(key)
        if row["kind"] == _ASSUMPTION:
            require("declaration" in assumption, "Select a discovered Lean assumption")
            decl = typed(store, assumption["declaration"], lean_graph.DECLARATION)
            project = typed(store, decl["project"], lean_graph.PROJECT)
            require(
                any(project["bindings"][n]["object"] == key for n in decl["info"]["matches"]),
                "Lean did not establish that these premises have the same type",
            )
        else:
            require(
                row["kind"] in {_FILE, "result", _STATEMENT, _REFERENCE},
                "Support an assumption with Results, References or Conclusions",
            )
        _same_scope(row, assumption["scope"])


def _manifest(store, experiment):
    if "table" in experiment:
        from . import tables

        table = typed(store, experiment["table"], "measurement_table")
        require(
            "artifact" not in experiment
            and experiment["parents"] == [table["id"]]
            and table["blob"] == experiment["manifest"],
            "Measurement table identity mismatch",
        )
        doc = tables.read(store, table["id"])
    else:
        artifact = typed(store, experiment["artifact"], "artifact")
        require(
            experiment["parents"] == [artifact["id"]]
            and artifact["blob"] == experiment["manifest"],
            "Manifest identity mismatch",
        )
        doc = parse(capture.read_artifact(store, artifact))
    require(isinstance(doc, dict), "Expected a workflow manifest object")
    require(isinstance(doc.get("provenance"), dict) and doc["provenance"], "Missing provenance")
    rows = doc.get("metrics")
    require(isinstance(rows, list) and rows, "Supply a nonempty metrics array")
    cases = set()
    for row in rows:
        require(isinstance(row, dict) and nonempty(row.get("case_id")), "Missing case ID")
        case = row["case_id"]
        require(case not in cases, f"Duplicate case ID {case!r}")
        cases.add(case)
    return doc


def _reading(experiment, doc, case, metric):
    require(nonempty(case) and nonempty(metric), "Supply a case ID and metric")
    for index, row in enumerate(doc["metrics"]):
        if row["case_id"] == case:
            value = row.get(metric)
            require(type(value) is int, f"Expected an integer {metric!r} in {case!r}")
            return {
                "experiment": experiment["id"],
                "scope": experiment["scope"],
                "manifest": experiment["manifest"],
                "index": index,
                "case_id": case,
                "metric": metric,
                "value": value,
            }
    raise Error("missing_case", f"Missing case {case!r}")


def _output(store, run, node, output):
    from .dispatch import inspect_run

    require(all(nonempty(v) for v in (run, node, output)), "Specify run, node and output")
    task = inspect_run(store, run)["nodes"].get(node)
    require(task and output in task["outputs"], "No such output in the selected run")
    return task["outputs"][output]


def _reinterpretation(row):
    """A deliberate reinterpretation links its source and the withdrawals it acknowledges."""
    if "reinterprets" not in row:
        require("acknowledges" not in row, "Acknowledged withdrawals need a reinterpretation")
        return []
    acknowledged = row.get("acknowledges", [])
    require(
        isinstance(row["reinterprets"], str)
        and isinstance(acknowledged, list)
        and all(isinstance(key, str) for key in acknowledged)
        and acknowledged == sorted(set(acknowledged)),
        "Invalid reinterpretation links",
    )
    return [row["reinterprets"], *acknowledged]


def _file_bytes(store, row, *, size_only=False, destination=None):
    """A missing dependency of an existing file is an integrity failure."""
    try:
        return _linked_bytes(store, row, size_only=size_only, destination=destination)
    except Error as exc:
        if exc.code == "not_found":
            raise Error(
                "missing_evidence", f"Missing evidence for file {row['id']}: {exc}"
            ) from exc
        raise


def _linked_bytes(store, row, *, size_only, destination):
    artifact = typed(store, row["artifact"], "artifact")
    parents = [artifact["id"], *_reinterpretation(row)]
    if "run" in row:
        require(
            _output(store, row["run"], row["node"], row["output"]) == artifact["id"],
            "The selected run produced a different file",
        )
        parents.append(row["run"])
    else:
        require("node" not in row and "output" not in row, "File selection lacks a run")
    require(
        nonempty(row["text"])
        and row["parents"] == sorted(set(parents))
        and row["sha256"] == artifact["blob"],
        "Invalid file result",
    )
    if destination is not None:
        return capture.copy_artifact(store, artifact, destination)
    if size_only:
        return capture.verify_artifact(store, artifact)
    return capture.read_artifact(store, artifact)


def _occurrence(store, artifact):
    """Name the acquisition behind a file: the original captured or imported artifact.

    A cache hit republishes another execution's output under a new artifact ID.
    Both IDs share one occurrence and one producing execution.
    """
    row = typed(store, artifact, "artifact")
    if row["origin"] == "reused":
        row = typed(store, row["original"], "artifact")
    return row["id"], row.get("execution")


def _interpretations(view, occurrence):
    """Find file Results naming the original acquisition or a cache hit on it."""
    artifacts = {occurrence}
    artifacts.update(
        row["id"]
        for row in view.related("artifact", occurrence)
        if row.get("origin") == "reused" and row.get("original") == occurrence
    )
    return [row for row in view.related_many(_FILE, artifacts) if row.get("artifact") in artifacts]


def _occurrence_discredits(view, key):
    rows = [r for r in view.related(_DISCREDIT, key) if r["target"] == key]
    for row in rows:
        file = typed(view, row.get("file"), _FILE)
        occurrence, producer = _occurrence(view, file["artifact"])
        require(
            row["target"] == occurrence
            and row.get("producer") == producer
            and row.get("propagation") == "occurrence/v1"
            and nonempty(row.get("reason"))
            and row["parents"] == sorted([occurrence, file["id"]]),
            "Invalid occurrence discredit",
            "corrupt",
        )
    return rows


def _discredits(store, artifact, discredits):
    """Follow producing requests back to every discredited occurrence (occurrence/v1).

    An imported file ends the chain. A captured output continues through the
    artifacts its producing request staged, including byte-only inputs and
    outputs of earlier runs.
    """
    found, seen, pending = set(), set(), [artifact]
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        occurrence, execution = _occurrence(store, key)
        found.update(row["id"] for row in discredits[occurrence])
        if execution is not None:
            request = typed(store, typed(store, execution, "execution")["request"], "request")
            pending.extend(f["artifact"] for f in request["inputs"] if "artifact" in f)
    return sorted(found)


def _file_measurement(store, key, *, case, metric, pointer, scale, unit, rounding):
    source = typed(store, key, _FILE)
    require(all(nonempty(v) for v in (case, metric, unit)), "Supply a case, metric and unit")
    if isinstance(store, EvidenceView):
        # The key includes the scoped selection, so equal bytes never skip occurrence checks.
        if key not in store.documents:
            if len(store.documents) >= 4:
                store.documents.popitem(last=False)
            store.documents[key] = measurements.numeric_document(_file_bytes(store, source))
        store.documents.move_to_end(key)
        value = measurements.scaled_value(store.documents[key], pointer, scale, rounding)
    else:
        value = measurements.scaled(_file_bytes(store, source), pointer, scale, rounding)
    return {
        "file": key,
        "sha256": source["sha256"],
        "scope": source["scope"],
        "case_id": case,
        "metric": metric,
        "unit": unit,
        "value": value,
        "extractor": "decimal-json-pointer/v1",
        "pointer": pointer,
        "scale": scale,
        "rounding": rounding,
    }


def _proof_rows(store, target, using):
    """The target and its ordered direct premises, all in one scope."""
    claim = typed(store, target, _STATEMENT)
    require(isinstance(using, (list, tuple)) and len(using) <= 128, "Expected up to 128 premises")
    require(all(isinstance(key, str) for key in using), "Expected premise IDs")
    require(target not in using and len(set(using)) == len(using), "Self or repeated premise")
    premises = []
    for key in using:
        row = store.get(key)
        require(row["kind"] in _PREMISES, "Use only assumptions, results or checked conclusions")
        _same_scope(row, claim["scope"])
        premises.append(row)
    require(
        all(
            "declaration" not in row and row.get("language") != "lean" for row in [claim, *premises]
        ),
        "Use export_lean and import_lean for a Lean project proposition",
    )
    return [claim, *premises]


class Science:
    """Open scientific records. Only explicit proof checks, Lean imports and replay run Lean."""

    def __init__(self, root: Path | str | Store, *, study="science"):
        self.store = root if isinstance(root, Store) else Store(root)
        self.study = study

    def _init(self):
        self.store.root.mkdir(exist_ok=True, parents=True)
        self.store.init()

    def __getitem__(self, key):
        return self.store.get(key)

    def plan(self, text, *, stages, scope, cwd, policy=None, jobs=None, stage_seconds=120):
        """Snapshot a graph with a fixed job limit. Workers start only on Experiment.run.

        Default to at most four slots, bounded by CPU placement and the stage count.
        CUDA placement or observation defaults to one. Set jobs=1 for serial execution.
        """
        require(nonempty(text), "Describe the experiment")
        _scope(scope)
        self._init()
        return experiments.create(
            self,
            text,
            stages=stages,
            scope=scope,
            cwd=cwd,
            policy=policy,
            jobs=jobs,
            stage_seconds=stage_seconds,
        )

    def pool_plan(self, text, *, tasks, classes, allocation_limit, scope, cwd, **options):
        """Save a native experiment with its sources and decision program, without submitting."""
        from .pool.experiments import create

        require(nonempty(text), "Describe the experiment")
        _scope(scope)
        self._init()
        return create(
            self,
            text,
            scope=scope,
            tasks=tasks,
            classes=classes,
            cwd=cwd,
            allocation_limit=allocation_limit,
            **options,
        )

    def open_experiment(self, key):
        """Return a saved plan for inspection or explicit execution."""
        row = typed(self.store, key, experiments.KIND)
        experiments.inspect_plan(self.store, row)
        return experiments.Experiment(Science(self.store, study=row["study"]), key)

    def experiment(self, manifest, *, text, scope):
        """Freeze a workflow's JSON report, including unmodified provenance bytes."""
        self._init()
        artifact = capture.import_file(self.store, self.study, Path(manifest))
        return self.from_artifact(artifact["id"], text=text, scope=scope)

    def from_artifact(self, artifact, *, text, scope):
        """Link a previously recorded workflow output or imported artifact."""
        require(nonempty(text), "Describe the experiment")
        _scope(scope)
        fields = {
            "text": text,
            "scope": scope,
            "artifact": artifact,
            "manifest": typed(self.store, artifact, "artifact")["blob"],
        }
        _manifest(self.store, fields | {"parents": [artifact]})
        return self.store.add("experiment", self.study, fields, parents=[artifact])["id"]

    def from_table(self, table, *, text, scope):
        """Keep the live path from the research graph back to each worker."""
        require(nonempty(text), "Describe the experiment")
        _scope(scope)
        fields = {
            "text": text,
            "scope": scope,
            "table": table,
            "manifest": typed(self.store, table, "measurement_table")["blob"],
        }
        _manifest(self.store, fields | {"parents": [table]})
        return self.store.add("experiment", self.study, fields, parents=[table])["id"]

    def from_runs(self, runs, *, node, output, text, scope):
        """Select one JSON object with a distinct case_id per completed run."""
        from . import tables

        table = tables.record(self.store, runs, projection={"node": node, "output": output})
        return self.from_table(table["id"], text=text, scope=scope)

    def compare_runs(self, runs, *, node, policy, text, scope, measurement="command"):
        """Preserve the policy verdict, reasons and run-specific measurements together."""
        from dataclasses import asdict

        from . import tables
        from .policy import Policy

        require(nonempty(text), "Describe the comparison")
        _scope(scope)
        require(isinstance(policy, Policy), "Supply a comparison policy")
        projection = {"comparison": asdict(policy), "node": node, "measurement": measurement}
        table = tables.record(self.store, runs, projection=projection)
        return self.from_table(table["id"], text=text, scope=scope)

    def manifest(self, experiment):
        return _manifest(self.store, typed(self.store, experiment, "experiment"))

    def result(self, experiment, case_id, metric):
        """Select an exact integer from one unique workflow case."""
        row = typed(self.store, experiment, "experiment")
        fields = _reading(row, _manifest(self.store, row), case_id, metric)
        return self.store.add("result", self.study, fields, parents=[experiment])["id"]

    def file_result(
        self, *, text, scope, source=None, artifact=None, run=None, node=None, output=None
    ):
        """Name a file from an external path, an existing artifact or a manager output."""
        require(nonempty(text), "Describe the file result")
        _scope(scope)
        require(
            sum(v is not None for v in (source, artifact, run)) == 1
            and (run is not None or (node is None and output is None)),
            "Select one file by source, artifact or run with node and output",
        )
        fields = {"text": text, "scope": scope}
        parents = []
        if source is not None:
            self._init()
            artifact = capture.import_file(self.store, self.study, Path(source))["id"]
        if run is not None:
            artifact = _output(self.store, run, node, output)
            fields.update(run=run, node=node, output=output)
            parents.append(run)
        item = typed(self.store, artifact, "artifact")
        capture.verify_artifact(self.store, item)
        fields.update(artifact=artifact, sha256=item["blob"])
        return self.store.add(_FILE, self.study, fields, parents=[artifact, *parents])["id"]

    def read_file(self, key, *, snapshot=None):
        """Inspect the original bytes, also for historical and withdrawn file results."""
        store = _Review(self.store, snapshot).view if snapshot is not None else self.store
        return _file_bytes(store, typed(store, key, _FILE))

    def export(self, key, destination, *, snapshot):
        """Copy the complete pinned record and blob inventory to a new directory."""
        from .handoff import export

        return export(self.store, key, destination, snapshot=snapshot)

    def measure(self, file, *, metric, pointer, unit, case=None, scale=1, rounding="exact"):
        """Select an integer or explicitly scaled decimal from a named JSON file Result."""
        fields = _file_measurement(
            self.store,
            file,
            case=file if case is None else case,
            metric=metric,
            pointer=pointer,
            unit=unit,
            scale=scale,
            rounding=rounding,
        )
        return self.store.add("result", self.study, fields, parents=[file])["id"]

    def _statement(self, kind, text, proposition, scope, citation=None, *, language="restricted"):
        require(nonempty(text), "Describe the statement separately from its formal proposition")
        _scope(scope)
        require(language in ("lean", "restricted"), "Choose lean or restricted")
        raw = language == "lean"
        refs = _proposition_refs(proposition, raw)
        for key in refs:
            _same_scope(typed(self.store, key, "result"), scope)
        self._init()
        fields = {"text": text, "proposition": proposition, "scope": scope}
        if kind == _ASSUMPTION:
            fields["requires_decision"] = True
        if raw:
            fields["language"] = "lean"
        if citation:
            fields["citation"] = citation
            refs.append(citation["artifact"])
            if "result" in citation:
                refs.append(citation["result"])
        return self.store.add(kind, self.study, fields, parents=refs)["id"]

    def hypothesis(self, text, proposition, *, scope, language="restricted"):
        return self._statement(_STATEMENT, text, proposition, scope, language=language)

    def assume(
        self,
        text,
        proposition,
        *,
        scope,
        source=None,
        source_result=None,
        locator=None,
        explanation=None,
        language="restricted",
    ):
        """Record an unchecked premise, optionally citing a frozen paper or dataset."""
        citation = None
        if any(arg is not None for arg in (source, source_result, locator, explanation)):
            require(
                (source is None) != (source_result is None)
                and nonempty(locator)
                and nonempty(explanation),
                "A citation requires a file, locator and explanation",
            )
            self._init()
            if source_result is None:
                artifact = capture.import_file(self.store, self.study, Path(source))
            else:
                file = typed(self.store, source_result, _FILE)
                _same_scope(file, scope)
                require(
                    self.status(source_result)["status"] == "available", "Unavailable file result"
                )
                artifact = typed(self.store, file["artifact"], "artifact")
            citation = {
                "artifact": artifact["id"],
                "sha256": artifact["blob"],
                "locator": locator,
                "explanation": explanation,
            }
            if source_result is not None:
                citation["result"] = source_result
        return self._statement(_ASSUMPTION, text, proposition, scope, citation, language=language)

    def reference(self, text, *, scope, locator, source=None, result=None):
        """Cite a publication or dataset. A local copy can be a named file Result."""
        require(nonempty(text) and nonempty(locator), "Supply a description and a locator")
        require(source is None or result is None, "Select a file or an existing file Result")
        _scope(scope)
        self._init()
        if source is not None:
            result = self.file_result(text=text, scope=scope, source=source)
        if result is not None:
            _same_scope(typed(self.store, result, _FILE), scope)
        fields = {"text": text, "scope": scope, "locator": locator, "result": result}
        return self.store.add(_REFERENCE, self.study, fields, parents=[result] if result else [])[
            "id"
        ]

    def support(self, assumption, *, evidence, reasoning):
        """Accept a premise conditionally on the listed evidence. This is a scientific judgement."""
        require(evidence, "Use accept for an explicit trust decision")
        return self._justify_assumption(assumption, evidence, reasoning)

    def _justify_assumption(self, assumption, evidence, reasoning):
        row = typed(self.store, assumption, _ASSUMPTION)
        require(nonempty(reasoning), "Explain why this assumption is accepted")
        require(
            isinstance(evidence, (list, tuple)) and len(set(evidence)) == len(evidence),
            "Supply distinct evidence IDs",
        )
        _evidence(self.store, row, evidence)
        fields = {
            "target": assumption,
            "evidence": list(evidence),
            "reasoning": reasoning,
            "scope": row["scope"],
            "method": "evidence" if evidence else "trust",
        }
        return self.store.add(_JUSTIFICATION, self.study, fields, parents=[assumption, *evidence])[
            "id"
        ]

    def accept(self, assumption, *, reasoning):
        """Explicitly take this version of an assumption on trust."""
        return self._justify_assumption(assumption, [], reasoning)

    def object(self, key, *, reason):
        return records.objection(self.store, self.study, key, reason)["id"]

    def resolve(self, objection, *, reason):
        return records.disposition(self.store, self.study, objection, reason)["id"]

    def export_lean(self, directory, names, *, module="Praxic", targets=None, groups=None):
        """Generate importable Lean sources for named objects, without running Lean.

        ``targets`` maps a Lean name to a statement ID exported as its proposition
        alone, whatever its current support. ``groups`` maps a name to an ordered list
        of Result aliases from ``names``, or a list of triples of them.
        """
        return lean_exchange.export(
            self, _Review(self.store), directory, names, module, targets=targets, groups=groups
        )

    def import_lean(
        self, path, *, toolchain, scope=None, targets=None, reasoning=None, record_failure=False
    ):
        """Compile a trusted project, inspect its proof terms and record the discovered objects.

        A failure raises an Error whose ``diagnostics`` describe what Lean reported.
        With ``record_failure`` a failed attempt is kept as diagnostic history only.
        """
        files = lean_project.sources(path)
        self._init()
        view = View(self.store)
        view.require_complete()
        require(targets is None or isinstance(targets, dict), "Map declaration names to target IDs")
        if scope is None:
            scope = lean_exchange.infer_scope(view, files)
            if scope is None:
                scope = view.get(next(iter(targets.values())))["scope"] if targets else self.study
        _scope(scope)
        require(
            reasoning is None
            or isinstance(reasoning, dict)
            and all(map(nonempty, reasoning.values())),
            "Map declaration names to explanations",
        )
        try:
            return lean_graph.publish(
                self, view, files, scope, toolchain, targets or {}, reasoning or {}
            )
        except Error as failure:
            if record_failure and failure.code in lean_graph.ATTEMPT_CODES:
                key = lean_graph.attempt(self, view, files, scope, targets or {}, failure)
                failure.attempt = key
                failure.diagnostics = {**getattr(failure, "diagnostics", {}), "attempt": key}
            raise

    def justify(self, hypothesis, *, theorem, reasoning):
        """Attach an imported proof to an exported proposition checked by Lean."""
        review = _Review(self.store)
        typed(review.view, hypothesis, _STATEMENT)
        proof = review.lean.theorem(theorem)
        review.lean.verify(proof, hypothesis)
        return lean_graph.justify(self, hypothesis, proof["id"], reasoning)

    def link_result(self, declaration, result):
        """Record agreement with a copied integer, without adding a premise to a proof."""
        review = _Review(self.store)
        fields = review.lean.agreement(declaration, result)
        require(review.status(result)["usable"], "Result unavailable")
        return self.store.add(
            lean_graph.AGREEMENT, self.study, fields, parents=[declaration, result]
        )["id"]

    def lean_source(self, key, *, snapshot=None):
        """Read the exact declaration and full module even after the working files change."""
        review = _Review(self.store, snapshot)
        row = review.view.get(key)
        if row["kind"] == _STATEMENT and "declaration" not in row:
            proofs = [p for p in review.status(key)["proofs"] if "declaration" in p]
            require(len(proofs) == 1, "Select a specific Lean proof ID")
            key = proofs[0]["id"]
        return review.lean.source(key)

    def note(self, text, *, about=()):
        self._init()
        return records.note(self.store, self.study, text, about)["id"]

    def retract(self, key, *, reason, replacement=None, snapshot=None):
        """Withdraw only this version. Never rewrite a checked proof's premise IDs."""
        with self.store.batch():
            _Review(self.store, snapshot)
            fields, parents = self._retraction(key, reason, replacement)
            return self.store.add(_CHANGE, self.study, fields, parents=parents)["id"]

    def _retraction(self, key, reason, replacement):
        item = self[key]
        require(
            item["kind"] != _DISCREDIT,
            "Discredits cannot be lifted under occurrence/v1",
            "permanent_discredit",
        )
        require(
            item["kind"]
            in _PREMISES
            | {
                experiments.KIND,
                "experiment",
                _FILE,
                _REFERENCE,
                _JUSTIFICATION,
                lean_graph.AGREEMENT,
            },
            "Cannot retract this record",
        )
        require(nonempty(reason), "Explain the change")
        if replacement is not None:
            require(replacement != key, "Use a different replacement")
            other = typed(self.store, replacement, item["kind"])
            _same_scope(other, item["scope"])
            if item["kind"] == "result":
                for field in ("case_id", "metric", "unit", "scale", "rounding"):
                    require(item.get(field) == other.get(field), f"Replacement {field} differs")
        fields = {"target": key, "replacement": replacement, "reason": reason}
        parents = [key] if replacement is None else [key, replacement]
        return fields, parents

    def proof_source(self, target, proof, *, using):
        """The module ``prove`` would compile for this term, without writing or running Lean."""
        module, export, _, source = self._proof_module(target, using, proof)
        return {"module": module, "export": export, "source": source}

    def _proof_module(self, target, using, proof):
        rows = _proof_rows(self.store, target, using)
        review = _Review(self.store)
        review.require_current(target, using)
        # The export embeds the current proof of each conclusion premise, so the
        # module name must change when that proof does.
        chosen = [
            next((p["id"] for p in review.status(key).get("proofs", []) if p["current"]), None)
            for key in using
        ]
        tag = digest(canonical([self.study, target, list(using), chosen, proof]))[:16]
        module, export = f"PraxicProof_{tag}", f"PraxicGoal_{tag}"
        names = {f"p{i}": key for i, key in enumerate(using)}
        source = lean.proof_module(module, export, rows[0], rows[1:], proof)
        return module, export, names, source

    def prove(self, target, proof, *, using, toolchain):
        """Prove a statement from ordered premises with one Lean term.

        This is a shortcut onto the Lean project path. Praxic exports the target
        as ``goal`` and each premise as ``p<i>``, writes one theorem that applies
        the term to them and imports the module like any other project. The
        result is a Lean proof and a justification of the target. A term that
        Lean rejects returns ``rejected`` and one that runs out of time returns
        ``inconclusive``. Both keep only a diagnostic attempt, whose ID is ``id``.
        A missing or wrong toolchain raises before anything is recorded.
        """
        module, export, names, source = self._proof_module(target, using, proof)
        scope = self[target]["scope"]
        lean_project.require_toolchain(toolchain)
        with tempfile.TemporaryDirectory(prefix="praxic-proof-") as work:
            self.export_lean(work, names, module=export, targets={"goal": target})
            (Path(work) / f"{module}.lean").write_text(source)
            try:
                imported = self.import_lean(
                    work,
                    toolchain=toolchain,
                    scope=scope,
                    targets={f"{module}.proof": target},
                    reasoning={f"{module}.proof": "Lean proof term"},
                    record_failure=True,
                )
            except Error as failure:
                if not hasattr(failure, "attempt"):
                    raise
                return {
                    "id": failure.attempt,
                    "status": "inconclusive" if failure.code == "lean_timeout" else "rejected",
                    "target": target,
                    "code": failure.code,
                    "diagnostics": failure.diagnostics,
                }
        proof_id = imported["proofs"][f"{module}.proof"]
        return {
            "id": proof_id,
            "status": self[proof_id]["status"],
            "target": target,
            "project": imported["project"],
            "justification": imported["justifications"][f"{module}.proof"],
        }

    def replay(
        self, key, *, toolchain, snapshot=None, max_proofs=None, timeout=lean_sandbox.TIMEOUT
    ):
        """Recheck a statement's proof history or one proof path without writing to the project.

        Check both result["ok"] (integrity) and result["live"]["supported"]
        (current support). A historical proof can check while its use is blocked.
        """
        require(nonempty(key), "Supply a statement or proof ID")
        with self.store.verified(snapshot) as checked:
            return _replay(checked, key, Path(toolchain), snapshot, max_proofs, timeout)

    def replay_all(
        self, *, toolchain, snapshot=None, max_proofs=None, timeout=lean_sandbox.TIMEOUT
    ):
        """Check every recorded Lean proof, including unrelated statements."""
        with self.store.verified(snapshot) as checked:
            return _replay(checked, None, Path(toolchain), snapshot, max_proofs, timeout)

    def catalog(
        self,
        *,
        snapshot=None,
        role=None,
        study=None,
        status=None,
        metric=None,
        case_id=None,
        experiment=None,
        text=None,
        math=False,
    ):
        """Find the public objects across studies, including withdrawn and failed hypotheses."""
        review = _Review(self.store, snapshot)
        review._assess(review.view.records)
        fields = (
            "id",
            "study",
            "role",
            "status",
            "text",
            "case_id",
            "metric",
            "unit",
            "scale",
            "rounding",
            "value",
            "engine",
            "issue",
            "supports",
            "sha256",
            "deduction",
            "experiment",
            "file",
            "declaration",
            "project",
            "name",
            "method",
            "target",
        )
        filters = {
            "role": role,
            "study": study,
            "status": status,
            "metric": metric,
            "case_id": case_id,
            "experiment": experiment,
        }
        objects = []
        keys = set(review.objects)
        if math:
            keys.update(r["id"] for r in review.view.by_kind[lean_graph.DECLARATION])
        for key in sorted(keys):
            item = review.status(key)
            if any(item.get(k) != v for k, v in filters.items() if v is not None):
                continue
            if text is not None and text.casefold() not in item.get("text", "").casefold():
                continue
            info = {k: item[k] for k in fields if k in item}
            if item["role"] == "Experiment":
                info["saved_plan"] = item["kind"] == experiments.KIND
            objects.append(info)
        return {
            "snapshot": review.view.snapshot,
            **review.view.notice(),
            "provenance": "recorded_receipts",
            "objects": objects,
        }

    def status(self, key, *, snapshot=None):
        """Inspect saved reports and current support without executing Lean."""
        return _Review(self.store, snapshot).status(key)

    def brief(self, key, *, snapshot=None):
        """List direct proof paths, active assumptions and related material."""
        from .research import brief

        return brief(_Review(self.store, snapshot), key)

    def symbols(self, key, *, snapshot=None):
        """Provide a display formula and a legend of recorded values and sources."""
        from .research import symbols

        return symbols(_Review(self.store, snapshot), key)

    def what_if(self, *keys, digests=(), snapshot=None):
        """Simulate losing several pieces of evidence without changing their history."""
        from .research import what_if

        return what_if(_Review(self.store, snapshot), keys, digests)

    def trace(self, key, *, snapshot=None, files=False):
        return _Review(self.store, snapshot).walk(key, files=files)

    def impact(self, key, *, snapshot=None, files=False, by_digest=False):
        return _Review(self.store, snapshot).walk(
            key, forward=True, files=files, by_digest=by_digest
        )


class _Review:
    """One read-only snapshot. Checked deductions and live applications are distinct."""

    def __init__(self, store, snapshot=None, *, resolved=()):
        self.view = view = store if isinstance(store, EvidenceView) else EvidenceView(store)
        if snapshot is not None:
            require(
                snapshot == view.snapshot,
                "Record inventory differs from the requested scientific snapshot",
                "snapshot_mismatch",
            )
        view.require_complete()

        # A link can also cite a replacement or a premise. Only its target
        # receives the withdrawal, justification or discredit.
        def targeted(kind, key):
            return [r for r in view.related(kind, key) if r["target"] == key]

        self.changes = Lookup(lambda key: targeted(_CHANGE, key))
        self.justifications = Lookup(lambda key: targeted(_JUSTIFICATION, key))
        self.objections = objections = Lookup(view.disputes)
        self.disputed = Lookup(lambda key: any(not r["resolutions"] for r in objections[key]))
        self.external_blockers = Lookup(
            lambda key: [
                r["id"]
                for r in view.related(EXTERNAL, key)
                if "support" in r["required_for"] and r["id"] not in resolved
            ]
        )
        self.notes = Lookup(lambda key: view.related("note", key))
        self.discredits = Lookup(lambda key: _occurrence_discredits(view, key))
        self.interpretations = Lookup(lambda key: _interpretations(view, key))
        self.lean = lean_graph.Index(view)
        self.proofs = defaultdict(list)
        self.issues = {}
        self.issue_codes = {}
        self.objects = {}
        self.references = {}
        self.manifests = {}

    def paths(self, key):
        for link in self.justifications[key]:
            if "proof" in link:
                proof = self.view.records.get(link["proof"])
                if proof and proof["kind"] == lean_graph.PROOF:
                    yield link, proof

    def _assess(self, roots):
        # A project may contain unrelated, large manifests. Fetch only the
        # evidence and proof sources reachable from the objects under review.
        pending = list(roots)
        while pending:
            key = pending.pop()
            row = self.view.records.get(key)
            if not row or key in self.objects or row["kind"] not in _ROLES:
                continue
            self.objects[key] = row
            try:
                self.references[key] = self._inspect(row)
                pending.extend(self.references[key])
            except (Error, TypeError, KeyError) as exc:
                self.issues[key] = str(exc)
                self.issue_codes[key] = getattr(exc, "code", "corrupt")
            pending.extend(j["id"] for j in self.justifications[key])
            for justification, row in self.paths(key):
                proof = self._proof(justification, row)
                self.proofs[key].append(proof)
                pending.extend(proof["using"])
        self.live = self._supported()

    def _document(self, experiment):
        key = experiment["id"]
        if key not in self.manifests:
            self.manifests[key] = _manifest(self.view, experiment)
        return self.manifests[key]

    def _check_table_sources(self, document, projection):
        """Check the acquisitions consumed by each table projection."""
        if not self.view.has_kind(_DISCREDIT):
            return
        provenance = document["provenance"]
        if projection == "poisson-p2-v1":
            for metric in document["metrics"]:
                self.require_credible(metric["metrics_artifact"])
                self.require_credible(metric["solver_meta"])
        elif "comparison" in projection:
            # Even a timed command with no outputs depends on its actual
            # producer's inputs, which can differ from a cache hit's request.
            from . import dispatch

            for sample in provenance["samples"]:
                producer = typed(self.view, sample["producer"], "request")
                for entry in producer["inputs"]:
                    if "artifact" in entry:
                        self.require_credible(entry["artifact"])
                run = dispatch.inspect_run(self.view, sample["manager_run"])
                for artifact in run["nodes"][projection["node"]]["outputs"].values():
                    self.require_credible(artifact)
        else:
            for source in provenance["sources"]:
                self.require_credible(source["artifact"])

    def _inspect(self, row):
        """Re-extract empirical premises from stored bytes, separately from checking proofs."""
        kind = row["kind"]
        if kind == "note":
            return []
        if kind == lean_graph.PROOF:
            decl = typed(self.view, row["declaration"], lean_graph.DECLARATION)
            target = self.lean.names(decl["project"]).objects[decl["name"]]
            self.lean.verify(row, target)
            return []
        _scope(row["scope"])
        if kind == lean_graph.AGREEMENT:
            fields = self.lean.agreement(row["declaration"], row["result"])
            require(
                all(row[k] == v for k, v in fields.items())
                and row["parents"] == sorted([row["declaration"], row["result"]]),
                "Incorrect Lean agreement",
            )
            return [row["result"]]
        if kind == _REFERENCE:
            require(nonempty(row["text"]) and nonempty(row["locator"]), "Invalid reference")
            if row["result"]:
                _same_scope(typed(self.view, row["result"], _FILE), row["scope"])
            require(
                row["parents"] == ([row["result"]] if row["result"] else []),
                "Reference has a different file",
            )
            return row["parents"]
        if kind == _JUSTIFICATION:
            require(nonempty(row["reasoning"]), "Missing reasoning")
            if row["method"] == "lean":
                target = typed(self.view, row["target"], _STATEMENT)
                proof = typed(self.view, row["proof"], lean_graph.PROOF)
                self.lean.verify(proof, target["id"])
                require(
                    row["parents"] == sorted([target["id"], proof["id"]]), "Incorrect proof link"
                )
                refs = [proof["id"], *proof["using"]]
            else:
                target = typed(self.view, row["target"], _ASSUMPTION)
                refs = row["evidence"]
                _evidence(self.view, target, refs)
                require(
                    row["method"] == ("evidence" if refs else "trust")
                    and row["parents"] == sorted([target["id"], *refs]),
                    "Incorrect evidence link",
                )
            _same_scope(target, row["scope"])
            return refs
        if kind == experiments.KIND:
            files = experiments.inspect_plan(self.view, row)
            for stage in row["stages"]:
                for key in stage["step"].get("inputs", {}).values():
                    if isinstance(key, str) and key not in files:
                        # A byte-only input skips scoped withdrawals, not discredits.
                        self.require_credible(key)
            return files
        if kind == "experiment":
            document = self._document(row)
            if "table" in row:
                table = typed(self.view, row["table"], "measurement_table")
                self._check_table_sources(document, table["projection"])
                return experiments.run_plans(self.view, table["runs"])
            self.require_credible(row["artifact"])
            return []
        if kind == _FILE:
            _file_bytes(self.view, row, size_only=True)
            self._interpretation(row)
            if "run" in row:
                return experiments.run_plans(self.view, [row["run"]])
            return []
        if kind == "result":
            if row.get("extractor") == "keyed-csv/v1":
                from . import selection

                # One reading per CSV row. Its file and declared roster are
                # both premises, so a withdrawn roster blocks the reading.
                return selection.recheck(self.view, row)
            if "file" in row:
                expected = _file_measurement(
                    self.view,
                    row["file"],
                    case=row["case_id"],
                    metric=row["metric"],
                    pointer=row["pointer"],
                    unit=row["unit"],
                    scale=row["scale"],
                    rounding=row["rounding"],
                )
                require(
                    row["parents"] == [row["file"]]
                    and canonical({k: v for k, v in row.items() if k not in METADATA})
                    == canonical(expected),
                    "Result differs from its source file",
                    "result_mismatch",
                )
                return [row["file"]]
            exp = typed(self.view, row["experiment"], "experiment")
            expected = _reading(exp, self._document(exp), row["case_id"], row["metric"])
            require(
                row["parents"] == [exp["id"]]
                and canonical({k: v for k, v in row.items() if k not in METADATA})
                == canonical(expected),
                "Result differs from its manifest",
                "result_mismatch",
            )
            return [exp["id"]]
        if "declaration" in row:
            return self.lean.inspect_statement(row)
        refs = _proposition_refs(row["proposition"], row.get("language") == "lean")
        for key in refs:
            _same_scope(typed(self.view, key, "result"), row["scope"])
        parents = list(refs)
        if "citation" in row:
            citation = row["citation"]
            source = typed(self.view, citation["artifact"], "artifact")
            require(
                kind == _ASSUMPTION
                and nonempty(citation["locator"])
                and nonempty(citation["explanation"])
                and citation["sha256"] == source["blob"],
                "Invalid citation",
            )
            capture.verify_artifact(self.view, source)
            parents.append(source["id"])
            if "result" in citation:
                file = typed(self.view, citation["result"], _FILE)
                _same_scope(file, row["scope"])
                require(file["artifact"] == source["id"], "Different cited file result")
                parents.append(file["id"])
                refs.append(file["id"])
        require(row["parents"] == sorted(parents), "Statement references changed")
        return refs

    def discredited(self, artifact):
        if not self.view.has_kind(_DISCREDIT):
            return []  # Leave legacy provenance chains unread when nothing is discredited.
        return _discredits(self.view, artifact, self.discredits)

    def require_credible(self, artifact):
        found = self.discredited(artifact)
        require(
            not found,
            f"Source occurrence discredited by {', '.join(found)}",
            "occurrence_discredited",
        )

    def withdrawn_siblings(self, row):
        """Withdrawals of another interpretation of this occurrence in the same scope."""
        occurrence = _occurrence(self.view, row["artifact"])[0]
        scope = _scope(row["scope"])
        acknowledged = set(row.get("acknowledges", []))
        blocking = []
        for other in self.interpretations[occurrence]:
            if other["id"] == row["id"]:
                continue
            try:
                same = _scope(other["scope"]) == scope
            except (Error, KeyError, TypeError):
                continue
            for change in self.changes[other["id"]] if same else []:
                if change.get("replacement") != row["id"] and change["id"] not in acknowledged:
                    blocking.append({"file": other["id"], "change": change["id"]})
        return blocking

    def _interpretation(self, row):
        """Keep a relabel or reinterpretation from evading an earlier decision."""
        occurrence, producer = _occurrence(self.view, row["artifact"])
        for field, value in (("occurrence", occurrence), ("producer", producer)):
            require(
                field not in row or row[field] == value,
                f"File {field} differs from its source",
                f"{field}_mismatch",
            )
        require("key" not in row or nonempty(row["key"]), "Invalid file key")
        if "reinterprets" in row:
            source = typed(self.view, row["reinterprets"], _FILE)
            require(
                source["id"] != row["id"]
                and nonempty(row.get("reason"))
                and all(source.get(k) == row.get(k) for k in ("artifact", "run", "node", "output")),
                "A reinterpretation keeps the same selected file and explains the change",
            )
            for key in row.get("acknowledges", []):
                change = typed(self.view, key, _CHANGE)
                target = typed(self.view, change["target"], _FILE)
                require(
                    _occurrence(self.view, target["artifact"])[0] == occurrence,
                    "Acknowledged withdrawal concerns another occurrence",
                )
        self.require_credible(row["artifact"])
        blocking = self.withdrawn_siblings(row)
        require(
            not blocking,
            "Interpretation withdrawn in this scope by "
            + ", ".join(f"{b['change']} (file {b['file']})" for b in blocking)
            + ". Use a reasoned reinterpretation.",
            "interpretation_withdrawn",
        )

    def _proof(self, justification, row):
        result = {
            "id": row["id"],
            "justification": justification["id"],
            "reasoning": justification["reasoning"],
            "using": row.get("using", []),
            "status": "unknown",
            "provenance": "recorded_receipts",
        }
        try:
            self._inspect(justification)
            result.update(self.lean.verify(row, justification["target"]))
        except (Error, KeyError, TypeError, UnicodeDecodeError) as exc:
            result["diagnostic"] = str(exc)
        return result

    def path_live(self, proof, live, omitted=frozenset()):
        return (
            proof["id"] not in omitted
            and not self.external_blockers[proof["id"]]
            and not self.disputed[proof["id"]]
            and proof["status"] == "accepted"
            and live.issuperset(proof["using"])
            and proof["justification"] in live
        )

    def _supported(self, omitted=frozenset()):
        # Least fixed point, starting without conclusions. A cycle cannot
        # sustain itself after the last independent proof loses a premise.
        live = set()
        pending = {
            key
            for key in self.objects.keys() - self.issues.keys() - omitted
            if not self.changes[key] and not self.disputed[key] and not self.external_blockers[key]
        }
        while pending:
            added = set()
            for key in pending:
                if not live.issuperset(self.references[key]):
                    continue
                row = self.objects[key]
                if row["kind"] == _STATEMENT and not any(
                    self.path_live(proof, live, omitted) for proof in self.proofs[key]
                ):
                    continue
                if (
                    row["kind"] == _ASSUMPTION
                    and (
                        "declaration" in row
                        or row.get("requires_decision")
                        or self.justifications[key]
                    )
                    and not any(j["id"] in live for j in self.justifications[key])
                ):
                    continue
                if row["kind"] == lean_graph.PROOF and row["status"] != "accepted":
                    continue
                added.add(key)
            if not added:
                break
            pending -= added
            live.update(added)
        return live

    def require_current(self, target, using):
        self._assess([target, *using])
        require(
            not self.changes[target]
            and target not in self.issues
            and self.live.issuperset(self.references[target]),
            "Target or one of its referenced results is unavailable",
            "target_unavailable",
        )
        for key in using:
            require(
                key in self.live,
                f"Unproved or unavailable premise {key}",
                "premise_unavailable",
            )

    def status(self, key):
        row = self.view.get(key)
        kind = row["kind"]
        if kind == lean_graph.DECLARATION:
            info = row["info"]
            return {
                **row,
                "text": row["name"],
                "role": info["category"].title(),
                "status": "recorded",
                "snapshot": self.view.snapshot,
                **self.view.notice(),
                "notes": self.notes[key],
            }
        require(kind in _ROLES, "Expected a scientific object")
        if key not in self.objects:
            self._assess([key])
        result = {
            **row,
            "role": _ROLES[kind],
            "status": "available",
            "changes": self.changes[key],
            "notes": self.notes[key],
            "usable": kind in _PREMISES and key in self.live,
            "snapshot": self.view.snapshot,
            **self.view.notice(),
        }
        if "declaration" in row:
            d = self.view.records.get(row["declaration"])
            if d:
                result["origin"] = {
                    "project": d["project"],
                    "name": d["name"],
                    **{
                        k: d["info"][k]
                        for k in ("module", "file", "range", "conditions")
                        if k in d["info"]
                    },
                }
        if kind == _ASSUMPTION:
            result.update(status="unchecked", deduction="unchecked")
            if "declaration" in row or row.get("requires_decision") or self.justifications[key]:
                result["status"] = "accepted" if key in self.live else "unresolved"
        if self.justifications[key]:
            result["justifications"] = [
                {**j, "current": j["id"] in self.live and key in self.live}
                for j in self.justifications[key]
            ]
        if kind == lean_graph.PROOF:
            verified = key not in self.issues and row["status"] == "accepted"
            result["deduction"] = "verified" if verified else "unverified"
            result["status"] = row["status"]
        if kind == _STATEMENT:
            proofs = []
            for proof in self.proofs[key]:
                blocked = sorted(set(proof["using"]) - self.live)
                link = proof["justification"]
                if self.disputed[link] or self.changes[link]:
                    blocked.append(link)
                if self.disputed[proof["id"]]:
                    blocked.append(proof["id"])
                for selected in (key, proof["id"], link):
                    blocked.extend(self.external_blockers[selected])
                current = key in self.live and self.path_live(proof, self.live)
                proofs.append({**proof, "blocked_by": blocked, "current": current})
            checked = any(p["status"] == "accepted" for p in proofs)
            status = "supported" if key in self.live else "unsupported"
            result.update(
                role="Conclusion" if checked else "Hypothesis",
                provenance="recorded_receipts",
                deduction="verified" if checked else "unverified",
                status=status if checked else "proposed",
                proofs=proofs,
                supports=[p["id"] for p in proofs if p["current"]],
            )
        elif key not in self.live and result["status"] not in {"unresolved", "incomplete"}:
            result["status"] = "unavailable"
        if self.objections[key]:
            result["objections"] = self.objections[key]
        if self.disputed[key]:
            result["status"] = "disputed"
        if self.changes[key]:
            replaced = any(change["replacement"] for change in self.changes[key])
            result["status"] = "superseded" if replaced else "retracted"
        if key in self.issues:
            result["issue"] = self.issues[key]
        drift = self._cache_drift(key)
        if drift:
            result["cache_drift"] = drift
        return result

    def _cache_drift(self, key):
        """Disclose reuse by name whose current inputs differ from the original producer's."""
        if not self.view.has_kind("cache_hit"):
            return []
        sources = (self.view.records.get(k) for k in self.view.walk(key)["records"])
        return [
            {
                "hit": row["id"],
                "name": row["cache_name"],
                "fields": row["drift"],
                "execution": row["execution"],
            }
            for row in sources
            if row and row["kind"] == "cache_hit" and row["drift"]
        ]

    def walk(self, key, forward=False, *, files=False, by_digest=False):
        """Follow the view's logical dependencies, independent of record creation order."""
        view = self.view
        if not by_digest:
            view.get(key)
        graph = view.walk(key, forward=forward, by_digest=by_digest)
        graph["external"] = [
            row
            for item in graph["records"]
            if (row := view.records.get(item)) and row["kind"] == EXTERNAL
        ]
        graph["provenance"] = "recorded_receipts"
        self._assess(graph["records"])
        graph["objects"] = {
            item: self.status(item) for item in graph["records"] if item in self.objects
        }
        if forward:
            roots = {f["record"] for f in graph["matches"]} if by_digest else {key}
            graph["stage_effects"] = stage_effects.explain(self, set(), roots=roots, reach=True)
        declarations = {
            item: view.records[item]
            for item in graph["records"]
            if view.records.get(item, {}).get("kind") == lean_graph.DECLARATION
        }
        if declarations:
            graph["declarations"] = declarations
            graph["agreements"] = [
                self.status(r["id"])
                for r in view.related_many(lean_graph.AGREEMENT, declarations)
                if r["declaration"] in declarations
            ]
        return lineage.describe(view, graph, files=files)


def _selection(review, key):
    """Choose one root proof or all of them. Never prune upstream alternatives."""
    if key is None:
        review._assess(review.view.records)
        require(
            {p["id"] for proofs in review.proofs.values() for p in proofs}
            == {p["id"] for p in review.view.by_kind[lean_graph.PROOF]},
            "A proof is missing its scientific target or justification",
            "corrupt",
        )
        return None, []
    row = review.view.get(key)
    excluded = []
    if row["kind"] in {lean_graph.PROOF, _JUSTIFICATION}:
        if row["kind"] == _JUSTIFICATION:
            require(row["method"] == "lean", "Select a Lean proof justification")
            selected = [row]
            row = typed(review.view, row["proof"], lean_graph.PROOF)
        else:
            d = review.view.get(row["declaration"])
            original = review.lean.names(d["project"]).objects[d["name"]]
            selected = [j for j in review.justifications[original] if j.get("proof") == key]
            require(selected, "Proof has no justification")
        target = selected[0]["target"]
        excluded = [p["id"] for _, p in review.paths(target) if p["id"] != row["id"]]
        # A proof gate allows any live application of that proof to its original target.
        # A justification root requires just that application.
        review.justifications[target] = selected
    else:
        target = key
    typed(review.view, target, _STATEMENT)
    review._assess([target])
    return target, excluded


def _replay_one(review, proof, toolchain, timeout, runs):
    """Audit the original theorem even if its application is now blocked."""
    justification = review.view.get(proof["justification"])
    result = {
        "id": proof["id"],
        "justification": justification["id"],
        "target": justification["target"],
        "using": proof["using"],
        "recorded": review.view.get(proof["id"]).get("status"),
        "fresh": None,
    }
    return review.lean.replay(result, review.view.get(proof["id"]), toolchain, timeout, runs)


def _support_summary(review, key):
    if key is None:
        return {
            k: _support_summary(review, k)
            for k, obj in sorted(review.objects.items())
            if obj["kind"] == _STATEMENT
        }
    state = review.status(key)
    return {
        "role": state["role"],
        "deduction": state["deduction"],
        "status": state["status"],
        "supported": key in review.live,
        "supports": state["supports"],
    }


def _apply_replay(after, audited):
    """Compute support using only the applications confirmed by this replay."""
    for statement, proofs in after.proofs.items():
        confirmed = []
        for proof in proofs:
            audit = audited[proof["id"], proof["justification"]]
            if proof["status"] == "unknown" and audit["outcome"].startswith("confirmed_"):
                audit.update(outcome="unreplayable", diagnostic=proof["diagnostic"])
            if audit["outcome"] == "confirmed_accepted":
                confirmed.append(proof)
        after.proofs[statement] = confirmed
    after.live = after._supported()
    for audit in audited.values():
        blocked = sorted(set(audit["using"]) - after.live)
        audit.update(
            blocked_by=blocked,
            current=audit["outcome"] == "confirmed_accepted"
            and not after.external_blockers[audit["id"]]
            and not after.disputed[audit["id"]]
            and audit["target"] in after.live
            and audit["justification"] in after.live
            and not blocked,
        )


def _replay(store, key, toolchain, snapshot, max_proofs, timeout, *, resolved=()):
    require(
        type(timeout) is int and 1 <= timeout <= lean_sandbox.TIMEOUT,
        f"Lean timeout must be between 1 and {lean_sandbox.TIMEOUT} seconds",
        "invalid_argument",
    )
    before = _Review(store, snapshot, resolved=resolved)
    target, excluded = _selection(before, key)
    paths = [proof for group in before.proofs.values() for proof in group]
    if max_proofs is not None:
        require(
            type(max_proofs) is int and 0 <= len(paths) <= max_proofs,
            f"Replay needs {len(paths)} proofs, limit is {max_proofs}",
            "replay_budget",
        )
    runs = {}
    audited = {
        (p["id"], p["justification"]): _replay_one(before, p, toolchain, timeout, runs)
        for p in sorted(paths, key=lambda p: p["id"])
    }

    # Refuse a concurrent withdrawal and check the evidence bytes again.
    # A recorded acceptance never participates in the live fixed point
    # unless the exact same submission was independently confirmed.
    after = _Review(store, before.view.snapshot, resolved=resolved)
    _selection(after, key)
    _apply_replay(after, audited)

    issues = before.issues | after.issues
    damaged = (set(before.issue_codes.values()) | set(after.issue_codes.values())) - _DECISIONS
    ok = not damaged and all(a["outcome"].startswith("confirmed_") for a in audited.values())
    return {
        "root": key,
        "target": target,
        "scope": "project" if key is None else "statement" if key == target else "proof",
        "excluded_siblings": excluded,
        "snapshot": after.view.snapshot,
        "pinned": snapshot is not None,
        "toolchain": lean_sandbox.TOOLCHAIN,
        "toolchain_checked": any(isinstance(run, dict) for run in runs.values()),
        "provenance": "fresh_lean_replay" if paths else "no_proofs",
        "ok": ok,
        "integrity": "confirmed" if ok and paths else "no_proofs" if ok else "failed",
        "issues": issues,
        "lean_runs": len(runs),
        "replayed_proofs": sum(a["fresh"] is not None for a in audited.values()),
        "proofs": list(audited.values()),
        "recorded": _support_summary(before, target),
        "live": _support_summary(after, target),
        "assumptions": [
            {"id": k, "status": after.status(k)["status"], "deduction": "unchecked"}
            for k, row in after.objects.items()
            if row["kind"] == _ASSUMPTION
        ],
        "results": [
            {
                "id": k,
                "status": after.status(k)["status"],
                "provenance": "unavailable"
                if k in issues
                else (
                    "verified_artifact" if row["kind"] == _FILE else "recomputed_from_stored_bytes"
                ),
            }
            for k, row in after.objects.items()
            if row["kind"] in {"result", _FILE}
        ],
        **after.view.notice(),
    }
