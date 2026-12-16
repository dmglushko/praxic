"""Fix a conditional theorem independently of its proof and recheck its application."""

from . import comparator, rules, theorem
from .graph import View
from .records import BOUND, FORMAL, nonempty, require, typed
from .store import Error, canonical, digest, parse

_LIMIT = 1024 * 1024


def _read(path):
    with path.open("rb") as handle:
        data = handle.read(_LIMIT + 1)
    require(len(data) <= _LIMIT, "Proof inputs are limited to one MiB each")
    return data


def _row(view, argument_id):
    argument = typed(view, argument_id, "justification")
    claim = typed(view, argument["claim"], "claim")
    require(claim["predicate"] == BOUND, "Only absolute-error claims can be bound")
    evidence = rules.triangle(view, claim, argument)
    require(
        evidence["status"] == "supported",
        f"Bound is unresolved for {argument_id}",
        "unresolved_bound",
    )
    keys = [
        argument_id,
        claim["id"],
        claim["measurement"],
        argument["reference"],
        argument["assumption"],
        *evidence["audits"],
    ]
    require(
        all(d["resolutions"] for d in view.disputes(*keys)),
        "A premise has an unresolved objection",
        "unresolved_objection",
    )
    return {
        "argument": argument_id,
        "claim": claim["id"],
        "rule": argument["rule"],
        "estimate": evidence["estimate"],
        "reference": evidence["reference"],
        "assumption": evidence["assumption"],
        "reference_error": evidence["reference_error"],
        "limit": claim["limit"],
        "audits": evidence["audits"],
    }


def _rows(view, arguments):
    require(
        1 <= len(arguments) <= theorem.MAX_CASES and len(set(arguments)) == len(arguments),
        f"Supply 1 to {theorem.MAX_CASES} distinct justification IDs",
    )
    require(not view.errors, "Incomplete audit scan", "incomplete_audit_scan")
    rows = [_row(view, key) for key in arguments]
    require(
        len({row["claim"] for row in rows}) == len(rows),
        "Select one justification per distinct claim",
    )
    return rows


def bind(store, study, arguments, *, reason):
    """An explicit local review fixes the premise mapping before a candidate is supplied."""
    require(nonempty(reason), "Explain the intended scope of the proof")
    view = View(store)
    rows = _rows(view, arguments)
    challenge, _ = theorem.sources(rows)
    return store.add(
        "claim",
        study,
        {
            "predicate": FORMAL,
            "reason": reason,
            "arguments": arguments,
            "table": rows,
            "mapping_digest": digest(canonical(rows)),
            "challenge": store.put_blob(challenge.encode()),
            "toolchain": comparator.TOOLCHAIN,
            "snapshot_at_binding": view.snapshot,
        },
        parents=[*arguments, *(r["claim"] for r in rows)],
    )


def _sources(view, target):
    require(
        target["predicate"] == FORMAL and target["toolchain"] == comparator.TOOLCHAIN,
        "Unsupported formal target",
    )
    require(
        target["mapping_digest"] == digest(canonical(target["table"])),
        "Incorrect mapping digest",
        "mapping_mismatch",
    )
    challenge, solution = theorem.sources(target["table"])
    require(
        view.blob(target["challenge"]) == challenge.encode(),
        "The sealed challenge differs from the generated target",
        "challenge_mismatch",
    )
    return challenge, solution


def inputs(store, key):
    """Make all assumptions and generated sources inspectable without running Lean."""
    view = View(store)
    record = typed(view, key, "claim")
    challenge, solution = _sources(view, record)
    return {
        "target": key,
        "table": record["table"],
        "challenge": challenge,
        "solution": solution,
        "toolchain": comparator.TOOLCHAIN,
    }


def verify(store, study, target, *, toolchain, table=None, solution=None):
    """The sole operation that launches Lean. Store rejections as well as acceptances."""
    view = View(store)
    claim = typed(view, target, "claim")
    challenge, default_solution = _sources(view, claim)
    candidate = _read(solution).decode() if solution else default_solution
    supplied = parse(_read(table)) if table else claim["table"]
    result = {
        "target": target,
        "solution": store.put_blob(candidate.encode()),
        "table": store.put_blob(canonical(supplied)),
        "snapshot": view.snapshot,
        "status": "rejected",
    }
    try:
        # Check the candidate and the actual evidence against the independently
        # fixed rows. Comparing only the two supplied inputs admits equal-value swaps.
        rows = _rows(view, claim["arguments"])
        require(
            canonical(rows) == canonical(claim["table"]) == canonical(supplied),
            "Missing, changed or misbound premise in the exact case table",
            "mapping_mismatch",
        )
    except Error as exc:
        result["issue"] = {"code": exc.code, "message": str(exc)}
    else:
        checked = comparator.verify(toolchain, challenge, candidate)
        result["comparator"] = checked
        if comparator.valid_result(checked):
            require(
                checked["challenge_sha256"] == claim["challenge"]
                and checked["solution_sha256"] == result["solution"],
                "Source digests differ from verification",
                "source_mismatch",
            )
            result["status"] = "accepted"
        else:
            result["issue"] = {"code": "proof_rejected", "message": checked["diagnostic"]}
    return store.add("verification", study, result, parents=[target])


def _review_proof(view, claim, proof):
    row = {"id": proof["id"], "status": proof.get("status")}
    if row["status"] == "rejected":
        row["issue"] = proof.get("issue", {"code": "proof_rejected"})
        return row
    try:
        require(row["status"] == "accepted", "Invalid verification status")
        result = proof["comparator"]
        require(
            comparator.valid_result(result)
            and proof["parents"] == [claim["id"]]
            and result["challenge_sha256"] == claim["challenge"]
            and result["solution_sha256"] == proof["solution"]
            and view.blob(proof["table"]) == canonical(claim["table"]),
            "Invalid comparator report or source mapping",
            "proof_mismatch",
        )
        view.blob(proof["solution"])
    except (Error, KeyError, TypeError) as exc:
        row.update(status="unknown", issue={"code": "proof_unavailable", "message": str(exc)})
    return row


def evaluate(view, claim):
    """A stored theorem can survive even if its empirical application no longer holds."""
    _sources(view, claim)
    proofs = [_review_proof(view, claim, p) for p in view.verifications[claim["id"]]]
    valid = [p["id"] for p in proofs if p["status"] == "accepted"]
    issues = []
    if not valid:
        issues.append({"code": "no_accepted_proof"})
    cases = []
    for row in claim["table"]:
        state = {
            "claim": row["claim"],
            "argument": row["argument"],
            "case": row["estimate"]["case"],
            "assumption": row["assumption"],
        }
        try:
            current = _row(view, row["argument"])
            require(
                canonical(current) == canonical(row),
                "The fixed premises changed",
                "mapping_mismatch",
            )
        except Error as exc:
            state["status"] = "unknown"
            issues.append({"code": exc.code, "id": row["argument"], "message": str(exc)})
        else:
            state["status"] = "matched"
        cases.append(state)
    require(
        claim["arguments"] == [row["argument"] for row in cases]
        and sorted([*claim["arguments"], *(row["claim"] for row in cases)]) == claim["parents"],
        "Formal target parents or premise map changed",
    )
    return {
        "status": "unknown" if issues else "supported",
        "issues": issues,
        "supports": valid,
        "proofs": proofs,
        "deduction": "verified" if valid else "unverified",
        "applications": cases,
        "mapping_digest": claim["mapping_digest"],
        "toolchain": comparator.TOOLCHAIN,
        "approval": "local",
        "scope_reason": claim["reason"],
    }
