"""Plain text for one assessment, without rereading evidence or deciding support."""

from collections import Counter

from .records import BOUND


def _line(text):
    # A study, unit, case or diagnostic can contain terminal and bidi controls.
    return "".join(char if char.isprintable() else repr(char)[1:-1] for char in text)


def _issues(issues):
    missing = 0
    for issue in issues:
        code = issue["code"]
        # A large incomplete target can have thousands of absent slots.
        if code == "missing_slot":
            missing += 1
            if missing > 3:
                continue
        details = " ".join(
            f"{key} {value}" for key, value in issue.items() if key != "code" and value != []
        )
        yield f"  Issue {code} {details}".rstrip()
    if missing > 3:
        yield f"  {missing - 3} more missing_slot issues"


def _reading(reading):
    return (
        f"{reading['subject']} in case {reading['case']} on {reading['date']} "
        f"measured {reading['value']} {reading['unit']} ({reading['origin']})"
    )


def _bound(result):
    yield f"Absolute error at most {result['limit']} for measurement {result['measurement']}"
    estimate = next((a["estimate"] for a in result["arguments"] if "estimate" in a), None)
    if estimate:
        yield _reading(estimate)
    for arg in result["arguments"]:
        yield f"Argument {arg['id']} is {arg['status']} (integrity {arg['integrity']})"
        yield f"  Reference {arg['reference_id']}"
        yield f"  Assumption {arg['assumption']}"
        if "bound" in arg:
            ref = arg["reference"]
            yield f"  {_reading(ref)}"
            yield (
                f"  Difference {arg['difference']} + reference error {arg['reference_error']}"
                f" = bound {arg['bound']} {ref['unit']} ({arg['numerical']})"
            )
            for audit in arg["audits"]:
                yield f"  Audit {audit}"
        yield from _issues(arg["issues"])


def _comparison(result):
    if "target" in result:
        yield f"Target {result['target']}"
    if result.get("supersedes"):
        yield (
            f"Revised target. Previous target {result['supersedes']} has "
            f"{result['previous_attempts']} visible attempts outside this comparison."
        )
    yield f"Scope {result['scope']}, required baseline time >= {result['factor']} x candidate time"
    yield (
        f"Approval {result['approval_status']} (local ordering only), "
        f"timings {result['freshness']}, inventory coverage {result['coverage']}"
    )
    totals = result.get("totals_ns")
    if totals and result.get("threshold_met") is not None:
        outcome = "met" if result["threshold_met"] else "missed"
        yield (
            f"Total baseline {totals['baseline']} ns, candidate {totals['candidate']} ns, "
            f"numerical threshold {outcome}"
        )
    else:
        yield "Numerical comparison unavailable"
    counts = Counter(a["disposition"] for a in result["attempts"])
    if counts:
        yield "Attempts by disposition " + ", ".join(
            f"{n} {key}" for key, n in sorted(counts.items())
        )


def _next(result):
    for child in result.get("requirements", []):
        if child["status"] != "supported":
            return f"Inspect the requirement with praxic brief {child['id']}"
    codes = {issue["code"] for issue in result["issues"]}
    if "no_accepted_proof" in codes:
        return "Review lean-inputs and run verify-lean explicitly with the trusted toolchain."
    if "no_argument" in codes:
        return "Supply a reference measurement and a scoped error assumption."
    if result["status"] == "open":
        return "Check whether a tighter reference bound is justified."
    if "unresolved_objection" in codes:
        return "Review the unresolved objection and record a reasoned disposition."
    if "duplicate_timing" in codes:
        return "Each repetition needs a distinct original execution."
    if "excluded_timeout" in codes:
        return "Check whether excluding a timeout biased the comparison."
    if codes & {"inventory_mismatch", "unaccounted_attempt", "inventory_required"}:
        return "Reconcile all attempts and reuses with a separate inventory."
    if result.get("scope") == "fresh" and codes & {"approval_required", "reused_timing"}:
        return "For a fresh comparison, approve a new target before collecting new timings."
    if "missing_slot" in codes:
        return "Check the missing cases and repetitions against the target."
    if result["status"] == "unknown":
        return f"Check the disputed or missing evidence with praxic trace {result['id']}"
    return f"Check downstream claims with praxic impact {result['id']}"


def render(assessment: dict) -> str:
    """Summarize the supplied snapshot, retaining full IDs for follow-up."""
    result = assessment
    lines = [
        f"Claim {result['id']} is {result['status']}",
        f"Study {result['study']}, {result['predicate']}",
        f"Snapshot {result['snapshot']} ({result['visible_records']} visible records)",
    ]
    if "deduction" in result:
        lines.append(f"Deduction {result['deduction']} with {result['toolchain']}")
        for proof in result["proofs"]:
            lines.append(f"Proof {proof['id']} is {proof['status']}")
        for case in result["applications"]:
            lines.append(
                f"Case {case['case']} premises {case['status']}, argument {case['argument']}"
            )
    elif "scope" in result:
        lines.extend(_comparison(result))
    elif result["predicate"] == BOUND and "limit" in result:
        lines.extend(_bound(result))
    elif "expected" in result:
        lines.append(_reading(result["measurement"]))
        lines.append(f"Expected {result['expected']}, integrity {result['integrity']}")
    for child in result.get("requirements", []):
        lines.append(f"Requirement {child['id']} is {child['status']}")
        lines.extend(_issues(child["issues"]))
    lines.extend(_issues(result["issues"]))
    for hit in result.get("cache_drift", []):
        lines.append(
            f"Named cache {hit['name']} reused execution {hit['execution']} "
            f"despite changes to {', '.join(hit['fields'])}. "
            "Only the original output was observed."
        )
    lines.append(_next(result))
    return "\n".join(map(_line, lines))
