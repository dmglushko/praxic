"""Validated write operations. Arguments are separate from the claims they support."""

from datetime import date

from .store import Error

FORMAL = "lean-calibration/v1"
SPEEDUP = "ratio-of-sums/v1"
BOUND = "absolute-error/v1"
TRIANGLE = "triangle/v1"
ALL = "all/v1"
EQUALS = "equals/v1"


def require(condition, message, code="invalid_record"):
    if not condition:
        raise Error(code, message)


def typed(store, key, kind):
    record = store.get(key)
    require(record["kind"] == kind, f"Expected {kind}, got {record['kind']} at {key}")
    return record


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def check_scope(scope):
    require(type(scope["uncertain"]) is bool, "Expected a Boolean uncertainty flag")
    for key in ("subject", "unit", "reason"):
        require(nonempty(scope[key]), f"Supply a nonempty {key}")
    if scope["case"] is not None:
        require(nonempty(scope["case"]), "Empty case")
    for field in ("since", "until"):
        value = scope[field]
        if value is not None:
            try:
                require(date.fromisoformat(value).isoformat() == value, "Invalid date")
            except (TypeError, ValueError):
                raise Error("invalid_date", f"Expected YYYY-MM-DD for {field}") from None
    if scope["since"] and scope["until"]:
        require(scope["since"] <= scope["until"], "Reversed effective interval")
    bound = scope["bound"]
    if bound is not None:
        require(type(bound) is int and bound >= 0, "Bounds must be nonnegative integers")


def scope_record(
    store,
    study,
    kind,
    *,
    subject,
    unit,
    reason,
    bound=None,
    case=None,
    since=None,
    until=None,
    uncertain=False,
):
    require(kind in ("assumption", "audit"), "Unknown scope record")
    if kind == "assumption":
        require(bound is not None and not uncertain, "Supply the assumed error bound")
    fields = {
        "subject": subject,
        "unit": unit,
        "reason": reason,
        "bound": bound,
        "case": case,
        "since": since,
        "until": until,
        "uncertain": uncertain,
    }
    check_scope(fields)
    return store.add(kind, study, fields)


def applies(scope, reading):
    return (
        scope["subject"] == reading["subject"]
        and scope["case"] in (None, reading["case"])
        and (not scope["since"] or scope["since"] <= reading["date"])
        and (not scope["until"] or reading["date"] <= scope["until"])
    )


def claim(store, study, measurement, limit):
    typed(store, measurement, "measurement")
    require(type(limit) is int and limit >= 0, "Supply a nonnegative integer limit")
    return store.add(
        "claim",
        study,
        {"predicate": BOUND, "measurement": measurement, "limit": limit},
        parents=[measurement],
    )


def equals(store, study, measurement, value):
    typed(store, measurement, "measurement")
    require(type(value) is int, "Expected integer")
    return store.add(
        "claim",
        study,
        {"predicate": EQUALS, "measurement": measurement, "value": value},
        parents=[measurement],
    )


def conjunction(store, study, claims):
    require(claims and len(set(claims)) == len(claims), "Supply distinct claims")
    for key in claims:
        typed(store, key, "claim")
    return store.add(
        "claim", study, {"predicate": ALL, "requirements": sorted(claims)}, parents=claims
    )


def check_match(store, estimate, reference, assumption):
    check_scope(assumption)
    require(assumption["bound"] is not None, "Missing assumed bound")
    require(estimate["subject"] != reference["subject"], "A reference must be distinct")
    if (
        estimate["artifact"]
        and reference["artifact"]
        and estimate["pointer"] == reference["pointer"]
    ):
        a = typed(store, estimate["artifact"], "artifact")
        b = typed(store, reference["artifact"], "artifact")
        independent_runs = a["execution"] and b["execution"] and a["execution"] != b["execution"]
        require(
            a["blob"] != b["blob"] or independent_runs,
            "The estimate and reference select the same evidence",
        )
    require(
        all(reference[k] == estimate[k] for k in ("case", "date", "unit")),
        "Case, date and unit must match",
    )
    require(
        assumption["unit"] == reference["unit"] and applies(assumption, reference),
        "The assumption does not cover this reference, case, date and unit",
    )


def justify(store, study, claim, reference, assumption):
    target = typed(store, claim, "claim")
    require(target["predicate"] == BOUND, "This argument requires an absolute error claim")
    check_match(
        store,
        typed(store, target["measurement"], "measurement"),
        typed(store, reference, "measurement"),
        typed(store, assumption, "assumption"),
    )
    return store.add(
        "justification",
        study,
        {"claim": claim, "reference": reference, "assumption": assumption, "rule": TRIANGLE},
        parents=[claim, reference, assumption],
    )


def note(store, study, text, about=()):
    require(nonempty(text), "Supply a note")
    return store.add("note", study, {"text": text}, parents=about)


def objection(store, study, target, reason):
    require(nonempty(reason), "Explain the objection")
    require(
        store.get(target)["kind"]
        in {
            "claim",
            "justification",
            "measurement",
            "assumption",
            "objection",
            "audit",
            "science_statement",
            "science_assumption",
            "science_justification",
            "science_reference",
            "experiment",
            "experiment_plan",
            "result",
            "file_result",
            "lean_proof",
        },
        "Object to a claim, argument, measurement, assumption, audit or objection",
    )
    return store.add("objection", study, {"target": target, "reason": reason}, parents=[target])


def disposition(store, study, objection, reason):
    typed(store, objection, "objection")
    require(nonempty(reason), "Record why the objection was resolved")
    return store.add(
        "disposition", study, {"objection": objection, "reason": reason}, parents=[objection]
    )
