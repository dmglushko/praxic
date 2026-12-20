"""Reconstruct result tables from durable manager records, with no live scheduler."""

from . import capture, dispatch
from .records import nonempty, require, typed
from .store import METADATA, Error, canonical, parse


def _comparison(projection):
    return isinstance(projection, dict) and "comparison" in projection


def _build(store, study, runs, projection):
    require(
        isinstance(runs, list)
        and runs
        and all(nonempty(key) for key in runs)
        and len(set(runs)) == len(runs),
        "Choose distinct completed runs",
    )
    reports = []
    for key in runs:
        record = typed(store, key, "manager_run")
        require(record["study"] == study, "Runs must belong to the same study")
        report = dispatch.inspect_run(store, key)
        require(report["id"] == key, "Manager report belongs to another run", "corrupt")
        reports.append(report)
    if _comparison(projection):
        from .comparison_table import project

        provenance, rows = project(store, study, reports, projection)
    elif projection == "poisson-p2-v1":
        from .poisson import screened_slab

        engines = {report["engine"] for report in reports}
        require(len(engines) == 1, "Use a single manager for this Poisson table")
        provenance = {
            "engine": engines.pop(),
            "study": study,
            "scope": "These five mesh hashes only",
        }
        rows = [screened_slab(store, report) for report in reports]
        require(len(rows) == 5, "Select five fresh Poisson runs")
    else:
        require(
            isinstance(projection, dict)
            and projection.keys() == {"node", "output"}
            and all(nonempty(value) for value in projection.values()),
            "Choose a node and its declared JSON output",
        )
        sources, rows = [], []
        for report in reports:
            node = report["nodes"][projection["node"]]
            artifact = node["outputs"][projection["output"]]
            row = parse(capture.read_artifact(store, typed(store, artifact, "artifact")))
            require(isinstance(row, dict), "Each output must be a JSON object")
            if "case_id" not in row:
                row["case_id"] = report["id"]
            rows.append(row)
            sources.append(
                {
                    "manager_run": report["id"],
                    "engine": report["engine"],
                    "artifact": artifact,
                    "execution": node["execution"],
                    "fresh": node["fresh"],
                }
            )
        provenance = {**projection, "study": study, "sources": sources}
    cases = [row.get("case_id") for row in rows]
    require(
        all(nonempty(k) for k in cases) and len(set(cases)) == len(cases),
        "Each output needs a distinct case_id",
    )
    return {"provenance": provenance, "metrics": rows}


def _rebuild(store, study, runs, projection):
    try:
        return _build(store, study, runs, projection)
    except Error:
        raise
    except (ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        raise Error("table_mismatch", f"Cannot reconstruct measurement table: {exc}") from exc


def _parents(runs, projection, document):
    parents = set(runs)
    if _comparison(projection):
        # A cache hit's producing submission and a legacy execution's worker
        # need not be parents of the requesting graph.
        for sample in document["provenance"]["samples"]:
            parents.add(sample["worker"])
            if sample["producer_submission"] is None:
                parents.update((sample["producer_workflow"], sample["producer_result"]))
            else:
                parents.add(sample["producer_submission"])
    return sorted(parents)


def record(store, runs, *, projection):
    """Freeze a reproducible extraction from completed runs in one study."""
    try:
        runs = list(runs)
    except TypeError:
        raise Error("invalid_record", "Supply a collection of completed run IDs") from None
    require(runs, "Supply at least one run")
    study = typed(store, runs[0], "manager_run")["study"]
    document = _rebuild(store, study, runs, projection)
    fields = {"blob": store.put_blob(canonical(document)), "runs": runs, "projection": projection}
    parents = _parents(runs, projection, document)
    return store.add("measurement_table", study, fields, parents=parents)


def read(store, table_id):
    """Recheck the linked workers, artifacts, stage wiring and projected numbers."""
    table = typed(store, table_id, "measurement_table")
    require(
        {"blob", "runs", "projection"} <= table.keys(),
        "Incomplete measurement table",
        "table_mismatch",
    )
    projection = table["projection"]
    if _comparison(projection):
        require(
            table.keys() == METADATA | {"blob", "runs", "projection"},
            "Unexpected comparison table fields",
            "table_mismatch",
        )
    data = store.blob(table["blob"])
    document = _rebuild(store, table["study"], table["runs"], projection)
    require(
        table["parents"] == _parents(table["runs"], projection, document)
        and data == canonical(document),
        "Measurement table differs from its producing runs",
        "table_mismatch",
    )
    return document
