"""Offline empirical verification on an independently reconstructed inventory."""

from . import bindings, capture, dispatch, experiments, flow_cache, selection
from .assessment import SCHEMA, GateError, _evidence, _fail, _judge_external, report
from .inspection import EXTERNAL, check_external
from .records import require, typed
from .science import _DECISIONS, _occurrence, _Review
from .store import Error

KINDS = {"result", "file_result", selection.KIND, "manager_run"}


class _Check(_Review):
    """Keep provenance traversal independent of support and cache eligibility."""

    def __init__(self, view):
        super().__init__(view)
        self.members = set()
        self.runs = {}
        self.requests = {}
        self.artifacts = {}
        self.hits = {}
        self.pending = []

    def _inspect(self, row):
        if row["id"] in self.members:
            # selection.load already checked each complete Result and its parents.
            return row["parents"]
        try:
            return super()._inspect(row)
        except Error as exc:
            if exc.code not in _DECISIONS:
                raise
            # A blocked interpretation still needs all its plan and input checks.
            self.issues[row["id"]] = str(exc)
            self.issue_codes[row["id"]] = exc.code
            if row["kind"] == experiments.KIND:
                return experiments.inspect_plan(self.view, row)
            if row["kind"] == "file_result" and "run" in row:
                return experiments.run_plans(self.view, [row["run"]])
            if row["kind"] == "experiment" and "table" in row:
                return experiments.run_plans(self.view, self.view.get(row["table"])["runs"])
            return []

    def run(self, key):
        if key in self.runs:
            return
        run = dispatch.inspect_run(self.view, key)
        nodes = {}
        for name, node in sorted(run["nodes"].items()):
            nodes[name] = {
                k: node.get(k) for k in ("request", "producer", "execution", "cached", "outputs")
            }
            for field in ("request", "producer"):
                if node.get(field):
                    self.request(node[field])
            self.pending.extend(node["outputs"].values())
            if node.get("result"):
                result = typed(self.view, node["result"], "step_result")
                if result["hit"]:
                    self.hit(result["hit"])
        self.runs[key] = {"nodes": nodes, "status": run.get("status", "succeeded")}

    def hit(self, key):
        if key not in self.hits:
            hit = typed(self.view, key, "cache_hit")
            flow_cache.verify_hit(self.view, hit)
            self.request(hit["request"])
            self.hits[key] = {
                k: hit[k] for k in ("binding", "request", "execution", "cache_name", "drift")
            }

    def request(self, key):
        if key in self.requests:
            return
        row = typed(self.view, key, "request")
        paths = set()
        for entry in [*row["code"], *row["inputs"]]:
            path, sha = entry["path"], entry["blob"]
            require(path not in paths, f"Duplicate staged path {path}", "input_mismatch")
            paths.add(path)
            if sha not in self.view.checked:
                self.view.blob_size(sha)
            if "artifact" in entry:
                artifact = typed(self.view, entry["artifact"], "artifact")
                require(
                    artifact["id"] in row["parents"] and artifact["blob"] == sha,
                    f"Staged input {path} differs from its artifact at {key}",
                    "input_mismatch",
                )
                self.pending.append(artifact["id"])
        self.requests[key] = {"inputs": row["inputs"], "code": row["code"]}

    def provenance(self):
        while self.pending:
            key = self.pending.pop()
            if key in self.artifacts:
                continue
            row = typed(self.view, key, "artifact")
            capture.verify_artifact(self.view, row)
            occurrence, producer = _occurrence(self.view, key)
            entry = {"occurrence": occurrence, "producer": producer, "sha256": row["blob"]}
            if row["origin"] == "reused":
                self.hit(row["hit"])
                entry["hit"] = row["hit"]
                self.pending.append(occurrence)
            if producer:
                execution = typed(self.view, producer, "execution")
                request = typed(self.view, execution["request"], "request")
                if "worker" in execution:
                    dispatch._worker(self.view, execution, request)
                self.request(request["id"])
                entry["request"] = request["id"]
                entry["original_producer"] = bindings._producer(self.view, producer)
            self.artifacts[key] = entry

    def inspect(self, row, item):
        key = row["id"]
        if row["kind"] == selection.KIND:
            group = selection.load(self.view, key)
            self.members.update(group["members"].values())
            item["source"] = group["source"]
            item["coverage"] = group["coverage"]
            item["readings"] = [
                {"alias": alias, **self.view.get(group["members"][alias])}
                for alias in group["order"]
            ]
            item["measurements"] = "verified"
            item["checked"].append("selection_members")
            if group["coverage"].get("roster"):
                item["checked"].append("csv_roster")
            roots = group["parents"]
        elif row["kind"] == "manager_run":
            self.run(key)
            roots = experiments.run_plans(self.view, [key])
        else:
            roots = [key]
        self._assess(roots)
        for obj, record in self.objects.items():
            code = self.issue_codes.get(obj)
            if code and code not in _DECISIONS:
                raise Error(code, f"{obj}: {self.issues[obj]}")
            if record["kind"] == experiments.KIND:
                self.pending.extend(
                    parent
                    for parent in record["parents"]
                    if self.view.get(parent)["kind"] == "artifact"
                )
            if record["kind"] == "file_result":
                self.pending.append(record["artifact"])
                if "run" in record:
                    self.run(record["run"])
            if record["kind"] == "experiment":
                if "table" in record:
                    for run in self.view.get(record["table"])["runs"]:
                        self.run(run)
                else:
                    self.pending.append(record["artifact"])
        self.provenance()
        item.update(
            integrity="verified",
            provenance="verified",
            runs=self.runs,
            requests=self.requests,
            artifacts=self.artifacts,
            reuse=self.hits,
        )
        if row["kind"] == "result":
            # _Review re-extracts this reading and visits its own parents. A
            # selection that happens to include it is outside this check.
            item.update(
                reading=row,
                value=row["value"],
                source=selection.legend(self.view, key)["source"],
                dependencies=self.references[key],
                measurements="verified",
            )
            item["checked"].append("reading_value")
            if item["source"].get("roster"):
                item["checked"].append("csv_roster")
        if row["kind"] == "file_result":
            item.update(artifact=row["artifact"], **self.artifacts[row["artifact"]])
        item["checked"].extend(["linked_bytes", "artifact_provenance"])
        if self.runs:
            item["checked"].append("run_receipts")
        if self.requests:
            item["checked"].append("staged_inputs")
        if self.hits:
            item["checked"].append("cache_hits")

    def support(self, row, item, resolve):
        ids = {*self.objects, *self.runs, *self.artifacts, row["id"]}
        external = {r["id"] for r in self.view.related_many(EXTERNAL, ids)}
        require(set(resolve) <= external, "Unexpected external ID outside the selected evidence")
        outcomes = check_external(self.view, resolve)
        if outcomes:
            resolved = {k for k, v in outcomes.items() if v == "verified"}
            for key in ids:
                self.external_blockers[key] = [
                    k for k in self.external_blockers[key] if k not in resolved
                ]
            self.live = self._supported()
        item["missing_external"] = {
            k: self.external_blockers[k] for k in sorted(ids) if self.external_blockers[k]
        }
        for key in sorted(self.objects.keys() - self.live):
            state = self.status(key)
            item["blockers"].append(
                {
                    k: state[k]
                    for k in ("id", "kind", "status", "changes", "objections", "issue")
                    if k in state
                }
            )
        if row["kind"] == "manager_run":
            status = self.runs[row["id"]]["status"]
            if status != "succeeded":
                item["blockers"].append({"id": row["id"], "status": status})
            for key in sorted(self.artifacts):
                if changes := self.discredits[key]:
                    item["blockers"].append(
                        {
                            "id": key,
                            "status": "occurrence_discredited",
                            "changes": changes,
                        }
                    )
        item["supported"] = not item["blockers"] and not item["missing_external"]
        item["support"] = "supported" if item["supported"] else "unsupported"
        item["checked"].append("current_support")
        return ids, outcomes


def verify(view, row, *, details=(), require_support=False, resolve=None, audit_external=False):
    require(view.records.verified_pin, "Supply a verified inventory")
    require(type(audit_external) is bool, "Use boolean flags")
    check = _Check(view)
    item = {
        "schema": SCHEMA,
        "operation": "verify",
        "root": row["id"],
        "kind": row["kind"],
        "snapshot": view.snapshot,
        "pinned": True,
        **view.notice(),
        "scope": row.get("scope"),
        "integrity": "unconfirmed",
        "reproduction": "not_run",
        "provenance": "unconfirmed",
        "measurements": "unconfirmed"
        if row["kind"] in {"result", selection.KIND}
        else "not_requested",
        "support": "unconfirmed",
        "supported": False,
        "blockers": [],
        "checked": ["record_inventory"],
        "not_run": ["lean", "numerical_reproduction"],
        "requirement": "supported" if require_support else None,
        "causes": [],
        "exit_code": 0,
    }
    if row["kind"] == "result":
        item["not_run"].extend(["selection_members", "selection_order", "group_coverage"])
    try:
        check.inspect(row, item)
    except (Error, AttributeError, KeyError, TypeError, ValueError, IndexError) as exc:
        code = getattr(exc, "code", "corrupt")
        if view.failures and code not in {"unsafe_path", "io_error"}:
            code = (
                "missing_evidence"
                if set(view.failures.values()) == {"missing"}
                else "digest_mismatch"
            )
        incomplete = code in {"archived_engine", "io_error"}
        item["integrity"] = "incomplete" if incomplete or code == "missing_evidence" else "failed"
        _fail(item, 4 if incomplete else 5, code, message=str(exc))
        ids, outcomes = set(check.objects) | {row["id"]}, {}
    else:
        ids, outcomes = check.support(row, item, resolve or {})
        if require_support and not item["supported"]:
            if item["missing_external"]:
                _fail(item, 4, "external_required")
            _fail(item, 3, "unsupported", target=row["id"])
    item["evidence"] = _evidence(check, ids, outcomes, "evidence" in details)
    _judge_external(item, outcomes, audit_external)
    answer = report(item)
    if answer.exit_code:
        raise GateError(answer)
    return answer
