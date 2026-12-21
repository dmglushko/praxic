"""Numerical agreement is independent of evidence identity and support."""

from . import bindings, inspection, selection
from .assessment import report
from .records import require, typed
from .science import _Review
from .store import Error, canonical

_METHOD = ("extractor", "pointer", "column", "scale", "rounding", "table")


def _comparison_items(view, members):
    items = {}
    for alias, rid in members.items():
        item = view.get(rid)
        case = item.get("key", item["case_id"])
        if case == item.get("file"):
            case = None  # The default file ID is provenance, not a logical case label.
        slot = canonical([case, item["metric"]])
        if slot in items:
            previous, _, other = items[slot]
            raise Error(
                "ambiguous",
                f"Ambiguous case {case!r} and metric {item['metric']!r}: "
                f"{previous!r} (rounding={other.get('rounding')}) and {alias!r} "
                f"(rounding={item.get('rounding')}). Compare individual readings.",
            )
        items[slot] = alias, case, item
    return items


def _entries(view, key):
    row = view.get(key)
    if row["kind"] == "result":
        review = _Review(view.store, view.snapshot)
        review.status(key)
        require(
            not review.view.failures and key not in review.issues,
            f"Could not recheck reading {key}",
            "result_mismatch",
        )
        members = {key: key}
    else:
        group = selection.load(view, key)
        members = {name: group["members"][name] for name in group["order"]}
    result = {}
    for slot, (_, case, item) in _comparison_items(view, members).items():
        rid = item["id"]
        source = item.get("file") or item["experiment"]
        method = {k: item.get(k) for k in _METHOD}
        if "experiment" in item and "table" in view.get(source):
            method["projection"] = view.get(view.get(source)["table"])["projection"]
        result[slot] = {
            "case": case,
            "metric": item["metric"],
            "id": rid,
            "value": item["value"],
            "scope": item["scope"],
            "source": source,
            "unit": item.get("unit"),
            "method": method,
            "digest": item.get("sha256") or item.get("manifest"),
        }
    return result


def compare(view, before, after):
    a, b = _entries(view, before), _entries(view, after)
    rows = []
    for slot in sorted(a.keys() | b.keys()):
        left, right = a.get(slot), b.get(slot)
        item = left or right
        change = {
            "case": item["case"],
            "metric": item["metric"],
            "before": left,
            "after": right,
            "state": "added" if left is None else "removed" if right is None else "matched",
        }
        if left and right:
            a_scale = left["method"]["scale"] or 1
            b_scale = right["method"]["scale"] or 1
            change["readout_equal"] = left["value"] == right["value"]
            change["scale_equal"] = a_scale == b_scale
            # Cross multiplication retains exact rational values even for very large scales.
            change["value_equal"] = left["value"] * b_scale == right["value"] * a_scale
            for field in ("method", "unit", "scope", "source", "digest", "id"):
                change[field + "_equal"] = canonical(left[field]) == canonical(right[field])
        rows.append(change)
    same = a.keys() == b.keys()
    return report(
        {
            "before": before,
            "after": after,
            "snapshot": view.snapshot,
            "keys_equal": same,
            "order_equal": list(a) == list(b),
            "rows": rows,
            "support_transferred": False,
            **{
                k + "_equal": same and all(r[k + "_equal"] for r in rows)
                for k in (
                    "value",
                    "readout",
                    "scale",
                    "method",
                    "unit",
                    "scope",
                    "source",
                    "digest",
                    "id",
                )
            },
        }
    )


def _source(view, row, run):
    source = view.get(row["source"])
    if source["kind"] == "file_result":
        require(source.get("run") == run, "Selection must name an output of the selected run")
        return source, None
    require("table" in source, "Imported manifests have no saved local run")
    table = view.get(source["table"])
    require(
        table["runs"] == [run]
        and isinstance(table["projection"], dict)
        and set(table["projection"]) == {"node", "output"},
        "Select a one-run workflow manifest with a node and output",
    )
    return source, table["projection"]


def _check_inputs(view, run, rows, resolve):
    typed(view, run, "manager_run")
    required = set()
    pending = [run, *[r["id"] for r in rows]]
    seen = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        required.update(
            e["id"]
            for e in view.related(inspection.EXTERNAL, key)
            if "reproduce" in e["required_for"]
        )
        pending.extend(view.get(key)["parents"])
    require(resolve.keys() <= required, "Resolve only declared reproduction inputs for this run")
    checks = inspection.check_external(view, resolve)
    missing = {
        key: checks.get(key, "unavailable") for key in required if checks.get(key) != "verified"
    }
    if missing:
        raise bindings.DiagnosticError(
            "external_mismatch" if "mismatch" in missing.values() else "external_required",
            "Reproduction requires verified external files",
            missing,
        )
    return checks


def reproduce(project, run, destination, snapshot, name, selections, resolve, **options):
    from .project import Project

    require(snapshot, "Supply the trusted inventory pin")
    view = project._view(snapshot)
    rows = [selection.load(view, key) for key in selections]
    sources = [_source(view, row, run) for row in rows]
    for row in rows:
        _comparison_items(view, row["members"])
    checks = _check_inputs(view, run, rows, resolve)
    result = bindings.reproduce(
        project._science, run, destination, snapshot=snapshot, name=name, **options
    )
    if not result["fresh"]:
        raise bindings.DiagnosticError("reproduction_failed", "Unconfirmed fresh producers", result)
    copy = Project(result["root"], study=view.get(run)["study"])
    comparisons = []
    for row, (source, projection) in zip(rows, sources, strict=True):
        if projection is None:
            output = copy.run_file(
                result["run"], source["node"], source["output"], scope=row["scope"]
            )
        else:
            output = copy.from_runs(
                [result["run"]], **projection, text=source["text"], scope=row["scope"]
            )
        spec = row["spec"]
        fields = {f["name"]: {k: v for k, v in f.items() if k != "name"} for f in spec["fields"]}
        new = copy.select(output, fields=fields, case=spec["case"], csv=spec["csv"])
        comparisons.append(copy.diff(row["id"], new))
    if checks:
        _check_inputs(view, run, rows, resolve)
    project._view(snapshot)
    return report(
        {
            **result,
            "comparisons": comparisons,
            "copy_snapshot": copy.snapshot(),
            "external": checks,
            "external_role": "verified_prerequisites_only",
            "extent": f"saved_{result['executor']}_run",
            "support_transferred": False,
        }
    )
