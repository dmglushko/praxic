"""One edited reference should not invalidate independent claims or plot columns."""

import argparse
import json
import shutil
from pathlib import Path

import pytest

from praxic import (
    Cache, add_study_entry, cite_result, compare_workflow, create_study, evaluate, export_figure,
    export_table, run_workflow, scan_workspace, verify,
)
from praxic import _workspace_impact as impact
from praxic.impact_cli import dispatch, register

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"
SNAPSHOT = "original/workflow-snapshot.json"


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def read(path):
    return json.loads(path.read_bytes())


@pytest.fixture(scope="module")
def published(tmp_path_factory):
    base = tmp_path_factory.mktemp("author")
    root = shutil.copytree(EXAMPLE, base / "analysis")
    path = root / "workflow.json"
    doc = read(path)
    doc["nodes"]["distance"] = {
        "module": "score", "inputs": {"estimate": "smooth.smoothed", "reference": "inputs.signal"},
    }
    doc["metrics"]["residual"] = "distance.rmse"
    write(path, doc)
    cache = Cache(base / "cache")
    run = root / "original"
    run_workflow(root, cache=cache, record_impact=True, out=run)
    run_workflow(root, cache=cache, record_impact=True, out=root / "point", select={"window": "5"})

    def calculate(context, branch):
        return {"result": branch["rmse"] * 2}

    first = evaluate(run, calculate, cache=cache).save(root / "b")
    final = evaluate(first, lambda ctx, b: {"residual": b["result"]}, cache=cache).save(root / "a")
    write(root / "derived.json", cite_result(final, branch=0, output="residual"))
    columns = {"samples": "window", "score": "rmse", "offset": "residual", "variant": "method"}
    assert export_table(run, root / "table", columns=columns)["status"] == "exported"
    for column, output in [("score", "rmse"), ("offset", "residual")]:
        result = export_figure(run, root / "table", root / f"plot-{column}", x="samples", y=column, series="variant")
        assert result["status"] == "exported"
        write(root / f"{column}.json", cite_result(run, branch=0, output=output))
        protocol = root / f"{column}-check.json"
        write(protocol, {"format": "praxic-verification-protocol", "version": 1,
                         "checks": [{"name": "nonnegative", "output": output, "op": ">=", "value": 0}]})
        write(root / f"{column}-evidence.json", verify(run, protocol))

    book = root / "study.json"
    create_study(book, "Private notebook title")
    for key in ("score", "offset"):
        add_study_entry(book, key, "observation", "Private observation", files=[("figure", f"plot-{key}/figure.svg")])
        add_study_entry(book, key + "-claim", "claim", "Private conclusion", depends_on=[key])
    add_study_entry(book, "other", "claim", "Private conclusion", contradicts=["score"], supports=["score-claim"])
    add_study_entry(book, "direct", "observation", "Original reference", files=[("dataset", "data/clean.csv")])
    add_study_entry(book, "cited", "claim", "Numerical result", files=[("other", "score.json")])
    return root


@pytest.fixture
def lab(published, tmp_path):
    return shutil.copytree(published, tmp_path / "moved")


def change(lab):
    (lab / "data/clean.csv").write_text("new private data")


def check(lab):
    return compare_workflow(lab, lab / SNAPSHOT, workspace=lab)["workspace"]


def test_trace_through_renamed_columns_nested_evaluations_and_claims(lab):
    assert "workspace" not in compare_workflow(lab, lab / SNAPSHOT)
    assert check(lab)["review"] == []
    change(lab)
    before = {p: p.stat().st_mtime_ns for p in lab.rglob("*")}
    result = check(lab)
    assert not result["truncated"] and not result["diagnostics"]
    rows = result["review"]
    assert {row["path"] for row in rows} == {
        "original/report.json", "point/report.json", "a/report.json", "b/report.json",
        "derived.json", "score.json", "score-evidence.json", "table/provenance.json",
        "plot-score/provenance.json", "study.json",
    }
    assert {row["entry_id"] for row in rows if "entry_id" in row} == {"score", "score-claim", "direct", "cited"}
    assert all(0 <= source < i for i, row in enumerate(rows) for source in row["via"])

    def chain(target):
        row, = [r for r in rows if r.get("entry_id", r["path"]) == target]
        path = [row["kind"]]
        while row["via"]:
            parent, = row["via"]
            row = rows[parent]
            path.append(row["kind"])
        return path

    assert chain("score-claim") == ["claim", "observation", "figure", "table", "run"]
    assert chain("cited") == ["claim", "citation", "run"]
    assert chain("derived.json") == ["citation", "evaluation", "evaluation", "run"]
    assert next(r for r in rows if r.get("entry_id") == "direct")["inputs"] == ["clean"]
    assert before == {p: p.stat().st_mtime_ns for p in lab.rglob("*")}
    assert check(lab) == result
    for private in (str(lab), str(lab.parent), "Private", "new private data", "data/clean.csv"):
        assert private not in json.dumps(result)


def test_manifest_prose_and_sweep_order_have_distinct_impacts(lab):
    manifest = lab / "score/module.json"
    write(manifest, {**read(manifest), "description": "Reworded"})
    report = compare_workflow(lab, lab / SNAPSHOT, workspace=lab)
    assert report["changed"] and not report["workspace"]["review"]
    workflow = lab / "workflow.json"
    data = read(workflow)
    data["sweeps"] = dict(reversed(data["sweeps"].items()))
    write(workflow, data)
    assert {r.get("entry_id") for r in check(lab)["review"] if "entry_id" in r} == {
        "score", "score-claim", "offset", "offset-claim", "cited",
    }


def test_missing_intermediate_and_unavailable_source_columns_are_reported(lab):
    change(lab)
    (lab / "b/report.json").unlink()
    (lab / "table/provenance.json").unlink()
    result = check(lab)
    targets = {r["path"] for r in result["review"]}
    assert {"a/report.json", "derived.json", "plot-score/provenance.json", "plot-offset/provenance.json"} <= targets
    assert {d["code"] for d in result["diagnostics"]} == {"missing_report", "missing_table"}


def test_moved_notebook_uses_only_recorded_digests_and_valid_dependencies(lab):
    change(lab)
    book = lab / "study.json"
    data = read(book)
    for entry in data["entries"]:
        for evidence in entry["files"]:
            evidence["path"] = "elsewhere/never-read"
    write(book, data)
    assert any(r.get("entry_id") == "score-claim" for r in check(lab)["review"])
    data["entries"][0]["depends_on"] = ["score-claim"]
    write(book, data)
    result = check(lab)
    assert not any("entry_id" in r for r in result["review"])
    assert result["diagnostics"][0]["code"] == "invalid_link"


def test_replaced_reports_and_changed_citations_cannot_supply_links(lab):
    change(lab)
    report = compare_workflow(lab, lab / SNAPSHOT)
    index = scan_workspace(lab)
    target = lab / "original/report.json"
    target.symlink_to(target.rename(lab.parent / "moved.json"))
    (lab / "score.json").write_text("{}")
    result = impact.trace(report, lab, index)
    assert {r["path"] for r in result["review"]} == {"point/report.json", "study.json"}
    assert {d["code"] for d in result["diagnostics"]} == {"changed", "missing_report"}


def test_broken_metadata_limits_and_independent_reports(lab, monkeypatch):
    change(lab)
    table = lab / "table/provenance.json"
    doc = read(table)
    doc["transformation"]["columns"][1]["source"] = {"output": ["residual"]}
    write(table, doc)
    write(lab / "broken.json", {**read(lab / "score-evidence.json"), "report": []})
    write(lab / "independent.json", {**read(lab / "original/report.json"),
                                    "workflow_evidence": {"status": "stable", "snapshot_id": "a" * 64}})
    result = check(lab)
    assert not any(r["path"] == "independent.json" for r in result["review"])
    assert {d["path"] for d in result["diagnostics"] if d["code"] == "invalid_link"} == {
        "table/provenance.json", "broken.json",
    }
    monkeypatch.setattr(impact, "_MAX_ROWS", 2)
    result = check(lab)
    assert result["truncated"] and len(result["review"]) == 2
    assert result["diagnostics"][-1]["code"] == "review_limit"


def test_cli_summary_and_json_keep_relative_paths(lab, capsys):
    change(lab)
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers())
    args = ["impact", "check", str(lab), str(lab / SNAPSHOT), "--workspace", str(lab)]
    assert dispatch(parser.parse_args(args)) == 0
    output = capsys.readouterr().out
    assert "study.json #score-claim" in output and "offset-claim" not in output
    assert dispatch(parser.parse_args([*args, "--json"])) == 0
    assert json.loads(capsys.readouterr().out)["workspace"] == check(lab)
    assert dispatch(parser.parse_args([*args[:-1], str(lab / "missing"), "--json"])) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_trace_warns_about_partial_notebooks_only(lab):
    change(lab)
    book = lab / "study.json"
    data = read(book)
    data.update(format_version=2, scope="excerpt")
    write(book, data)
    result = check(lab)
    assert any(r.get("entry_id") == "score-claim" for r in result["review"])
    assert any(d["code"] == "excerpt" for d in result["diagnostics"])
    for version, scope in ((1, "excerpt"), (2.0, "excerpt"), (2, "complete")):
        write(book, {**data, "format_version": version, "scope": scope})
        assert not any(i["kind"] == "study" for i in scan_workspace(lab)["items"])


def test_run_companions_are_only_hints_and_never_opened(lab):
    from praxic.bundle import descriptor_object_name

    run = lab / "original/report.json"
    outputs = read(run)["branches"][0]["outputs"]
    book = lab / "study.json"
    for alias in ("errors", "smoothed"):
        filename = descriptor_object_name(outputs[alias]["$artifact"])
        add_study_entry(book, alias, "observation", alias, files=[("other", f"original/objects/{filename}")])
        (lab / "original/objects" / filename).unlink()
    add_study_entry(book, "summary", "claim", "Saved summary", files=[("other", "original/report_long.csv")])
    (lab / "original/report_long.csv").unlink()
    change(lab)
    result = check(lab)
    rows = result["review"]
    hints = [row for row in rows if row.get("path_only")]
    assert {row["entry_id"] for row in hints} == {"errors", "summary"}
    for row in hints:
        source, = row["path_only"]
        assert rows[source]["path"] == "original/report.json"
        assert "(path only)" in impact.describe(row, rows)[2]
    assert [d["code"] for d in result["diagnostics"]] == ["path_only"]


def test_scan_limit_warns_once_per_missing_source_and_can_be_raised(lab, capsys):
    change(lab)
    for i in range(12):
        shutil.copyfile(lab / "score.json", lab / f"0-{i}.json")
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers())
    args = ["impact", "check", str(lab), str(lab / SNAPSHOT), "--max-files"]
    assert dispatch(parser.parse_args([*args, "10", "--json"])) == 2
    assert "workspace" in json.loads(capsys.readouterr().out)["error"]
    args.extend(["10", "--workspace", str(lab), "--json"])
    assert dispatch(parser.parse_args(args)) == 0
    data = json.loads(capsys.readouterr().out)["workspace"]
    assert data["truncated"]
    assert sorted(d["code"] for d in data["diagnostics"]) == ["max_files", "missing_report", "no_matching_run"]
    assert compare_workflow(lab, lab / SNAPSHOT, workspace=lab, max_files=20000)["workspace"] == check(lab)
