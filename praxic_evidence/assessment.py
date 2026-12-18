"""One statement or proof review. Reading a receipt never invokes a prover."""

from pathlib import Path

from . import comparator, lean_graph, lineage, research
from .inspection import check_external
from .records import require
from .science import _DECISIONS, _apply_replay, _replay, _Review, _selection, _support_summary
from .store import Error

SCHEMA = "praxic/1"
DETAILS = {"paths", "legend", "source", "evidence", "all"}


class Report(dict):
    """JSON data with attribute access for interactive Python use."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def report(value):
    if isinstance(value, dict):
        return Report({k: report(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return [report(v) for v in value]
    return value


class GateError(Error):
    """A completed assessment whose requirements failed. Keep the entire report."""

    def __init__(self, result):
        self.result = result
        self.exit_code = result["exit_code"]
        super().__init__("gate_failed", ", ".join(item["code"] for item in result["causes"]))


def _source(review, proof):
    if "declaration" in proof:
        return review.lean.source(proof["id"])
    binding = review.view.get(proof["binding"])
    row = review.view.get(proof["id"])
    return {
        "challenge": review.view.blob(binding["challenge"]).decode(),
        "solution": review.view.blob(row["solution"]).decode(),
        "solution_sha256": row["solution"],
    }


def _closure(review, direct, active):
    """Walk a proof DAG without multiplying out alternative justifications."""
    seen, pending = set(), list(direct)
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        pending.extend(review.references.get(key, ()))
        for link in review.justifications.get(key, ()):
            if not active or link["id"] in review.live:
                pending.extend(link.get("evidence", ()))
        for proof in review.proofs.get(key, ()):
            if not active or review.path_live(proof, review.live):
                pending.extend(proof["using"])
    return sorted(k for k in seen if review.objects.get(k, {}).get("kind") == "result")


def _routes(review, target, details):
    out = []
    for path in review.status(target)["proofs"]:
        ordinary = review.view.get(path["id"])["kind"] == lean_graph.PROOF
        route = {
            "proof": path["id"],
            "target": target,
            "binding": path["binding"],
            "checker": "lean_project" if ordinary else "comparator",
            "provenance": "recorded_receipts",
            "outcome": path["status"],
            "current": path["current"],
            "blocked_by": path["blocked_by"],
            "direct": path["using"],
            "usage": "elaborated" if ordinary else "declared_premises",
        }
        for field in (
            "name",
            "conditions",
            "foundations",
            "negates",
            "axioms",
            "file",
            "range",
            "reasoning",
            "diagnostic",
            "declaration",
            "justification",
        ):
            if field in path:
                route[field] = path[field]
        if "paths" in details or "legend" in details:
            route["readings"] = _closure(review, path["using"], path["current"])
            route["direct_readings"] = sorted(set(path["using"]).intersection(route["readings"]))
            route["transitive_readings"] = sorted(set(route["readings"]) - set(path["using"]))
            if path["status"] != "unknown":
                route["reading_roles"] = lean_graph.usage(review.view, path["id"], review.lean)
        if "source" in details:
            try:
                route["source"] = _source(review, path)
            except (Error, KeyError, UnicodeError) as exc:
                route["source_error"] = str(exc)
        out.append(route)
    return out


def _legend(review):
    from . import bindings, selection

    result, sources = [], {}
    for key, row in sorted(review.objects.items()):
        if row["kind"] != "result":
            continue
        try:
            item = selection.legend(review.view, key)
        except (Error, KeyError) as exc:
            item = {**row, "issue": str(exc)}
        item.update(item.get("metadata", {}))
        item.update(status=review.status(key)["status"])
        for attr in ("unit", "scale", "rounding"):
            item.setdefault(attr, None)
        source = row.get("file") or row["experiment"]
        item["source_id"] = source
        if source not in sources:
            ref = review.view.get(source)
            try:
                if "file" in row:
                    sources[source] = bindings.provenance(review.view, source)
                elif "table" in ref:
                    table = review.view.get(ref["table"])
                    sources[source] = {
                        "table": ref["table"],
                        "runs": table["runs"],
                        "projection": table["projection"],
                        "provenance": review._document(ref)["provenance"],
                    }
                else:
                    sources[source] = {"manifest": ref["manifest"], "artifact": ref["artifact"]}
            except (Error, KeyError, ValueError) as exc:
                sources[source] = {"issue": str(exc)}
        result.append(item)
    return result, sources


def _evidence(review, ids, outcomes, detailed):
    view = review.view
    external = [
        {**r, "status": outcomes.get(r["id"], "unexamined")}
        for key in sorted(ids)
        for r in view.external.get(key, ())
    ]
    files = []
    if view.failures or detailed:
        for ref in lineage.references(view, view.records):
            sha = ref["digest"]
            if sha in view.failures or (detailed and sha in view.checked):
                files.append({**ref, "state": view.failures.get(sha, "verified")})
    data = {
        "verified_blobs": len(view.checked),
        "issues": dict(review.issues),
        "failed_blobs": dict(view.failures),
        "external": external,
        "issue_codes": dict(review.issue_codes),
        "unchecked_archive": "Other records and blobs may exist outside the selected dependencies",
        "extent": "selected dependencies",
        "files": files,
    }
    if any(f["role"] == "output" and f["state"] != "verified" for f in files):
        data["requirement"] = (
            "Selecting a workflow output validates its entire producing run. "
            "Missing or damaged sibling outputs block that dependency."
        )
    if detailed:
        data["verified_digests"] = sorted(view.checked)
        data["unexamined_digests"] = sorted(
            {r["digest"] for r in lineage.references(view, view.records)}
            - view.checked
            - view.failures.keys()
        )
    return data


def _inspect(store, key, pin, details, outcomes, *, replay=None):
    review = _Review(
        store, pin, resolved={k for k, state in outcomes.items() if state == "verified"}
    )
    view = review.view
    view.require_complete()
    target, excluded = _selection(review, key)
    state = review.status(target)
    paths = _routes(review, target, details)
    all_proofs = [p for paths_for_target in review.proofs.values() for p in paths_for_target]
    ids = set(review.objects) | {p["id"] for p in all_proofs}
    ids.update(r["artifact"] for r in review.objects.values() if "artifact" in r)
    result = {
        "schema": SCHEMA,
        "root": key,
        "target": target,
        "snapshot": view.snapshot,
        "scope": state["scope"],
        "text": state["text"],
        "proposition": state["proposition"],
        "provenance": "recorded_receipts",
        "toolchain": comparator.TOOLCHAIN,
        "support": state["status"],
        "supported": target in review.live,
        "deduction": state["deduction"],
        "paths": paths,
        "excluded_siblings": excluded,
        "attempts": [
            {k: r[k] for k in ("id", "code", "status", "diagnostics", "targets")}
            for r in view.by_kind[lean_graph.ATTEMPT]
            if target in r["parents"]
        ],
        "assumptions": [],
        "blockers": [],
        "references": [
            row for row in review.objects.values() if row["kind"] == "science_reference"
        ],
        "decisions": [],
        "drafts": [
            {
                **draft,
                "status": "draft",
                "grants_support": False,
                "source_withdrawn": bool(review.changes.get(draft["copied_from"])),
            }
            for draft in view.by_kind["decision_draft"]
            if draft["target"] in ids
        ],
        "checked": ["recorded_receipts", "linked_evidence"],
        "not_run": ["lean", "numerical_reproduction"],
        "next": [],
        "context": [
            note
            for name in sorted(ids)
            for note in review.notes.get(name, ())
            if name == min(ids.intersection(note["parents"]))
        ],
    }
    for obj, row in sorted(review.objects.items()):
        if row["kind"] == "science_justification":
            decision = review.status(obj)
            decision.pop("usable", None)  # A decision is not itself a premise.
            decision["current"] = obj in review.live and row["target"] in review.live
            result["decisions"].append(decision)
        if row["kind"] == "science_assumption":
            a = review.status(obj)
            result["assumptions"].append(
                {
                    k: a[k]
                    for k in (
                        "id",
                        "text",
                        "scope",
                        "proposition",
                        "status",
                        "usable",
                        "citation",
                        "requires_decision",
                        "justifications",
                        "changes",
                        "objections",
                    )
                    if k in a
                }
            )
            result["assumptions"][-1]["legacy_trust"] = (
                "declaration" not in a
                and not a.get("requires_decision")
                and not a.get("justifications")
            )
        if obj not in review.live:
            status = review.status(obj)
            result["blockers"].append(
                {
                    k: status[k]
                    for k in ("id", "kind", "status", "changes", "objections", "issue")
                    if k in status
                }
            )
    for proof in all_proofs:
        if proof["id"] in review.disputed:
            result["blockers"].append(
                {"id": proof["id"], "status": "disputed", "objections": view.disputes(proof["id"])}
            )
    if "paths" in details or "source" in details:
        result["upstream"] = {
            k: {
                "text": view.get(k)["text"],
                "proposition": view.get(k)["proposition"],
                "paths": _routes(review, k, details),
            }
            for k in sorted(review.proofs)
            if k != target
        }
    if "legend" in details:
        result["symbols"] = research.symbols(review, target)
        result["symbols"]["groups"] = [
            {
                "proof": p["proof"],
                "name": name,
                "shape": group["shape"],
                "objects": group["objects"],
            }
            for p in paths
            for name, group in p.get("reading_roles", {}).get("groups", {}).items()
            if group["role"] == "group" and "type" in group["paths"]
        ]
        result["legend"], result["sources"] = _legend(review)
        readings = {r["id"] for r in result["legend"]}
        result["selections"] = [
            {
                "id": r["id"],
                "source": r["source"],
                "coverage": r["coverage"],
                "members": [
                    {"alias": name, "id": r["members"][name]}
                    for name in r["order"]
                    if r["members"][name] in readings
                ],
                "role": "context",
            }
            for r in view.by_kind["science_selection"]
            if readings.intersection(r["parents"])
        ]
        for row in review.objects.values():
            if row["kind"] == "file_result" and row["id"] not in result["sources"]:
                result["sources"][row["id"]] = {
                    "artifact": row["artifact"],
                    "sha256": row["sha256"],
                    "status": review.status(row["id"])["status"],
                }
    result["evidence"] = _evidence(review, ids, outcomes, "evidence" in details)
    result["evidence"]["invalid_proofs"] = [p["id"] for p in all_proofs if p["status"] == "unknown"]
    result["missing_external"] = {k: v for k, v in review.external_blockers.items() if k in ids}
    result["next"] = (
        [{"operation": "trace", "root": key}]
        if not result["supported"]
        else [{"operation": "verify", "root": key, "snapshot": view.snapshot}]
    )
    if replay is not None:
        # A supplied file changed while Lean ran. Reuse the kernel checks,
        # recomputing the live arguments against the final evidence.
        _apply_replay(review, {(p["id"], p["binding"]): p for p in replay["proofs"]})
        replay["live"] = _support_summary(review, target)
    return result


def _fail(result, status, code, **info):
    result["causes"].append({"code": code, **info})
    result["exit_code"] = max(status, result["exit_code"])


def _fresh_paths(item, audit):
    """Keep the saved route distinct from the replay of that exact application."""
    proofs = {(p["id"], p["binding"]): p for p in audit["proofs"]} if audit else {}
    for group in [item, *item.get("upstream", {}).values()]:
        for path in group["paths"]:
            proof = proofs.get((path["proof"], path["binding"]))
            path["fresh_outcome"] = proof["outcome"] if proof else "unconfirmed"
            path["fresh_current"] = bool(proof and proof["current"] and path["current"])


def _judge(item, require_support, audit, verifying):
    evidence = item["evidence"]
    if verifying or require_support:
        damaged = set(evidence["issue_codes"].values()) - _DECISIONS
        if damaged or evidence["invalid_proofs"] or evidence["failed_blobs"]:
            _fail(item, 5, "evidence_integrity")
    if audit is not None:
        item["replay"] = audit
        item["provenance"] = audit["provenance"]
        if audit["lean_runs"]:
            item["checked"].append("lean")
            item["not_run"].remove("lean")
        if not audit["ok"]:
            for p in audit["proofs"]:
                if not p["outcome"].startswith("confirmed_"):
                    _fail(
                        item,
                        4 if p["outcome"] == "inconclusive" else 5,
                        p["outcome"],
                        proof=p["id"],
                    )
            if not item["exit_code"]:
                _fail(item, 5, "replay_integrity")
        live = audit["live"]
        if (
            not audit["ok"]
            or audit["integrity"] != "confirmed"
            or not audit["pinned"]
            or not audit["toolchain_checked"]
            or not audit["lean_runs"]
            or not live["supported"]
            or live["deduction"] != "verified"
        ):
            item["supported"] = False
        if not audit["ok"] and item["support"] == "supported":
            item["support"] = "unconfirmed"
        elif not item["supported"]:
            item["support"] = "unsupported"
    if (
        require_support
        and not item["supported"]
        and not (item["support"] == "unconfirmed" and item["recorded_support"] == "supported")
    ):
        if item["missing_external"]:
            _fail(item, 4, "external_required")
        _fail(item, 3, "unsupported", target=item["target"])


def assess(
    science,
    key,
    *,
    snapshot=None,
    target=None,
    refutes=None,
    include=(),
    require_support=False,
    require_fresh=False,
    also=(),
    verify=False,
    lean=None,
    resolve=None,
    audit_external=False,
    timeout=comparator.TIMEOUT,
    max_proofs=None,
):
    """Use a separate fixed point for each requested root, all at the same pin."""
    require(
        type(require_fresh) is bool and (not require_fresh or (verify and lean is not None)),
        "A fresh support gate requires verify with a trusted Lean toolchain",
    )
    require_support = require_support or require_fresh
    require(isinstance(include, (str, tuple, list, set)), "Expected a list of review expansions")
    require(type(require_support) is bool and type(audit_external) is bool, "Use boolean flags")
    require(
        lean is not None or (timeout == comparator.TIMEOUT and max_proofs is None),
        "Replay limits require a Lean toolchain",
    )
    details = set(include.split(",") if isinstance(include, str) else include)
    require(details <= DETAILS, f"Choose expansions from {sorted(DETAILS)}")
    if "all" in details:
        details = DETAILS
    require(not (require_support or verify or also) or snapshot, "Supply the trusted snapshot")
    require(refutes is None or require_support, "A refutation requires a support gate")
    require(not also or require_support, "Additional findings require a support gate")
    require(
        verify or not (lean or resolve or audit_external), "Use verify for external checks or Lean"
    )
    view = _Review(science.store, snapshot).view
    view.require_complete()
    outcomes = {}
    pin = view.snapshot
    results = []
    for root in (key, *also):
        item = _inspect(science.store, root, pin, details, outcomes)
        item.update(
            operation="verify" if verify else "review",
            pinned=snapshot is not None,
            requirement="fresh"
            if require_support and lean is not None
            else "supported"
            if require_support
            else None,
            causes=[],
            exit_code=0,
        )
        if not results and target is not None:
            require(item["target"] == target, "Different matched statement", "target_mismatch")
        if not results and refutes is not None:
            require(
                item["root"] != item["target"]
                and item["paths"]
                and all(refutes in route.get("negates", ()) for route in item["paths"]),
                "Select a proof of the exact negation of the supplied statement",
                "target_mismatch",
            )
            item["refutes"] = refutes
        results.append(item)
    external = {e["id"] for r in results for e in r["evidence"]["external"]}
    require(set(resolve or {}) <= external, "Unexpected external ID outside the selected evidence")
    if resolve:
        outcomes = check_external(view, resolve)
        for item in results:
            item.update(_inspect(science.store, item["root"], pin, details, outcomes))
    audits = []
    for item in results:
        audit = None
        if lean is not None:
            item["recorded_support"] = item["support"]
            try:
                audit = _replay(
                    science.store,
                    item["root"],
                    Path(lean),
                    pin,
                    max_proofs,
                    timeout,
                    resolved={k for k, v in outcomes.items() if v == "verified"},
                )
                require(audit["target"] == item["target"], "Unexpected replay target", "corrupt")
            except Error as exc:
                if exc.code not in {
                    "lean_version",
                    "lean_unavailable",
                    "replay_budget",
                    "lean_timeout",
                    "lean_output_limit",
                    "lean_report",
                }:
                    raise
                _fail(item, 5 if exc.code == "lean_report" else 4, exc.code, message=str(exc))
        audits.append(audit)
    if lean is not None and resolve:
        # A supplied file must pass both checks. A later successful read cannot
        # retroactively supply evidence that was absent during the replay.
        final = check_external(view, resolve)
        changed = {k: v for k, v in final.items() if outcomes[k] == "verified" and v != "verified"}
        if changed:
            outcomes.update(changed)
            for item, audit in zip(results, audits, strict=True):
                if any(ext["id"] in changed for ext in item["evidence"]["external"]):
                    item.update(
                        _inspect(science.store, item["root"], pin, details, outcomes, replay=audit)
                    )
    for item, audit in zip(results, audits, strict=True):
        if lean is not None:
            _fresh_paths(item, audit)
            if audit is None:
                item.update(support="unconfirmed", supported=False)
        _judge(item, require_support, audit, verify)
        if any(ext["id"] in outcomes for ext in item["evidence"]["external"]):
            item["checked"].append("external_digests")
        for ext in item["evidence"]["external"]:
            state = ext["status"]
            if state in {"mismatch", "unavailable"}:
                _fail(item, 5 if state == "mismatch" else 4, "external_" + state, id=ext["id"])
            if audit_external and "audit" in ext["required_for"] and ext["status"] != "verified":
                _fail(item, 4, "external_required", id=ext["id"])
    main, *others = results
    main["also"] = others
    for other in others:
        for cause in other["causes"]:
            _fail(main, other["exit_code"], **cause, root=other["root"])
    if verify or require_support:
        _Review(science.store, pin).view.require_complete()
    answer = report(main)
    if answer.exit_code:
        raise GateError(answer)
    return answer
