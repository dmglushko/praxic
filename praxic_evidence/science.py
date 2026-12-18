"""Scientific statements, experiments and deductions in a Praxic project.

IDs always name immutable records. A hypothesis becomes a conclusion by acquiring
a checked proof, never by rewriting the statement or assigning a status field.
"""

from collections import defaultdict
from pathlib import Path

from . import (
    capture,
    comparator,
    experiments,
    lean_exchange,
    lean_graph,
    lean_project,
    lineage,
    measurements,
    records,
)
from . import science_lean as lean
from .graph import View
from .inspection import EvidenceView
from .records import nonempty, require, typed
from .science_lean import fact, quantity, readout
from .store import METADATA, Error, Store, canonical, digest, parse

__all__ = ["Science", "fact", "quantity", "readout"]

# Scientific decisions change live support. They do not damage a replay receipt.
_DECISIONS = {"occurrence_discredited", "interpretation_withdrawn"}
_STATEMENT = "science_statement"
_ASSUMPTION = "science_assumption"
_BINDING = "science_binding"
_PROOF = "science_proof"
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


def _file_bytes(store, row):
    """A missing dependency of an existing file is an integrity failure."""
    try:
        return _linked_bytes(store, row)
    except Error as exc:
        if exc.code == "not_found":
            raise Error(
                "missing_evidence", f"Missing evidence for file {row['id']}: {exc}"
            ) from exc
        raise


def _linked_bytes(store, row):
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
        found.update(row["id"] for row in discredits.get(occurrence, ()))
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


def _terms(store, target, using):
    """Define the entire logical context independently of any proof source."""
    claim = typed(store, target, _STATEMENT)
    require(isinstance(using, list) and len(using) <= 128, "Expected up to 128 premises")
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
    return lean.statement(claim, premises)


def _header(store, binding):
    require(
        binding["protocol"] == lean.PROTOCOL
        and binding["toolchain"] == comparator.TOOLCHAIN
        and binding["parents"] == sorted([binding["target"], *binding["using"]]),
        "Incorrect proof binding",
    )
    header = _terms(store, binding["target"], binding["using"])
    require(
        store.blob(binding["challenge"]) == lean.challenge(header).encode(),
        "Challenge differs from the fixed statement and premises",
        "challenge_mismatch",
    )
    return header


def _sources(view, binding, row):
    """Read the exact proof term and reconstruct both files without trusting a receipt."""
    header = _header(view, binding)
    require(row["parents"] == [binding["id"]], "Proof does not match the binding")
    term = view.blob(row["term"]).decode()
    candidate = lean.solution(header, len(binding["using"]), term)
    require(
        view.blob(row["solution"]) == candidate.encode(),
        "Solution differs from the submitted term",
        "source_mismatch",
    )
    return lean.challenge(header), candidate, term


def _verdict(checked, binding, solution_id, term):
    """Use exactly the same source and placeholder policy at submission and replay."""
    require(
        isinstance(checked, dict)
        and checked.get("challenge_sha256") == binding["challenge"]
        and checked.get("solution_sha256") == solution_id,
        "Comparator checked different sources",
        "source_mismatch",
    )
    accepted = comparator.valid_result(checked) and not lean.has_placeholder(term)
    return {
        "status": "accepted" if accepted else "rejected",
        "diagnostic": checked["diagnostic"] or ("" if accepted else "inadmissible_proof"),
    }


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
        capture.read_artifact(self.store, item)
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

    def _statement(
        self, kind, text, proposition, scope, citation=None, *, raw=False, pending=False
    ):
        require(nonempty(text), "Describe the statement separately from its formal proposition")
        _scope(scope)
        refs = _proposition_refs(proposition, raw)
        for key in refs:
            _same_scope(typed(self.store, key, "result"), scope)
        self._init()
        fields = {"text": text, "proposition": proposition, "scope": scope}
        if kind == _ASSUMPTION:
            # Old records lack this field. Make implicit trust explicit for
            # new calls through the lower-level Science.assume entry point.
            fields["requires_decision"] = pending
        if raw:
            fields["language"] = "lean"
        if citation:
            fields["citation"] = citation
            refs.append(citation["artifact"])
            if "result" in citation:
                refs.append(citation["result"])
        return self.store.add(kind, self.study, fields, parents=refs)["id"]

    def hypothesis(self, text, proposition, *, scope, lean=False):
        return self._statement(_STATEMENT, text, proposition, scope, raw=lean)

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
        lean=False,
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
        return self._statement(_ASSUMPTION, text, proposition, scope, citation, raw=lean)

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
        return self.support(assumption, evidence=[], reasoning=reasoning)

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
        if snapshot is not None:
            _Review(self.store, snapshot)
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
        return self.store.add(_CHANGE, self.study, fields, parents=parents)["id"]

    def bind(self, target, *, using):
        """Commit the target, scope and ordered direct premises before accepting a proof."""
        review = _Review(self.store)
        header = _terms(review.view, target, using)
        review.require_current(target, using)
        fields = {
            "protocol": lean.PROTOCOL,
            "toolchain": comparator.TOOLCHAIN,
            "target": target,
            "using": using,
            "challenge": self.store.put_blob(lean.challenge(header).encode()),
        }
        return self.store.add(_BINDING, self.study, fields, parents=[target, *using])["id"]

    def inputs(self, binding):
        """Inspect the exact question, never executing any Lean or workflow code."""
        row = typed(self.store, binding, _BINDING)
        header = _header(self.store, row)
        return {
            "target": self[row["target"]],
            "using": [self[key] for key in row["using"]],
            "challenge": lean.challenge(header),
            "toolchain": row["toolchain"],
        }

    def check(self, binding, proof, *, toolchain):
        """Run the pinned paranoid comparator. Only its positive report can promote a proposal."""
        review = _Review(self.store)
        bound = typed(review.view, binding, _BINDING)
        header = _header(review.view, bound)
        review.require_current(bound["target"], bound["using"])
        candidate = lean.solution(header, len(bound["using"]), proof)
        solution = self.store.put_blob(candidate.encode())
        checked = comparator.verify(Path(toolchain), lean.challenge(header), candidate)
        fields = {
            **_verdict(checked, bound, solution, proof),
            "binding": binding,
            "term": self.store.put_blob(proof.encode()),
            "solution": solution,
            "snapshot": review.view.snapshot,
            "comparator": checked,
        }
        return self.store.add(_PROOF, self.study, fields, parents=[binding])

    def prove(self, target, proof, *, using, toolchain):
        return self.check(self.bind(target, using=using), proof, toolchain=toolchain)

    def replay(self, key, *, toolchain, snapshot=None, max_proofs=None, timeout=comparator.TIMEOUT):
        """Recheck a statement's proof history or one proof path without writing to the project.

        Check both result["ok"] (integrity) and result["live"]["supported"]
        (current support). A correctly reproduced rejection supplies no support.
        """
        require(nonempty(key), "Supply a statement or proof ID")
        return _replay(self.store, key, Path(toolchain), snapshot, max_proofs, timeout)

    def replay_all(self, *, toolchain, snapshot=None, max_proofs=None, timeout=comparator.TIMEOUT):
        """Check every science proof, including separate controls and unrelated statements."""
        return _replay(self.store, None, Path(toolchain), snapshot, max_proofs, timeout)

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
        review.view.require_complete()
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
        self.external_blockers = {
            k: [r["id"] for r in rows if "support" in r["required_for"] and r["id"] not in resolved]
            for k, rows in view.external.items()
        }
        self.external_blockers = {k: v for k, v in self.external_blockers.items() if v}
        if snapshot is not None:
            require(
                snapshot == view.snapshot,
                "Record inventory differs from the requested scientific snapshot",
                "snapshot_mismatch",
            )
            view.require_complete()
        self.changes = defaultdict(list)
        self.notes = defaultdict(list)
        self.paths = defaultdict(list)
        self.lean = lean_graph.Index(view)
        self.justifications = defaultdict(list)
        self.disputed = {
            key
            for key, items in view.challenges.items()
            if any(not view.dispositions[r["id"]] for r in items)
        }
        self.proofs = defaultdict(list)
        self.issues = {}
        self.issue_codes = {}
        self.objects = {}
        self.references = {}
        self.manifests = {}
        self.discredits = defaultdict(list)
        self._interpretations = None
        for row in view.by_kind[_DISCREDIT]:
            file = typed(view, row.get("file"), _FILE)
            occurrence, producer = _occurrence(view, file["artifact"])
            require(
                row.get("target") == occurrence
                and row.get("producer") == producer
                and row.get("propagation") == "occurrence/v1"
                and nonempty(row.get("reason"))
                and row["parents"] == sorted([occurrence, file["id"]]),
                "Invalid occurrence discredit",
                "corrupt",
            )
            self.discredits[row["target"]].append(row)
        for row in view.by_kind[_CHANGE]:
            target = row.get("target")
            require(target in row["parents"], "Invalid retraction", "corrupt")
            self.changes[target].append(row)
        for row in view.by_kind["note"]:
            for key in row["parents"]:
                self.notes[key].append(row)
        for row in view.by_kind[_PROOF]:
            key = row.get("binding")
            require(key in row["parents"], "Invalid proof binding", "corrupt")
            binding = view.records.get(key)
            if binding and binding["kind"] == _BINDING:
                target = binding.get("target")
                require(target in binding["parents"], "Invalid proof target", "corrupt")
                self.paths[target].append((binding, row))
        for row in view.by_kind[_JUSTIFICATION]:
            target = row["target"]
            require(target in row["parents"], "Invalid justification target", "corrupt")
            self.justifications[target].append(row)
            if "proof" in row:
                proof = view.records.get(row["proof"])
                if proof and proof["kind"] == lean_graph.PROOF:
                    self.paths[target].append((row, proof))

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
            for binding, verification in self.paths[key]:
                proof = self._proof(binding, verification)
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
        if not self.discredits:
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
            target = self.lean.objects[decl["project"]][decl["name"]]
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
            _file_bytes(self.view, row)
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
                and canonical({k: row[k] for k in expected}) == canonical(expected),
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
            capture.read_artifact(self.view, source)
            parents.append(source["id"])
            if "result" in citation:
                file = typed(self.view, citation["result"], _FILE)
                _same_scope(file, row["scope"])
                require(file["artifact"] == source["id"], "Different cited file result")
                parents.append(file["id"])
                refs.append(file["id"])
        require(row["parents"] == sorted(parents), "Statement references changed")
        return refs

    def interpretations(self):
        """Index every visible file Result by the occurrence it interprets."""
        if self._interpretations is None:
            index = defaultdict(list)
            for row in self.view.by_kind[_FILE]:
                try:
                    index[_occurrence(self.view, row["artifact"])[0]].append(row)
                except (Error, KeyError, TypeError):
                    continue  # Inspecting that record reports its own issue.
            self._interpretations = index
        return self._interpretations

    def discredited(self, artifact):
        if not self.discredits:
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
        for other in self.interpretations()[occurrence]:
            if other["id"] == row["id"]:
                continue
            try:
                same = _scope(other["scope"]) == scope
            except (Error, KeyError, TypeError):
                continue
            for change in self.changes.get(other["id"], []) if same else []:
                if change.get("replacement") != row["id"] and change["id"] not in acknowledged:
                    blocking.append({"file": other["id"], "change": change["id"]})
        return blocking

    def _interpretation(self, row):
        """Keep a relabel or reinterpretation from evading an earlier decision."""
        occurrence, producer = _occurrence(self.view, row["artifact"])
        for field, value in (("occurrence", occurrence), ("producer", producer)):
            require(
                field not in row or row[field] == value, f"File {field} differs from its source"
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

    def _proof(self, binding, row):
        result = {
            "id": row["id"],
            "binding": binding["id"],
            "using": [],
            "status": "unknown",
            "provenance": "recorded_receipts",
        }
        try:
            if row["kind"] == lean_graph.PROOF:
                result.update(
                    justification=binding["id"], reasoning=binding["reasoning"], using=row["using"]
                )
                self._inspect(binding)
                result.update(self.lean.verify(row, binding["target"]))
                return result
            using = binding["using"]
            require(
                isinstance(using, list) and all(isinstance(k, str) for k in using),
                "Invalid proof premises",
            )
            # Keep inspecting upstream history even if this receipt is damaged.
            result["using"] = using
            result.update(
                challenge=binding["challenge"],
                toolchain=binding["toolchain"],
                solution=row["solution"],
                term=row["term"],
            )
            _, _, term = _sources(self.view, binding, row)
            checked = row["comparator"]
            require(
                _verdict(checked, binding, row["solution"], term)
                == {"status": row["status"], "diagnostic": row["diagnostic"]},
                "Saved proof outcome differs from the comparator report",
            )
            if row["status"] == "rejected":
                result.update(status="rejected", diagnostic=row["diagnostic"])
            else:
                result["status"] = "accepted"
        except (Error, KeyError, TypeError, UnicodeDecodeError) as exc:
            result["diagnostic"] = str(exc)
        return result

    def path_live(self, proof, live, omitted=frozenset()):
        return (
            proof["id"] not in omitted
            and proof["id"] not in self.external_blockers
            and proof["id"] not in self.disputed
            and proof["status"] == "accepted"
            and live.issuperset(proof["using"])
            and ("justification" not in proof or proof["justification"] in live)
        )

    def _supported(self, omitted=frozenset()):
        # Least fixed point, starting without conclusions. A cycle cannot
        # sustain itself after the last independent proof loses a premise.
        live = set()
        if self.view.errors:
            return live  # An unreadable record could hide a withdrawal.
        pending = (
            set(self.objects)
            - self.changes.keys()
            - self.issues.keys()
            - omitted
            - self.disputed
            - self.external_blockers.keys()
        )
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
        require(not self.view.errors, "Incomplete scientific inventory", "corrupt")
        self._assess([target, *using])
        require(
            target not in self.changes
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
                "notes": self.notes[key],
            }
        require(kind in _ROLES, "Expected a scientific object")
        if key not in self.objects:
            self._assess([key])
        result = {
            **row,
            "role": _ROLES[kind],
            "status": "available",
            "changes": self.changes.get(key, []),
            "notes": self.notes[key],
            "usable": kind in _PREMISES and key in self.live,
            "snapshot": self.view.snapshot,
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
                if proof.get("justification") in self.disputed | self.changes.keys():
                    blocked.append(proof["justification"])
                if proof["id"] in self.disputed:
                    blocked.append(proof["id"])
                for selected in (key, proof["id"], proof.get("justification")):
                    blocked.extend(self.external_blockers.get(selected, []))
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
        if self.view.challenges.get(key):
            result["objections"] = self.view.disputes(key)
        if key in self.disputed:
            result["status"] = "disputed"
        if self.changes.get(key):
            replaced = any(change["replacement"] for change in self.changes[key])
            result["status"] = "superseded" if replaced else "retracted"
        if key in self.issues:
            result["issue"] = self.issues[key]
        if self.view.errors:
            result["unreadable_records"] = sorted(self.view.errors)
        return result

    def walk(self, key, forward=False, *, files=False, by_digest=False):
        """Orient proof paths by logical dependency, independent of record creation order."""
        view = self.view
        if not by_digest:
            view.get(key)
        dependencies = view.dependencies
        self.lean.link()
        for binding in view.by_kind[_BINDING]:
            dependencies[binding["id"]].discard(binding.get("target"))
        for target, paths in self.paths.items():
            dependencies[target].update(row["id"] for _, row in paths if row["kind"] == _PROOF)
        for target, justifications in self.justifications.items():
            for row in justifications:
                dependencies[row["id"]].discard(target)
                dependencies[target].add(row["id"])
        for row in view.by_kind[_DISCREDIT]:
            # A discredit applies to every use of its original artifact.
            dependencies[row["id"]].clear()
            dependencies[row["target"]].add(row["id"])
        for row in view.by_kind["external_file"]:
            dependencies[row["id"]].clear()
            dependencies[row["target"]].add(row["id"])
        for row in view.by_kind[_CHANGE]:
            dependencies[row["target"]].add(row["id"])
            dependencies[row["id"]].clear()
        if forward:
            consumers = defaultdict(set)
            for child, parents in dependencies.items():
                for parent in parents:
                    consumers[parent].add(child)
            view.consumers = consumers
        graph = view.walk(key, forward=forward, by_digest=by_digest)
        graph["external"] = [
            r for r in view.by_kind["external_file"] if r["id"] in graph["records"]
        ]
        graph["provenance"] = "recorded_receipts"
        self._assess(graph["records"])
        graph["objects"] = {
            item: self.status(item) for item in graph["records"] if item in self.objects
        }
        declarations = {
            item: view.records[item]
            for item in graph["records"]
            if view.records.get(item, {}).get("kind") == lean_graph.DECLARATION
        }
        if declarations:
            graph["declarations"] = declarations
            graph["agreements"] = [
                self.status(r["id"])
                for r in view.by_kind[lean_graph.AGREEMENT]
                if r["declaration"] in declarations
            ]
        return lineage.describe(view, graph, files=files)


def _selection(review, key):
    """Choose one root proof or all of them. Never prune upstream alternatives."""
    if key is None:
        review._assess(review.view.records)
        require(
            {p["id"] for proofs in review.proofs.values() for p in proofs}
            == {p["id"] for kind in (_PROOF, lean_graph.PROOF) for p in review.view.by_kind[kind]},
            "A proof is missing its scientific target or binding",
            "corrupt",
        )
        return None, []
    row = review.view.get(key)
    excluded = []
    if row["kind"] in {_PROOF, lean_graph.PROOF, _JUSTIFICATION}:
        choices = None
        if row["kind"] == _PROOF:
            binding = typed(review.view, row["binding"], _BINDING)
        elif row["kind"] == _JUSTIFICATION:
            binding = row
            require(binding["method"] == "lean", "Select a Lean proof justification")
            row = typed(review.view, binding["proof"], lean_graph.PROOF)
        else:
            d = review.view.get(row["declaration"])
            original = review.lean.objects[d["project"]][d["name"]]
            choices = [j for j in review.justifications[original] if j.get("proof") == key]
            require(choices, "Proof has no justification")
            binding = choices[0]
        target = binding["target"]
        excluded = [p["id"] for _, p in review.paths[target] if p["id"] != row["id"]]
        # A proof gate allows any live application of that proof to its original target.
        # A justification root requires just that application.
        selected = choices or [binding]
        review.paths[target] = [(candidate, row) for candidate in selected]
        review.justifications[target] = [j for j in selected if j["kind"] == _JUSTIFICATION]
    else:
        target = key
    typed(review.view, target, _STATEMENT)
    review._assess([target])
    return target, excluded


def _replay_one(review, proof, toolchain, timeout, runs):
    """Audit the original conditional theorem even if its application is now blocked."""
    view = review.view
    row = view.get(proof["id"])
    binding = view.get(proof["binding"])
    result = {
        "id": row["id"],
        "binding": binding["id"],
        "target": binding["target"],
        "using": proof["using"],
        "challenge": binding.get("challenge"),
        "solution": row.get("solution"),
        "term": row.get("term"),
        "recorded": row.get("status"),
        "fresh": None,
    }
    if row["kind"] == lean_graph.PROOF:
        return review.lean.replay(result, row, toolchain, timeout, runs)
    try:
        challenge, solution, term = _sources(view, binding, row)
    except (Error, KeyError, TypeError, UnicodeDecodeError) as exc:
        return {**result, "outcome": "unreplayable", "diagnostic": str(exc)}

    # Two receipts for identical files still get two independent comparisons
    # to the same fresh run. Never cache by a hash taken from a saved report.
    pair = digest(challenge.encode()), digest(solution.encode())
    if pair not in runs:
        try:
            runs[pair] = comparator.verify(toolchain, challenge, solution, timeout=timeout)
        except Error as exc:
            if exc.code not in ("lean_timeout", "lean_output_limit"):
                raise
            runs[pair] = exc
    checked = runs[pair]
    if isinstance(checked, Error):
        return {**result, "outcome": "inconclusive", "diagnostic": checked.code}

    verdict = _verdict(checked, binding, row["solution"], term)
    fresh = comparator.outcome(checked)
    result.update(fresh=verdict["status"], diagnostic=verdict["diagnostic"], checks=fresh["checks"])
    try:
        saved = comparator.outcome(row.get("comparator"))
    except Error:
        saved = None
    if row.get("status") != verdict["status"]:
        result["outcome"] = "changed_outcome"
    elif proof["status"] != verdict["status"] or canonical(saved) != canonical(fresh):
        result["outcome"] = "report_mismatch"
    else:
        result["outcome"] = "confirmed_" + verdict["status"]
    return result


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
            audit = audited[proof["id"], proof["binding"]]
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
            and audit["id"] not in after.external_blockers
            and audit["id"] not in after.disputed
            and audit["target"] in after.live
            and ("justification" not in audit or audit["justification"] in after.live)
            and not blocked,
        )


def _replay(store, key, toolchain, snapshot, max_proofs, timeout, *, resolved=()):
    require(
        type(timeout) is int and 1 <= timeout <= comparator.TIMEOUT,
        f"Lean timeout must be between 1 and {comparator.TIMEOUT} seconds",
        "invalid_argument",
    )
    before = _Review(store, snapshot, resolved=resolved)
    before.view.require_complete()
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
        (p["id"], p["binding"]): _replay_one(before, p, toolchain, timeout, runs)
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
        "toolchain": comparator.TOOLCHAIN,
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
    }
