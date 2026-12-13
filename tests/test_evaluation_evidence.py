"""Saved evidence must keep the coverage of every input to an evaluation."""

from hashlib import sha256
import json
from dataclasses import replace

import pytest

from praxic import (
    Cache, audit_measurements, check_citation, cite_result, evaluate, export_table, inspect_run, load_run,
    run_experiment, verify,
)
from praxic._evidence import complete_report


def sweep(run):
    return {"x": run.compare("x", [1, 2])}


def identity(run, branch):
    return {"x": branch["x"]}


@pytest.fixture
def source(tmp_path):
    return run_experiment(sweep, cache=Cache(tmp_path / "cache")).save(tmp_path / "source")


@pytest.fixture
def protocol(tmp_path):
    def write(**kwargs):
        path = tmp_path / "checks.json"
        path.write_text(json.dumps({
            "format": "praxic-verification-protocol", "version": 1,
            "checks": [{"name": "positive", "output": "x", "op": ">", "value": 0, **kwargs}],
        }))
        return path
    return write


def edit(directory, change):
    path = directory / "report.json"
    report = json.loads(path.read_bytes())
    change(report)
    path.write_text(json.dumps(report))


def test_editing_a_loaded_run_cannot_hide_a_counterexample(tmp_path, protocol):
    source = run_experiment(lambda run: {"x": run.compare("x", [1, -1])},
                            cache=Cache(tmp_path / "cache")).save(tmp_path / "source")
    assert verify(source, protocol())["status"] == "fail"
    saved = load_run(source)
    saved.report.branches = saved.select(x=1)
    with pytest.raises(ValueError, match="changed in memory"):
        evaluate(saved, lambda run, b: pytest.fail("unexpected evaluation"))

    saved = load_run(source)
    saved.branches[1].result["x"] = 1
    with pytest.raises(ValueError, match="changed in memory"):
        evaluate(saved, identity)


def test_evaluator_cannot_change_its_source_before_recording_coverage(source):
    saved = load_run(source)

    def mutate(run, branch):
        saved.report.branch_limit = 10
        return identity(run, branch)

    with pytest.raises(ValueError, match="changed in memory"):
        evaluate(saved, mutate)


def test_a_manually_assembled_run_cannot_claim_a_source_digest(source, tmp_path, protocol):
    saved = load_run(source)
    synthetic = replace(saved, report=replace(saved.report, branches=saved.select(x=1)))
    derived = evaluate(synthetic, identity).save(tmp_path / "derived")
    assert load_run(derived).report.evaluation_sources[0]["report_sha256"] is None
    assert verify(derived, protocol())["status"] == "incomplete"


def test_full_evaluation_keeps_both_a_pass_and_a_counterexample(tmp_path, source, protocol):
    derived = evaluate(source, identity).save(tmp_path / "derived")
    again = evaluate(derived, identity).save(tmp_path / "again")
    for run in (source, derived, again):
        assert verify(run, protocol(op="<", value=2))["status"] == "fail"
        assert verify(run, protocol())["status"] == "pass"
        assert cite_result(run, branch=1, output="x")["coverage"] == "full"
        complete_report((run / "report.json").read_bytes())
    saved = load_run(again)
    assert saved.branches[1].choice_labels == {"x": "2", "source_branch": "1", "source_branch.2": "1"}
    assert [s["report_sha256"] for s in saved.report.evaluation_sources] == [
        sha256((run / "report.json").read_bytes()).hexdigest() for run in (source, derived)
    ]


@pytest.mark.parametrize("decisions", [True, False])
def test_legacy_evaluation_has_unknown_coverage_even_with_a_matching_citation(source, tmp_path, protocol, decisions):
    derived = evaluate(source, identity).save(tmp_path / "derived")
    citation = cite_result(derived, branch=0, output="x")

    def legacy(data):
        data.pop("evaluation_sources")
        if not decisions:
            for row in data["branches"]:
                row.pop("decisions")

    edit(derived, legacy)
    raw = (derived / "report.json").read_bytes()
    citation["report_sha256"] = sha256(raw).hexdigest()
    saved = load_run(derived)
    assert len(saved.branches) == 2
    result = verify(derived, protocol())
    assert result["status"] == "incomplete"
    assert "legacy evaluation" in " ".join(result["reasons"])
    assert check_citation(derived, citation)["status"] == "incomplete"
    assert inspect_run(derived)["status"] == audit_measurements(derived)["status"] == "incomplete"
    with pytest.raises(ValueError, match="evaluation source"):
        cite_result(derived, branch=0, output="x")
    with pytest.raises(ValueError, match="evaluation source"):
        complete_report(raw)
    with pytest.raises(ValueError, match="original run"):
        evaluate(saved, identity)


def test_ordinary_typed_source_branch_choice_keeps_known_coverage(tmp_path, protocol):
    def pipeline(run):
        return {"x": run.compare("source_branch", [1, 2])}

    path = run_experiment(pipeline, cache=Cache(tmp_path / "cache")).save(tmp_path / "ordinary")
    assert verify(path, protocol())["status"] == "pass"
    assert cite_result(path, branch=0, output="x")["coverage"] == "full"


@pytest.mark.parametrize("options,coverage", [
    ({"select": {"x": "1"}}, "selected"),
    ({"max_branches": 1}, "limited"),
    ({"select": {"x": "2"}, "max_branches": 1}, "selected_limited"),
    ({"max_branches": 99}, "limited"),
    ({"continue_on_error": True}, "failed"),
])
def test_partial_evaluation_survives_reload_and_derivation(tmp_path, protocol, options, coverage):
    def experiment(run):
        row = sweep(run)
        if coverage == "failed" and row["x"] == 2:
            raise RuntimeError("diverged")
        return row

    source = run_experiment(experiment, cache=Cache(tmp_path / "cache"), **options).save(
        tmp_path / "source", allow_partial=True)
    saved = load_run(source)
    derived = evaluate(saved, identity).save(tmp_path / "derived")
    loaded = load_run(derived)
    record, = loaded.report.evaluation_sources
    assert record["report_sha256"] == saved.source_revision
    assert record["included"] == [b.index for b in saved.successful]
    assert record["failed"] == ([1] if coverage == "failed" else [])
    assert record["selection"] == saved.report.selection
    assert record["branch_limit"] == saved.report.branch_limit
    copy = loaded.report.save(tmp_path / "copy")
    again = evaluate(copy, identity).save(tmp_path / "again")
    for run in (source, derived, copy, again):
        check = protocol(op="<", value=2) if record["included"] == [0] else protocol()
        evidence = verify(run, check)
        assert evidence["status"] == "incomplete" and evidence["reasons"]
        if run != source:
            assert evidence["checks"][0]["status"] == "pass"
        assert inspect_run(run)["status"] == "incomplete"
        assert audit_measurements(run)["status"] == "incomplete"
        with pytest.raises(ValueError):
            complete_report((run / "report.json").read_bytes())
        if coverage == "failed":
            with pytest.raises(ValueError):
                cite_result(run, branch=0, output="x")
        else:
            assert cite_result(run, branch=load_run(run).branches[0].index, output="x")["coverage"] == coverage


def test_source_and_evaluation_filters_stay_separate(tmp_path, protocol):
    source = run_experiment(sweep, cache=Cache(tmp_path / "cache"), max_branches=1).save(tmp_path / "source")

    def expand(run, branch):
        return {"x": branch["x"] * run.compare("x", [2, 3, 4])}

    report = evaluate(source, expand, select={"x": ["3", "4"]})
    assert report.selection == {"eval.x": ["3", "4"]}
    assert report.branch_limit is None and len(report.branches) == 2
    derived = report.save(tmp_path / "derived", allow_partial=True)
    assert verify(derived, protocol())["status"] == "incomplete"
    assert cite_result(derived, branch=2, output="x")["coverage"] == "selected_limited"
    again = evaluate(derived, identity, max_branches=1)
    assert again.evaluation_sources[-1]["omitted"] == [2]
    assert again.evaluation_sources[-1]["included"] == [1]
    assert verify(again.save(tmp_path / "again"), protocol())["status"] == "incomplete"


@pytest.mark.parametrize("change", [
    lambda b: b["decisions"][0].update(label="2"),
    lambda b: b.update(decisions=None),
    lambda b: b.update(index=10),
    lambda b: b.update(dry_run=True),
    lambda b: b.update(dry_run_stopped="placeholder"),
    lambda b: b.update(stages=[{"dry_run": True, "status": "WOULD_RUN"}]),
    lambda b: b.update(stages=[{"stage": "solve", "dry_run": False, "status": "UNKNOWN"}]),
    lambda b: b.update(stages=[{"stage": "solve", "status": "MISS"}]),
    lambda b: b.update(stages=[{"stage": "solve", "status": "MISS", "dry_run": False, "cached": True}]),
    lambda b: b.update(stages=[None]),
])
def test_bad_row_cannot_hide_behind_where_or_evaluation(tmp_path, source, protocol, change):
    edit(source, lambda report: change(report["branches"][0]))
    assert verify(source, protocol())["checks"][0]["branches"][0]["status"] == "incomplete"
    assert verify(source, protocol(where={"x": "2"}))["status"] == "incomplete"
    assert inspect_run(source)["status"] == "incomplete"
    assert audit_measurements(source)["status"] == "incomplete"
    assert export_table(source, tmp_path / "table", columns={"x": "x"})["status"] == "incomplete"
    with pytest.raises(ValueError):
        cite_result(source, branch=1, output="x")
    with pytest.raises(ValueError):
        complete_report((source / "report.json").read_bytes())
    with pytest.raises(ValueError):
        evaluate(source, identity)


@pytest.mark.parametrize("patch", [
    {"dry_run": True}, {"branch_count": 3}, {"selection": {}},
    {"workflow_evidence": {"status": "changed"}}, {"workflow_evidence": None},
    {"max_branches": 2, "branch_limit": 3},
])
def test_incomplete_or_contradictory_source_rejected_before_pipeline(source, patch):
    edit(source, lambda report: report.update(patch))
    with pytest.raises(ValueError):
        evaluate(source, lambda run, b: pytest.fail("unexpected evaluation"))


@pytest.mark.parametrize("change", [
    lambda s: s.update(included=[0]),
    lambda s: s.update(report_sha256="bad"),
    lambda s: s.update(failed=[1]),
    lambda s: s.update(choice="absent"),
])
def test_malformed_lineage_cannot_pass(tmp_path, source, protocol, change):
    derived = evaluate(source, identity).save(tmp_path / "derived")
    edit(derived, lambda report: change(report["evaluation_sources"][0]))
    assert verify(derived, protocol())["status"] == "incomplete"
    with pytest.raises(ValueError):
        load_run(derived)
    with pytest.raises(ValueError):
        cite_result(derived, branch=1, output="x")


def test_legacy_report_without_decisions_and_with_limit_alias(tmp_path, source, protocol):
    def legacy(report):
        report["format_version"] = 1
        for branch in report["branches"]:
            del branch["decisions"]

    edit(source, legacy)
    assert verify(source, protocol())["status"] == "pass"
    assert all(b.decisions is None for b in evaluate(source, identity).branches)
    edit(source, lambda report: report.update(max_branches=2))
    saved = load_run(source)
    assert saved.report.branch_limit == 2
    copy = saved.report.save(tmp_path / "copy")
    assert verify(copy, protocol())["status"] == "incomplete"
    assert verify(evaluate(copy, identity).save(tmp_path / "derived"), protocol())["status"] == "incomplete"


def test_unchecked_nonfinite_json_does_not_pass(source, protocol):
    edit(source, lambda report: report.update(total_wall_time_s=float("nan")))
    assert verify(source, protocol())["status"] == "incomplete"
    with pytest.raises(ValueError):
        load_run(source)


def test_later_evaluation_cannot_hide_failed_evaluation_branch(tmp_path, source, protocol):
    def analysis(run, branch):
        if branch["x"] == 2:
            raise RuntimeError("diverged")
        return identity(run, branch)

    derived = evaluate(source, analysis, continue_on_error=True).save(tmp_path / "derived")
    again = evaluate(derived, identity).save(tmp_path / "again")
    assert verify(again, protocol())["status"] == "incomplete"
    assert load_run(again).report.evaluation_sources[-1]["failed"] == [1]
