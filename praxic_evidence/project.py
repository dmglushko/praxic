"""Translate public references at the boundary. The stored graph uses immutable IDs."""

from __future__ import annotations

import re
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import (
    bindings,
    dispatch,
    inspection,
    lean_drafts,
    lean_graph,
    lean_sandbox,
    science_lean,
    selection,
)
from .assessment import assess, report
from .inspection import EvidenceView
from .policy import Policy
from .pool import Pool, Task, WorkerClass
from .records import nonempty, require
from .science import _CHANGE, _DISCREDIT, _ROLES, Science, _Review
from .store import Error, canonical

_ID = re.compile("[0-9a-f]{64}")
_LABEL = "display_name"
_DETAILS = {"paths", "legend", "source", "evidence", "all"}


def _is_name(root):
    return isinstance(root, str) and not _ID.fullmatch(root)


def readout(result):
    return science_lean.readout(result.id if isinstance(result, Reading) else result)


def quantity(result):
    return science_lean.quantity(result.id if isinstance(result, Reading) else result)


@dataclass(frozen=True)
class Ref:
    project: Project = field(repr=False)
    id: str
    display_name: str | None = field(default=None, compare=False, kw_only=True)

    @property
    def record(self):
        return report(self.project._science[self.id])

    @property
    def scope(self):
        return self.record.get("scope")


class Artifact(Ref):
    """Bytes alone. An input of this type omits scoped interpretation."""


@dataclass(frozen=True)
class File(Ref):
    matches: tuple = field(default=(), compare=False, repr=False)
    reused: bool | None = field(default=None, compare=False, kw_only=True)
    occurrence: str | None = field(default=None, compare=False, kw_only=True)

    @property
    def artifact(self):
        return Artifact(self.project, self.record.artifact)

    def read_bytes(self, *, snapshot=None):
        return self.project._science.read_file(self.id, snapshot=snapshot)

    def provenance(self, *, snapshot=None):
        return self.project.provenance(self, snapshot=snapshot)


class Plan(Ref):
    def preview(self):
        return self.project.preview(self)

    def run(self, name, **options) -> Run:
        return self.project.launch(self, name, **options)

    def prepare_pool(self, name, *, directory=None) -> Pool:
        return self.project.prepare_pool(self, name, directory=directory)

    def open_pool(self, name) -> Pool:
        return self.project.open_pool(self, name)

    def history(self):
        return self.project.history(self)

    def configure(self, **options) -> Plan:
        return self.project.configure(self, **options)


@dataclass(frozen=True)
class Run(Ref):
    launch: dict | None = field(default=None, compare=False, repr=False, kw_only=True)

    def outputs(self, *, snapshot=None):
        return self.project.run_outputs(self, snapshot=snapshot)

    def file(self, node, output, *, scope=None) -> File:
        return self.project.run_file(self, node, output, scope=scope)

    def report(self):
        return self.project.run_report(self)


class Experiment(Ref):
    def manifest(self):
        return self.project.manifest(self)


class Statement(Ref):
    pass


class Assumption(Ref):
    pass


class Proof(Ref):
    pass


class Decision(Ref):
    pass


@dataclass(frozen=True)
class Retraction:
    root: Ref | str
    reason: str
    replacement: Ref | str | None = None


@dataclass(frozen=True)
class Discredit:
    root: File | str
    reason: str


class Reading(Ref):
    @property
    def value(self):
        return self.record.value

    def legend(self, *, snapshot=None):
        return self.project.legend(self, snapshot=snapshot)


class Selection(Ref):
    @property
    def order(self):
        return self.record.order

    @property
    def coverage(self):
        return self.record.coverage

    @property
    def members(self):
        row = self.record
        return {name: Reading(self.project, row.members[name]) for name in row.order}

    def __getitem__(self, name) -> Reading:
        return Reading(self.project, self.record.members[name])

    @property
    def slots(self):
        return self.record.get("slots", [])

    @property
    def groups(self):
        return self.record.get("groups", [])

    def legend(self, *, snapshot=None):
        return self.project.legend(self, snapshot=snapshot)


_TYPES = {
    "file_result": File,
    "artifact": Artifact,
    "result": Reading,
    "experiment_plan": Plan,
    "experiment": Experiment,
    "manager_run": Run,
    "science_statement": Statement,
    "science_assumption": Assumption,
    lean_graph.PROOF: Proof,
    "science_change": Decision,
    lean_graph.JUSTIFICATION: Decision,
    selection.KIND: Selection,
}


def _labels(view):
    names = {}
    for row in view.by_kind[_LABEL]:
        require(
            row["parents"] == [row["target"]] and nonempty(row["name"]),
            "Invalid display name",
            "corrupt",
        )
        names.setdefault(row["target"], []).append(row["name"])
    return names


class Lean:
    def __init__(self, project):
        self._p = project

    def export(self, directory, names=None, *, module="Praxic", targets=None, groups=None):
        return report(
            self._p._science.export_lean(
                directory,
                self._p._ids(names or {}),
                module=module,
                targets=self._p._ids(targets),
                groups=groups,
            )
        )

    def draft_session(self, directory, *, toolchain):
        """Reuse a disposable base build across adaptive checks in this Python process."""
        return lean_drafts.DraftSession(directory, toolchain=toolchain)

    def check_drafts(self, directory, candidates, *, toolchain):
        """Get compiler feedback on alternative modules without creating evidence."""
        with self.draft_session(directory, toolchain=toolchain) as session:
            return session.check_drafts(candidates)

    def import_project(
        self, path, *, toolchain, scope=None, targets=None, reasoning=None, record_failure=False
    ):
        result = self._p._science.import_lean(
            path,
            toolchain=toolchain,
            scope=scope,
            targets=self._p._ids(targets),
            reasoning=reasoning,
            record_failure=record_failure,
        )
        answer = report(result)
        if "project" in result:
            answer["project"] = self._p.get(result["project"])
            project = answer.project.record
            answer["targets"] = project.targets
            answer["details"] = {
                name: self._p._science[key]["info"] for name, key in result["declarations"].items()
            }
            answer["negations"] = {
                name: ids
                for name in result["proofs"]
                if (ids := lean_graph.negations(answer["details"][name], project.bindings))
            }
            for group in ("declarations", "statements", "proofs", "justifications", "assumptions"):
                answer[group] = {n: self._p.get(k) for n, k in result[group].items()}
        return answer

    def aliases(self, selection_id, *, prefix=None, snapshot=None):
        """Translate keyed slots and grouped members to legal Lean identifiers in stored order."""
        if prefix is None:
            prefix = f"v{self._p._id(selection_id)}_"
        require(
            isinstance(prefix, str) and re.fullmatch("[A-Za-z][A-Za-z0-9_]*", prefix),
            "Use a simple Lean name prefix",
        )
        row = selection.load(self._p._view(snapshot), self._p._id(selection_id))
        aliases = {key: f"{prefix}{i}" for i, key in enumerate(row["order"])}
        names = {aliases[key]: Reading(self._p, row["members"][key]) for key in row["order"]}
        groups = [
            {
                "key": g["key"],
                "members": {
                    col: [aliases[n] for n in group] for col, group in g["members"].items()
                },
            }
            for g in row.get("groups", ())
        ]
        return report({"names": names, "aliases": aliases, "groups": groups})

    def source(self, root, *, snapshot=None):
        return report(self._p._science.lean_source(self._p._id(root), snapshot=snapshot))

    def agree(self, declaration, result):
        return Ref(
            self._p, self._p._science.link_result(self._p._id(declaration), self._p._id(result))
        )


def _policy(value):
    if isinstance(value, dict):
        try:
            return Policy(**value)
        except TypeError as exc:
            raise Error("invalid_request", f"Invalid policy: {exc}") from exc
    require(value is None or isinstance(value, Policy), "Expected a policy")
    return value


class Project:
    def __init__(self, root, *, study="default"):
        self.root = Path(root).resolve()
        self._science = Science(self.root, study=study)
        self.lean = Lean(self)

    def _view(self, snapshot=None):
        view = EvidenceView(self._science.store)
        require(
            snapshot is None or snapshot == view.snapshot,
            "Record inventory differs from the requested snapshot",
            "snapshot_mismatch",
        )
        view.require_complete()
        return view

    def _id(self, obj):
        if isinstance(obj, Ref):
            require(obj.project.root == self.root, "Reference belongs to a different project")
            obj = obj.id
        require(
            isinstance(obj, str) and _ID.fullmatch(obj), "Supply a full immutable ID", "invalid_id"
        )
        return obj

    def _ids(self, value):
        if isinstance(value, dict):
            return {k: self._ids(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [self._ids(v) for v in value]
        return self._id(value) if isinstance(value, Ref) else value

    def snapshot(self):
        return self._view().snapshot

    def describe(self, operation=None):
        """List request arguments without opening the store or performing the operation."""
        from .protocol import describe

        return describe(self, operation)

    def find(self, query="", *, kind=None, snapshot=None):
        return self._find(self._view(snapshot), query, kind)

    @staticmethod
    def _find(view, query, kind=None):
        labels = _labels(view)
        rows = []
        candidates = view.by_kind[kind] if kind else view.records.scan()
        for row in candidates:
            key = row["id"]
            if not kind and row["kind"] == _LABEL:
                continue
            fields = {
                k: row[k]
                for k in (
                    "name",
                    "text",
                    "metric",
                    "case_id",
                    "run_id",
                    "engine",
                    "scope",
                    "project",
                    "declaration",
                )
                if k in row
            }
            if "declaration" in fields:
                fields["name"] = view.get(row["declaration"])["name"]
            item = {
                "id": key,
                "kind": row["kind"],
                "study": row["study"],
                "labels": sorted(labels.get(key, ())),
                **fields,
            }
            if any(query.casefold() in str(v).casefold() for v in item.values()):
                rows.append(item)
        return report({"snapshot": view.snapshot, "matches": rows})

    def label(self, root, name):
        key = self._id(root)
        require(
            nonempty(name) and not _ID.fullmatch(name), "Supply a display name distinct from IDs"
        )
        g = self._science
        return Ref(
            self, g.store.add(_LABEL, g.study, {"target": key, "name": name}, parents=[key])["id"]
        )

    def _lookup(self, root, view):
        if _is_name(root):
            found = self._find(view, root)
            matches = [r for r in found.matches if root in r.labels or r.get("name") == root]
            keys = {r.id for r in matches}
            # A theorem declaration, proof and statement can describe a single theorem.
            statements = [r for r in matches if r.kind == "science_statement"]
            if (
                len(statements) == 1
                and statements[0].get("declaration")
                and all(
                    r.id == statements[0].declaration
                    or (
                        r.kind in {"science_statement", lean_graph.PROOF}
                        and r.get("declaration") == statements[0].declaration
                    )
                    for r in matches
                )
            ):
                keys = {statements[0].id}
            require(keys, f"No exact display name {root!r}", "not_found")
            require(len(keys) == 1, f"Ambiguous name {root!r} matches {sorted(keys)}", "ambiguous")
            return keys.pop()
        return self._id(root)

    def get(self, root, *, snapshot=None, raw=False) -> Ref:
        """Use raw=True to inspect the saved record without relying on its source bytes."""
        require(type(raw) is bool, "raw must be a boolean")
        view = self._view(snapshot) if snapshot is not None or _is_name(root) else None
        key = self._lookup(root, view)
        row = view.get(key) if view is not None else self._science[key]
        cls = Ref if raw else _TYPES.get(row["kind"], Ref)
        if cls is Selection:
            selection.load(view if view is not None else self._view(), key)
        return cls(self, key, display_name=root if _is_name(root) else None)

    def file(self, root, *, snapshot=None) -> File:
        ref = self.get(root, snapshot=snapshot)
        require(isinstance(ref, File), "Expected a scoped file")
        return ref

    def _review_args(self, include, target, refutes, require_support, also):
        """Check shared arguments before opening a private copy of the inventory."""
        require(type(require_support) is bool, "Use boolean flags")
        require(
            isinstance(include, (str, tuple, list, set)), "Expected a list of review expansions"
        )
        names = include.split(",") if isinstance(include, str) else include
        require(
            all(isinstance(name, str) and name in _DETAILS for name in names),
            f"Choose expansions from {sorted(_DETAILS)}",
        )
        return {
            "details": _DETAILS if "all" in names else set(names),
            "target": self._id(target) if target is not None else None,
            "refutes": self._id(refutes) if refutes is not None else None,
            "require_support": require_support,
            "also": [self._id(k) for k in also],
        }

    def review(
        self,
        root,
        *,
        snapshot=None,
        target=None,
        refutes=None,
        include=(),
        require_support=False,
        also=(),
    ):
        """Inspect local evidence. A support gate rebuilds lookups from the pinned records."""
        options = self._review_args(include, target, refutes, require_support, also)
        key = self._id(root) if require_support or also else None
        source = self._verified(snapshot) if require_support else nullcontext(self)
        with source as project:
            view = project._view(snapshot)
            if key is None:
                key = self._lookup(root, view)
            answer = assess(view, key, pinned=snapshot is not None, **options)
        if _is_name(root):
            answer.update(display_name=root)
        return answer

    @contextmanager
    def _verified(self, snapshot):
        require(snapshot, "Supply the trusted inventory pin")
        with self._science.store.verified(snapshot) as checked:
            project = Project(self.root, study=self._science.study)
            project._science.store = checked
            yield project

    def verify(
        self,
        root,
        *,
        snapshot,
        target=None,
        refutes=None,
        include=(),
        require_support=False,
        require_fresh=False,
        also=(),
        toolchain=None,
        resolve=None,
        audit_external=False,
        handoff=False,
        timeout=lean_sandbox.TIMEOUT,
        max_proofs=None,
    ):
        """Verify a pinned finding, file Result, reading, selection or manager run."""
        require(
            all(type(flag) is bool for flag in (handoff, audit_external, require_fresh)),
            "Use boolean flags",
        )
        require(
            toolchain is None or isinstance(toolchain, Path) or nonempty(toolchain),
            "Supply a Lean toolchain path",
        )
        key = self._id(root)
        options = self._review_args(include, target, refutes, require_support, also)
        with self._verified(snapshot) as checked:
            from . import empirical

            view = checked._view(snapshot)
            paths = {self._id(k): v for k, v in (resolve or {}).items()}
            row = view.get(key)
            if row["kind"] in empirical.KINDS:
                require(
                    toolchain is None
                    and not handoff
                    and require_fresh is False
                    and timeout == lean_sandbox.TIMEOUT
                    and max_proofs is None
                    and target is None
                    and refutes is None
                    and not also,
                    "Proof, replay and package options require a statement or proof",
                )
                return empirical.verify(
                    view,
                    row,
                    details=options["details"],
                    require_support=require_support,
                    resolve=paths,
                    audit_external=audit_external,
                )
            if handoff:
                from .package import check

                check(checked, key, snapshot=snapshot)
            answer = assess(
                view,
                key,
                pinned=True,
                verify=True,
                require_fresh=require_fresh,
                lean=toolchain,
                resolve=paths,
                audit_external=audit_external,
                timeout=timeout,
                max_proofs=max_proofs,
                **options,
            )
        if handoff:
            answer.checked.append("handoff")
        return answer

    def status(self, root, *, snapshot=None):
        review = _Review(self._science.store, snapshot)
        key = self._lookup(root, review.view)
        return self._resolved(root, key, review.status(key))

    @staticmethod
    def _resolved(root, key, answer):
        if _is_name(root):
            answer.update(display_name=root, id=key)
        return report(answer)

    def trace(self, root, *, snapshot=None, files=False):
        review = _Review(self._science.store, snapshot)
        key = self._lookup(root, review.view)
        return self._resolved(root, key, review.walk(key, files=files))

    def impact(self, root, *, snapshot=None, files=False, by_digest=False):
        review = _Review(self._science.store, snapshot)
        key = self._id(root) if by_digest else self._lookup(root, review.view)
        return self._resolved(
            root, key, review.walk(key, forward=True, files=files, by_digest=by_digest)
        )

    def what_if(self, withdraw=(), *, digests=(), snapshot=None):
        return report(
            self._science.what_if(
                *(self._id(k) for k in withdraw), digests=digests, snapshot=snapshot
            )
        )

    def preview_change(self, change: Retraction | Discredit, *, snapshot):
        """Evaluate one exact decision in a private reconstruction of the pinned project."""
        from .research import decision_effects

        require(isinstance(change, (Retraction, Discredit)), "Supply a Retraction or Discredit")
        key = self._id(change.root)
        self._id(snapshot)
        g = self._science
        with g.store._simulation(snapshot) as scratch:
            before = _Review(scratch, snapshot)
            if isinstance(change, Retraction):
                replacement = (
                    self._id(change.replacement) if change.replacement is not None else None
                )
                kind = _CHANGE
                fields, parents = Science(scratch, study=g.study)._retraction(
                    key, change.reason, replacement
                )
            else:
                kind = _DISCREDIT
                fields, parents = bindings._discredit(before, key, change.reason)
            before._assess(before.view.records)
            candidate = scratch.add(kind, g.study, fields, parents=parents)
            return report(decision_effects(before, _Review(scratch), candidate))

    def capture(self, path, *, scope, origin=None, key=None, text=None) -> File:
        item = bindings.capture_file(
            self._science, path, scope=scope, origin=origin, key=key, text=text
        )
        return File(
            self,
            item["id"],
            tuple(item["matches"]),
            reused=item["reused"],
            occurrence=item["occurrence"],
        )

    def provenance(self, root, *, snapshot=None):
        return report(bindings.provenance(self._view(snapshot), self._id(root)))

    def reinterpret(self, root, *, scope, reason) -> File:
        return File(
            self, bindings.reinterpret(self._science, self._id(root), scope=scope, reason=reason)
        )

    def discredit(self, root, *, reason, snapshot=None):
        return Decision(
            self,
            bindings.discredit(self._science, self._id(root), reason=reason, snapshot=snapshot),
        )

    def plan(self, text, *, stages, scope, cwd, policy=None, jobs=None, stage_seconds=120) -> Plan:
        try:
            stages = [dispatch.Stage(**s) if isinstance(s, dict) else s for s in stages]
        except TypeError as exc:
            raise Error("invalid_request", f"Invalid stage: {exc}") from exc
        require(all(isinstance(s, dispatch.Stage) for s in stages), "Expected workflow stages")
        raw = [dispatch.Stage(s.id, self._ids(s.step), s.probes) for s in stages]
        plan = self._science.plan(
            text,
            stages=raw,
            scope=scope,
            cwd=cwd,
            jobs=jobs,
            policy=_policy(policy),
            stage_seconds=stage_seconds,
        )
        return Plan(self, plan.id)

    def pool_plan(
        self, text, *, tasks, scope, cwd, classes, allocation_limit, policy=None, **options
    ) -> Plan:
        """Save a native workflow with the same task and worker options as pool.prepare."""
        try:
            tasks = [Task.load(t) if isinstance(t, dict) else t for t in tasks]
            classes = [WorkerClass(**c) if isinstance(c, dict) else c for c in classes]
            require(all(isinstance(t, Task) for t in tasks), "Expected pool tasks")
            raw = [replace(t, step=self._ids(t.step)) for t in tasks]
            plan = self._science.pool_plan(
                text,
                tasks=raw,
                scope=scope,
                cwd=cwd,
                classes=classes,
                allocation_limit=allocation_limit,
                policy=_policy(policy),
                **options,
            )
        except TypeError as exc:
            raise Error("invalid_request", f"Invalid pool plan: {exc}") from exc
        return Plan(self, plan.id)

    def prepare_pool(self, root, name, *, directory=None) -> Pool:
        return self._plan(root).prepare_pool(name, directory=directory)

    def open_pool(self, root, name) -> Pool:
        return self._plan(root).open_pool(name)

    def publish_pool(self, directory, *, partial=False) -> Run:
        """Import an existing queue into its evidence project, without scheduling any work."""
        require(type(partial) is bool, "partial must be a boolean")
        pool = directory if isinstance(directory, Pool) else Pool(directory)
        result = pool.publish(self._science.store, partial=partial)
        return Run(self, result["id"])

    def _plan(self, root):
        return self._science.open_experiment(self._id(root))

    def preview(self, root):
        return report(bindings.preview(self._plan(root)))

    def history(self, root):
        return report(self._plan(root).history())

    def configure(
        self,
        root,
        *,
        jobs=None,
        stage_seconds=None,
        policy=None,
        allocation_limit=None,
        pool=None,
    ):
        """Derive a plan with new execution settings. A pool keeps its frozen materials.

        ``pool`` maps settings such as ``classes``, ``partitions``,
        ``slurm_memory``, ``slurm_mpi``, ``sharing`` and the study limits
        (``max_allocations``, ``max_compute_seconds``, ``max_storage_bytes``,
        ``max_tasks``, ``max_attempts``) to replacement values.
        """
        plan = self._plan(root).configure(
            jobs=jobs,
            allocation_limit=allocation_limit,
            stage_seconds=stage_seconds,
            policy=_policy(policy),
            pool=pool,
        )
        return Plan(self, plan.id)

    def launch(
        self, root, name, *, env=None, timeout=bindings.LAUNCH_TIMEOUT, directory=None
    ) -> Run:
        receipt = bindings.launch_report(
            self._plan(root), name, env=env, timeout=timeout, directory=directory
        )
        return Run(self, receipt["id"], launch=report(receipt))

    def run_report(self, run):
        return report(dispatch.inspect_run(self._science.store, self._id(run)))

    def run_outputs(self, run, *, snapshot=None):
        """List declared outputs and historical binding IDs without creating a File."""
        view = self._view(snapshot)
        key = self._id(run)
        nodes = dispatch.inspect_run(view, key)["nodes"]
        bound = {}
        for row in view.by_kind["file_result"]:
            if row.get("run") == key:
                source = tuple(row.get(k) for k in ("node", "output", "artifact"))
                if all(nonempty(part) for part in source):
                    bound.setdefault(source, []).append(row["id"])
        outputs = [
            {
                "node": node,
                "output": output,
                "artifact": artifact,
                "sha256": view.get(artifact)["blob"],
                "bindings": sorted(bound.get((node, output, artifact), [])),
            }
            for node, task in sorted(nodes.items())
            for output, artifact in sorted(task["outputs"].items())
        ]
        return report({"snapshot": view.snapshot, "run": key, "outputs": outputs})

    def run_file(self, run, node, output, *, scope=None) -> File:
        key = self._id(run)
        if scope is None:
            from .experiments import run_plans

            plans = run_plans(self._science.store, [key])
            require(len(plans) == 1, "Supply the scope for a run without a saved plan")
            scope = self._science[plans[0]]["scope"]
        return File(self, bindings.run_file(self._science, key, node, output, scope=scope))

    def experiment(self, manifest, *, text, scope):
        return Experiment(self, self._science.experiment(manifest, text=text, scope=scope))

    def from_runs(self, runs, *, node, output, text, scope):
        return Experiment(
            self,
            self._science.from_runs(
                [self._id(r) for r in runs], node=node, output=output, text=text, scope=scope
            ),
        )

    def manifest(self, root):
        return report(self._science.manifest(self._id(root)))

    def _selection_source(self, source, expected_sha256):
        key = self._id(source)
        if expected_sha256 is not None:
            row = self._science[key]
            require(
                expected_sha256 == (row.get("sha256") or row.get("manifest")),
                "Selected source differs from the trusted digest",
                "digest_mismatch",
            )
        return key

    def preview_selection(
        self, source, *, fields, case=None, csv=None, snapshot=None, expected_sha256=None
    ):
        return report(
            selection.preview(
                self._view(snapshot),
                self._selection_source(source, expected_sha256),
                fields=fields,
                case=case,
                csv=self._ids(csv),
            )
        )

    def select(self, source, *, fields, case=None, csv=None, expected_sha256=None) -> Selection:
        item = selection.select(
            self._science,
            self._selection_source(source, expected_sha256),
            fields=fields,
            case=case,
            csv=self._ids(csv),
        )
        return Selection(self, item["id"])

    def legend(self, root, *, snapshot=None, raw=False):
        require(type(raw) is bool, "raw must be a boolean")
        view = self._view(snapshot)
        key = self._id(root)
        if view.get(key)["kind"] == "result":
            return report(selection.legend(view, key))
        require(view.get(key)["kind"] == selection.KIND, "Expected a reading or selection")
        row = view.get(key) if raw else selection.load(view, key)
        return report({n: selection.legend(view, row["members"][n]) for n in row["order"]})

    def read_file(self, root, *, snapshot=None):
        return self.file(root, snapshot=snapshot).read_bytes(snapshot=snapshot)

    def state(self, text, proposition, *, scope, language="lean"):
        return Statement(
            self, self._science.hypothesis(text, proposition, scope=scope, language=language)
        )

    def assume(self, text, proposition, *, scope, language="lean"):
        return Assumption(
            self,
            self._science.assume(text, proposition, scope=scope, language=language),
        )

    def justify(self, target, *, proof, reasoning):
        return Decision(
            self,
            self._science.justify(self._id(target), theorem=self._id(proof), reasoning=reasoning),
        )

    def reference(self, text, *, scope, locator, result=None, source=None):
        return Ref(
            self,
            self._science.reference(
                text,
                scope=scope,
                locator=locator,
                source=source,
                result=self._id(result) if result is not None else None,
            ),
        )

    def note(self, text, *, about=()):
        return Ref(self, self._science.note(text, about=[self._id(k) for k in about]))

    def accept(self, assumption, *, reasoning):
        return Decision(self, self._science.accept(self._id(assumption), reasoning=reasoning))

    def support(self, assumption, *, evidence, reasoning):
        require(evidence, "Use accept for an explicit trust decision")
        return Decision(
            self,
            self._science.support(
                self._id(assumption), evidence=[self._id(k) for k in evidence], reasoning=reasoning
            ),
        )

    def retract(self, root, *, reason, replacement=None, snapshot=None):
        return Decision(
            self,
            self._science.retract(
                self._id(root),
                reason=reason,
                snapshot=snapshot,
                replacement=self._id(replacement) if replacement is not None else None,
            ),
        )

    def draft(self, decision, assumption):
        """Copy an earlier justification for editing. A draft grants no support."""
        prior = self._science[self._id(decision)]
        candidate = self._science[self._id(assumption)]
        require(
            prior["kind"] == lean_graph.JUSTIFICATION
            and prior["method"] in {"trust", "evidence"}
            and candidate["kind"] == "science_assumption",
            "Select a premise decision and assumption",
        )
        require(canonical(prior["scope"]) == canonical(candidate["scope"]), "Use the same scope")
        require(
            self.status(prior["id"]).status == "available",
            "Cannot copy an inactive justification",
            "inactive_decision",
        )
        fields = {
            "copied_from": prior["id"],
            "target": candidate["id"],
            "evidence": prior["evidence"],
            "reasoning": prior["reasoning"],
        }
        return Ref(
            self,
            self._science.store.add(
                "decision_draft",
                self._science.study,
                fields,
                parents=[prior["id"], candidate["id"]],
            )["id"],
        )

    def object(self, root, *, reason):
        return Decision(self, self._science.object(self._id(root), reason=reason))

    def resolve(self, objection, *, reason):
        return Decision(self, self._science.resolve(self._id(objection), reason=reason))

    def external(self, root, *, name, required_for=(), path=None, sha256=None, size=None):
        key = self._id(root)
        row = self._science[key]
        require(
            row["kind"] in (_ROLES.keys() | {lean_graph.PROOF}) - {"note"}
            or (row["kind"] == "manager_run" and list(required_for) == ["reproduce"]),
            "Attach an external to a scientific dependency",
        )
        require(
            nonempty(name)
            and isinstance(required_for, (list, tuple))
            and set(required_for) <= inspection.ACTIONS,
            "Invalid use for an external file",
        )
        if path is not None:
            require(sha256 is None and size is None, "Supply a path or a digest and size")
            sha256, size = inspection.file_identity(path)
        require(
            isinstance(sha256, str) and _ID.fullmatch(sha256) and type(size) is int and size >= 0,
            "Supply SHA-256 and size in bytes",
        )
        fields = {
            "target": key,
            "name": name,
            "sha256": sha256,
            "size": size,
            "required_for": sorted(set(required_for)),
        }
        g = self._science
        return Ref(self, g.store.add(inspection.EXTERNAL, g.study, fields, parents=[key])["id"])

    def prove(self, target, proof, *, using=(), toolchain):
        """Check one Lean term proving ``target`` from the ordered premises ``using``.

        Returns the Lean proof, or a rejected or inconclusive attempt with Lean's diagnostics.
        """
        result = self._science.prove(
            self._id(target), proof, using=[self._id(k) for k in using], toolchain=toolchain
        )
        if result["status"] != "accepted":
            return report(result)
        return Proof(self, result["id"])

    def proof_source(self, target, proof, *, using=()):
        """Show the Lean module ``prove`` would compile, without writing or running Lean."""
        return report(
            self._science.proof_source(self._id(target), proof, using=[self._id(k) for k in using])
        )

    def _export_ids(self, roots):
        require(isinstance(roots, (list, tuple)) and roots, "Supply file or selection IDs")
        keys = sorted(self._id(root) for root in roots)
        require(len(keys) == len(set(keys)), "Supply distinct IDs")
        return keys

    def preview_export(self, roots, *, snapshot, self_contained=False):
        """Check evidence and report exact transfer sizes and metadata exposure."""
        from .transfer import preview

        keys = self._export_ids(roots)
        with self._verified(snapshot) as checked:
            return preview(checked._view(snapshot), keys, self_contained)

    def export_evidence(self, roots, destination, *, snapshot, self_contained=False):
        """Write checked files and selection sources to a fresh directory."""
        from .transfer import export

        return export(self, self._export_ids(roots), destination, snapshot, self_contained)

    def verify_export(self, roots, directory, *, snapshot, require_support=False):
        """Compare a lightweight export with the pinned project and independently supplied IDs."""
        from .transfer import verify_export

        keys = self._export_ids(roots)
        with self._verified(snapshot) as checked:
            return verify_export(checked._view(snapshot), keys, directory, require_support)

    @staticmethod
    def verify_bundle(roots, directory, *, snapshot, require_support=False):
        """Verify without reading a source project."""
        from .transfer import verify_bundle

        return verify_bundle(roots, directory, snapshot=snapshot, require_support=require_support)

    def pack(self, root, destination, *, snapshot):
        from .package import pack

        return pack(self, self._id(root), destination, snapshot=snapshot)

    def check_handoff(self, root, *, snapshot):
        from .package import check

        with self._verified(snapshot) as checked:
            return check(checked, self._id(root), snapshot=snapshot)

    def diff(self, before, after, *, snapshot=None):
        from .differences import compare

        return compare(self._view(snapshot), self._id(before), self._id(after))

    def reproduce(
        self,
        run,
        destination,
        *,
        snapshot,
        name,
        selections=(),
        resolve=None,
        timeout=bindings.LAUNCH_TIMEOUT,
        slurm=None,
    ):
        """Rerun a saved plan freshly on a scratch copy and compare its outputs.

        Local workers run the copy unless ``slurm={"directory": queue}`` asks
        for Slurm jobs that read a shared queue. The copy's database stays
        local. ``timeout`` bounds the local launcher or the Slurm follow loop.
        """
        from .differences import reproduce

        # A sender's index must not hide an external prerequisite before launch.
        with self._verified(snapshot) as checked:
            return reproduce(
                checked,
                self._id(run),
                destination,
                snapshot,
                name,
                [self._id(s) for s in selections],
                {self._id(k): v for k, v in (resolve or {}).items()},
                timeout=timeout,
                slurm=slurm,
            )

    def request(self, request):
        from .protocol import execute

        return execute(self, request)
