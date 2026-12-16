"""Exact checks for integer observations in a common unit."""

from .measurements import read_measurement
from .records import TRIANGLE, check_match, check_scope, require, typed


def observation(view, key):
    row = typed(view, key, "measurement")
    value = read_measurement(view, row)
    require(
        row["extractor"] is not None,
        f"{key} is declared, supply an extracted reading",
        "declared_measurement",
    )
    artifact = view.get(row["artifact"])
    return {
        "id": key,
        "subject": row["subject"],
        "case": row["case"],
        "unit": row["unit"],
        "date": row["date"],
        "value": value,
        "artifact": artifact["id"],
        "blob": artifact["blob"],
        "pointer": row["pointer"],
        "extractor": row["extractor"],
        "origin": artifact["origin"],
        "execution": artifact["execution"],
    }


def triangle(view, claim, argument):
    require(argument["rule"] == TRIANGLE, "Unsupported bound rule")
    estimate = observation(view, claim["measurement"])
    reference = observation(view, argument["reference"])
    premise = typed(view, argument["assumption"], "assumption")
    check_match(view, estimate, reference, premise)
    uncertainty = premise["bound"]
    issues = []
    audits = view.applicable(reference["id"]) + view.applicable(estimate["id"])
    for audit in audits:
        check_scope(audit)
        if audit["uncertain"] or audit["unit"] != reference["unit"]:
            issues.append({"code": "unknown_applicability", "id": audit["id"]})
        elif audit["bound"] is None or audit["subject"] == estimate["subject"]:
            issues.append({"code": "challenged", "id": audit["id"]})
        else:
            # A correction can weaken this certificate. A tighter guarantee
            # needs its own positive argument, never silent reinstatement.
            uncertainty = max(uncertainty, audit["bound"])
    delta = abs(estimate["value"] - reference["value"])
    bound = delta + uncertainty
    require(type(claim["limit"]) is int and claim["limit"] >= 0, "Invalid limit")
    meets = bound <= claim["limit"]
    status = "unknown" if issues else ("supported" if meets else "open")
    if not meets:
        issues.append({"code": "insufficient_bound", "bound": bound, "required": claim["limit"]})
    return {
        "status": status,
        "numerical": "sufficient" if meets else "insufficient",
        "integrity": "verified",
        "difference": delta,
        "reference_error": uncertainty,
        "bound": bound,
        "limit": claim["limit"],
        "assumption": premise["id"],
        "assumption_reason": premise["reason"],
        "estimate": estimate,
        "reference": reference,
        "issues": issues,
        "audits": [a["id"] for a in audits],
    }
