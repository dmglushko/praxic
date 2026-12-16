"""Reconcile the visible stream for a fixed target before comparing elapsed times."""

from collections import defaultdict

from .benchmark import METHODS, check_inventory, check_retry, match_slot
from .capture import read_artifact
from .records import nonempty, require, typed
from .store import Error, canonical, digest


def _coverage(view, claim, actual, issues):
    if not claim["inventory"]:
        return {"coverage": "unknown"}
    record = typed(view, claim["inventory"], "inventory")
    check_inventory(record, claim["target"])
    expected = set(record["attempts"] + record["reuses"])
    observed = set(actual["attempts"] + actual["reuses"])
    match = all(set(record[k]) == set(actual[k]) for k in actual)
    if not match:
        issues.append(
            {
                "code": "inventory_mismatch",
                "missing": sorted(expected - observed),
                "unexpected": sorted(observed - expected),
            }
        )
    return {
        "coverage": "matched" if match else "mismatch",
        "inventory": record["id"],
        "inventory_source": record["source"],
        "independently_authenticated": False,
    }


def _ordering(view, claim, requests):
    if not claim["approval"]:
        return "unapproved"
    seal = typed(view, claim["approval"], "approval")
    require(
        seal["target"] == claim["target"]
        and seal["target"] in seal["inventory"]
        and seal["snapshot"] == digest(canonical(seal["inventory"])),
        "Approval snapshot does not match target",
    )
    earlier = set(seal["inventory"])
    if any(row["id"] in earlier for row in requests):
        return "post_hoc"
    # Scheduling reuse after approval says nothing about when its timing
    # was obtained. Follow the producer, including on an unlinked branch.
    for row in requests:
        if row["kind"] == "reuse":
            execution = view.records.get(row["execution"], {})
            if row["execution"] in earlier or execution.get("request") in earlier:
                return "post_hoc"
    if any(row["kind"] == "reuse" for row in requests):
        return "unknown"
    if not requests or any(
        row["trial"]["approval"] != seal["id"] or seal["id"] not in row["parents"]
        for row in requests
    ):
        return "unknown"
    return "prespecified_local"


def _read_time(view, target, info, execution):
    require(execution["status"] == "succeeded", "Expected successful execution")
    request = typed(view, execution["request"], "request")
    attempt = typed(view, execution["attempt"], "attempt")
    require(
        attempt["request"] == request["id"]
        and request["id"] in attempt["parents"]
        and {request["id"], attempt["id"]} == set(execution["parents"]),
        "Execution does not match attempt",
    )
    match_slot(view, request, target, info)
    ns = execution["elapsed_ns"]
    require(type(ns) is int and ns > 0, "Invalid process duration")
    return ns


def _reused_time(view, target, row):
    source = typed(view, row["artifact"], "artifact")
    require(
        source["origin"] == "captured"
        and source["stream"] == "stdout"
        and source["execution"] == row["execution"]
        and nonempty(row["reason"]),
        "Invalid reuse source",
    )
    read_artifact(view, source)
    return _read_time(view, target, row["trial"], typed(view, row["execution"], "execution"))


def _excluded(view, row, exclusions, runs):
    if len(exclusions) != 1:
        return None
    exclusion = exclusions[0]
    if not nonempty(exclusion["reason"]) or exclusion["replacement"] not in runs:
        return None
    require(
        check_retry(view, row["id"], exclusion["replacement"]) == exclusion["target"],
        "Invalid exclusion",
    )
    return exclusion


def _describe(key, info):
    return {"id": key, "case": info["case"], "method": info["method"], "rep": info["rep"]}


def _account(view, target, events, issues):
    """A missing or duplicated outcome never disappears from the denominator silently."""
    requests = {r["id"]: r for r in events["request"]}
    runs = {e["id"]: e for e in events["execution"]}
    starts = {a["id"]: a for a in events["attempt"]}
    by_attempt = defaultdict(list)
    exclusions = defaultdict(list)
    for row in runs.values():
        by_attempt[row["attempt"]].append(row)
        if row["attempt"] not in starts:
            issues.append({"code": "missing_attempt", "execution": row["id"]})
    for row in events["exclusion"]:
        exclusions[row["execution"]].append(row)
        if row["execution"] not in runs:
            issues.append({"code": "missing_execution", "exclusion": row["id"]})
    started = {a["request"] for a in starts.values()}
    for key in sorted(requests.keys() - started):
        issues.append({"code": "missing_attempt", "request": key})
    entries = []
    for key, start in starts.items():
        request = requests[start["request"]]
        info = request["trial"]
        entry = _describe(key, info)
        entry.update(request=request["id"], disposition="unresolved")
        entries.append(entry)
        finished = by_attempt[key]
        if len(finished) != 1:
            issues.append({"code": "unaccounted_attempt", "id": key, "outcomes": len(finished)})
            continue
        execution = finished[0]
        entry.update(execution=execution["id"], status=execution["status"])
        try:
            if execution["status"] == "succeeded" and not exclusions[execution["id"]]:
                ns = _read_time(view, target, info, execution)
                entry.update(disposition="included", elapsed_ns=ns)
            else:
                excluded = _excluded(view, execution, exclusions[execution["id"]], runs)
                if excluded:
                    entry.update(
                        disposition="excluded",
                        replacement=excluded["replacement"],
                        reason=excluded["reason"],
                        exclusion=excluded["id"],
                    )
                else:
                    issues.append({"code": "unaccounted_attempt", "id": key})
        except Error as exc:
            issues.append({"code": exc.code, "id": key, "message": str(exc)})
    for row in events["reuse"]:
        entry = _describe(row["id"], row["trial"])
        entry.update(execution=row["execution"], artifact=row["artifact"], disposition="unresolved")
        try:
            entry.update(disposition="reused", elapsed_ns=_reused_time(view, target, row))
        except Error as exc:
            issues.append({"code": exc.code, "id": row["id"], "message": str(exc)})
        entries.append(entry)
    return entries


def ratio(target, entries, issues):
    factor = target["factor"]
    repetitions = target["repetitions"]
    require(
        type(factor) is int
        and factor > 0
        and type(repetitions) is int
        and 0 < 2 * len(target["cases"]) * repetitions <= 10000,
        "Invalid comparison target",
    )
    slots = {
        (case, method, rep): []
        for case in target["cases"]
        for method in METHODS
        for rep in range(1, repetitions + 1)
    }
    producers = set()
    for entry in entries:
        key = (entry["case"], entry["method"], entry["rep"])
        if type(key[2]) is not int or key not in slots:
            issues.append({"code": "unexpected_slot", "id": entry["id"]})
        elif entry["disposition"] in ("included", "reused"):
            if entry["execution"] in producers:
                issues.append({"code": "duplicate_timing", "execution": entry["execution"]})
            producers.add(entry["execution"])
            slots[key].append(entry)
    totals = dict.fromkeys(METHODS, 0)
    for (case, method, rep), rows in slots.items():
        if len(rows) != 1:
            issues.append(
                {
                    "code": "duplicate_slot" if rows else "missing_slot",
                    "case": case,
                    "method": method,
                    "rep": rep,
                    "ids": [row["id"] for row in rows],
                }
            )
        else:
            totals[method] += rows[0]["elapsed_ns"]
    if issues:
        return None, None
    return totals, totals["baseline"] >= factor * totals["candidate"]


def evaluate(view, claim):
    target = typed(view, claim["target"], "target")
    scope = claim["scope"]
    require(scope in ("recorded", "fresh"), "Unknown comparison scope")
    events = defaultdict(list)
    for key in sorted(view.streams[target["id"]]):
        row = view.get(key)
        events[row["kind"]].append(row)
    issues = []
    entries = _account(view, target, events, issues)
    totals, met = ratio(target, entries, issues)
    actual = {
        "attempts": [a["id"] for a in events["attempt"]],
        "reuses": [r["id"] for r in events["reuse"]],
    }
    info = _coverage(view, claim, actual, issues)
    order = _ordering(view, claim, events["request"] + events["reuse"])
    freshness = "reused" if actual["reuses"] else ("fresh" if met is not None else "unknown")
    if scope == "fresh":
        for entry in entries:
            if entry["disposition"] == "excluded" and entry["status"] == "timeout":
                issues.append({"code": "excluded_timeout", "id": entry["id"]})
        for key in actual["reuses"]:
            issues.append({"code": "reused_timing", "id": key})
        if order != "prespecified_local":
            issues.append({"code": "approval_required", "status": order})
        if info["coverage"] == "unknown":
            issues.append({"code": "inventory_required"})
    status = "unknown" if issues else ("supported" if met else "refuted")
    if met is False:
        issues.append({"code": "below_threshold"})
    return {
        **info,
        "target": target["id"],
        "supersedes": target["supersedes"],
        "previous_attempts": sum(
            view.get(key)["kind"] == "attempt" for key in view.streams.get(target["supersedes"], ())
        ),
        "scope": scope,
        "approval": claim["approval"],
        "approval_status": order,
        "freshness": freshness,
        "attempts": entries,
        "metric": "process_elapsed_ns",
        "factor": target["factor"],
        "totals_ns": totals,
        "threshold_met": met,
        "issues": issues,
        "status": status,
    }
