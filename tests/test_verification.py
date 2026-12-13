from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from praxic.hashing import blake3_bytes

from praxic.verification import EVIDENCE_FORMAT, PROTOCOL_FORMAT, verify


def _stage(name, time_s=0.5, **kw):
    return {
        "stage": name,
        "status": "MISS",
        "cached": False,
        "reused": False,
        "dry_run": False,
        "time_s": time_s,
        "wall_time_s": time_s + 0.1,
        **kw,
    }


def _branch(index, choices, outputs, *, error=None, stages=None, **kw):
    return {
        "index": index,
        "choices": choices,
        "choice_values": dict(choices),
        "outputs": outputs,
        "wall_time_s": 1.0,
        "error": error,
        "stages": stages if stages is not None else [_stage("solve")],
        **kw,
    }


def _report(branches, **kw):
    return {
        "saved_run": True,
        "format_version": 2,
        "dry_run": False,
        "total_wall_time_s": 2.0,
        "branch_count": len(branches),
        "branches": branches,
        **kw,
    }


GOOD_REPORT = _report(
    [
        _branch(0, {"method": "a", "n": "16"}, {"error": 1e-7, "iterations": 40, "stats": {"mass": 1.0}}),
        _branch(1, {"method": "b", "n": "16"}, {"error": 5e-8, "iterations": 120, "stats": {"mass": 1.0 + 1e-12}}),
    ]
)


def _check(name="error_small", **kw):
    c = {"name": name, "output": "error", "op": "<=", "value": 1e-6}
    c.update(kw)
    return c


def _protocol(*checks, **kw):
    return {"format": PROTOCOL_FORMAT, "version": 1, "checks": list(checks) or [_check()], **kw}


def _write(tmp_path: Path, report, protocol, *, run_dir="run"):
    d = tmp_path / run_dir
    d.mkdir()
    (d / "report.json").write_text(json.dumps(report, indent=2))
    p = tmp_path / "checks.json"
    p.write_text(json.dumps(protocol, indent=2))
    return d, p


def _run(tmp_path, report=GOOD_REPORT, protocol=None):
    d, p = _write(tmp_path, report, protocol or _protocol())
    return verify(d, p)


def test_pass_with_content_ids_and_per_branch_rows(tmp_path):
    d, p = _write(tmp_path, GOOD_REPORT, _protocol(name="demo"))
    ev = verify(d, p)
    assert ev["format"] == EVIDENCE_FORMAT
    assert ev["status"] == "pass"
    assert ev["by_kind"] == {"result": "pass"}
    assert ev["report"]["content_id"] == blake3_bytes((d / "report.json").read_bytes())
    assert ev["protocol"]["content_id"] == blake3_bytes(p.read_bytes())
    assert ev["protocol"]["name"] == "demo"
    assert ev["summary"] == {"pass": 1, "fail": 0, "incomplete": 0}
    rows = ev["checks"][0]["branches"]
    assert [(r["index"], r["status"], r["measured"]) for r in rows] == [(0, "pass", 1e-7), (1, "pass", 5e-8)]
    assert rows[0]["choices"] == {"method": "a", "n": "16"}
    json.dumps(ev, allow_nan=False)  # strict JSON


def test_accepts_report_json_file_path(tmp_path):
    d, p = _write(tmp_path, GOOD_REPORT, _protocol())
    assert verify(d / "report.json", p)["status"] == "pass"
    assert verify(str(d), str(p))["status"] == "pass"


def test_threshold_violation_fails(tmp_path):
    ev = _run(tmp_path, protocol=_protocol(_check(value=6e-8)))
    assert ev["status"] == "fail"
    assert [r["status"] for r in ev["checks"][0]["branches"]] == ["fail", "pass"]


@pytest.mark.parametrize(
    "op,value,extra,expected",
    [
        ("<", 40, {}, ["fail", "fail"]),
        ("<", 41, {}, ["pass", "fail"]),
        (">=", 40, {}, ["pass", "pass"]),
        (">", 40, {}, ["fail", "pass"]),
        ("within", 80, {"tolerance": 40}, ["pass", "pass"]),
        ("within", 80, {"tolerance": 39}, ["fail", "fail"]),
    ],
)
def test_operators(tmp_path, op, value, extra, expected):
    ev = _run(tmp_path, protocol=_protocol(_check(output="iterations", op=op, value=value, **extra)))
    assert [r["status"] for r in ev["checks"][0]["branches"]] == expected


def test_nested_output_and_where(tmp_path):
    proto = _protocol(
        _check("mass", output=["stats", "mass"], op="within", value=1.0, tolerance=1e-9),
        _check("iters_b", output="iterations", value=100, op="<=", where={"method": ["b"], "n": 16}),
    )
    ev = _run(tmp_path, protocol=proto)
    mass, iters = ev["checks"]
    assert mass["status"] == "pass"
    assert [r["index"] for r in iters["branches"]] == [1]
    assert iters["where"] == {"method": ["b"], "n": ["16"]}
    assert iters["status"] == "fail"
    assert ev["status"] == "fail"


def test_fail_dominates_incomplete(tmp_path):
    proto = _protocol(_check("bad", value=1e-9), _check("missing", output="nope"))
    ev = _run(tmp_path, protocol=proto)
    assert [c["status"] for c in ev["checks"]] == ["fail", "incomplete"]
    assert ev["status"] == "fail"


@pytest.mark.parametrize(
    "value,reason",
    [
        ({"$float": "nan"}, "non-finite"),
        ({"$float": "inf"}, "non-finite"),
        (None, "null"),
        ("1e-7", "not a number"),
        (True, "not a number"),
        ([1e-7], "not a number"),
        ({"$artifact": {"content_id": "x"}}, "not a number"),
    ],
)
def test_invalid_measurements_are_incomplete(tmp_path, value, reason):
    report = copy.deepcopy(GOOD_REPORT)
    report["branches"][0]["outputs"]["error"] = value
    ev = _run(tmp_path, report)
    row = ev["checks"][0]["branches"][0]
    assert row["status"] == "incomplete" and row["measured"] is None and reason in row["reason"]
    assert ev["status"] == "incomplete"
    json.dumps(ev, allow_nan=False)


def test_bare_json_nan_is_incomplete(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    report["branches"][0]["outputs"]["error"] = float("nan")
    ev = _run(tmp_path, report)  # json.dumps writes NaN, which json.loads accepts
    assert ev["checks"][0]["branches"][0]["reason"].startswith("non-finite")
    assert ev["status"] == "incomplete"
    json.dumps(ev, allow_nan=False)


def test_missing_output_is_incomplete(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    del report["branches"][1]["outputs"]["error"]
    ev = _run(tmp_path, report)
    assert ev["checks"][0]["branches"][1]["reason"] == "missing output 'error'"
    assert ev["status"] == "incomplete"


def test_dollar_map_outputs_are_unwrapped(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    for b in report["branches"]:
        b["outputs"] = {"$map": {**b["outputs"], "$odd": 1}}
    assert _run(tmp_path, report)["status"] == "pass"


def test_failed_branch_cannot_pass(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    report["branches"][1]["error"] = "RuntimeError: diverged"
    ev = _run(tmp_path, report)
    row = ev["checks"][0]["branches"][1]
    assert row["status"] == "incomplete" and "diverged" in row["reason"]
    assert ev["status"] == "incomplete"


def test_dry_run_report_cannot_pass(tmp_path):
    ev = _run(tmp_path, _report(GOOD_REPORT["branches"], dry_run=True))
    assert ev["status"] == "incomplete"
    assert ev["report"]["dry_run"] is True
    assert all(r["status"] == "incomplete" for r in ev["checks"][0]["branches"])


def test_dry_run_stopped_branch_cannot_pass(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    report["branches"][0]["dry_run_stopped"] = "compare() on a placeholder"
    assert _run(tmp_path, report)["status"] == "incomplete"


def test_empty_report_cannot_pass(tmp_path):
    ev = _run(tmp_path, _report([]))
    assert ev["status"] == "incomplete"
    assert ev["reasons"] == ["report has no branches"]
    assert ev["checks"][0]["reasons"] == ["no branches to check"]


def test_where_matching_nothing_is_incomplete(tmp_path):
    ev = _run(tmp_path, protocol=_protocol(_check(where={"method": "zzz"})))
    assert ev["checks"][0]["status"] == "incomplete"
    assert ev["status"] == "incomplete"


def test_partial_report_cannot_pass(tmp_path):
    ev = _run(tmp_path, _report(GOOD_REPORT["branches"], selection={"method": ["a", "b"]}))
    assert ev["checks"][0]["status"] == "pass"
    assert ev["status"] == "incomplete"


def test_timing_checks_are_separate_and_need_a_fresh_measurement(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    report["branches"][1]["stages"] = [_stage("solve", 0.5, cached=True, status="HIT")]
    proto = _protocol(_check(), {"name": "fast", "stage": "solve", "op": "<=", "value": 1.0})
    ev = _run(tmp_path, report, proto)
    result, timing = ev["checks"]
    assert (result["kind"], timing["kind"]) == ("result", "timing")
    assert timing["measure"] == {"stage": "solve", "metric": "time_s"}
    assert timing["branches"][0]["status"] == "pass"
    assert "cache" in timing["branches"][1]["reason"]
    assert ev["by_kind"] == {"result": "pass", "timing": "incomplete"}
    assert ev["status"] == "incomplete"


def test_timing_metric_group_and_ambiguity(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    stages = [_stage("solve", 0.5, group="reference"), _stage("solve", 3.0)]
    for b in report["branches"]:
        b["stages"] = copy.deepcopy(stages)
    timing = {"name": "t", "stage": "solve", "op": "<=", "value": 1.0}
    ev = _run(tmp_path, report, _protocol(timing))
    assert "ran 2 times" in ev["checks"][0]["branches"][0]["reason"]

    ev = verify(tmp_path / "run", _rewrite(tmp_path, _protocol({**timing, "group": "reference"})))
    assert ev["status"] == "pass"
    ev = verify(tmp_path / "run", _rewrite(tmp_path, _protocol({**timing, "group": None})))
    assert ev["status"] == "fail"
    ev = verify(tmp_path / "run", _rewrite(tmp_path, _protocol({**timing, "group": None, "metric": "wall_time_s", "value": 3.05})))
    assert ev["status"] == "fail"  # wall_time_s = 3.1


def _rewrite(tmp_path, protocol):
    p = tmp_path / "checks.json"
    p.write_text(json.dumps(protocol))
    return p


def test_protocol_content_id_tracks_bytes(tmp_path):
    a = _run(tmp_path)
    (tmp_path / "checks.json").write_text(json.dumps(_protocol()))  # same data, different bytes
    b = verify(tmp_path / "run", tmp_path / "checks.json")
    assert a["protocol"]["content_id"] != b["protocol"]["content_id"]
    assert a["report"]["content_id"] == b["report"]["content_id"]


@pytest.mark.parametrize(
    "protocol,message",
    [
        ([], "JSON object"),
        ({"version": 1, "checks": [_check()]}, "format"),
        (_protocol(version=2), "version"),
        (_protocol(version=True), "version"),
        (_protocol(extra=1), "unknown key"),
        ({"format": PROTOCOL_FORMAT, "version": 1, "checks": []}, "non-empty"),
        (_protocol(_check(), _check()), "duplicate"),
        (_protocol(_check(name="")), "name"),
        (_protocol(_check(op="==")), "op"),
        (_protocol(_check(value="1e-6")), "finite number"),
        (_protocol(_check(value=True)), "finite number"),
        (_protocol(_check(value=float("inf"))), "finite number"),
        (_protocol(_check(op="within")), "tolerance"),
        (_protocol(_check(op="within", tolerance=-1)), "tolerance"),
        (_protocol(_check(tolerance=1)), "tolerance"),
        (_protocol(_check(stage="solve")), "exactly one"),
        (_protocol(_check(output=[])), "output"),
        (_protocol(_check(metric="time_s")), "timing"),
        (_protocol({"name": "t", "stage": "solve", "metric": "cpu", "op": "<", "value": 1}), "metric"),
        (_protocol(_check(where={"method": []})), "where"),
        (_protocol(_check(where={"method": {"x": 1}})), "where"),
        (_protocol(_check(expr="__import__('os')")), "unknown key"),
    ],
)
def test_malformed_protocols_raise(tmp_path, protocol, message):
    d, p = _write(tmp_path, GOOD_REPORT, protocol)
    with pytest.raises(ValueError, match=message):
        verify(d, p)


@pytest.mark.parametrize(
    "report,message",
    [
        ({"format_version": 2, "branches": []}, "saved run"),
        ({"saved_run": True, "branches": []}, "format_version"),
        (_report([], format_version=3), "reads up to 2"),
        ({**_report([]), "branches": {"0": {}}}, "branch"),
    ],
)
def test_unreadable_reports_raise(tmp_path, report, message):
    d, p = _write(tmp_path, report, _protocol())
    with pytest.raises(ValueError, match=message):
        verify(d, p)


def test_invalid_json_and_missing_file(tmp_path):
    d, p = _write(tmp_path, GOOD_REPORT, _protocol())
    p.write_text("{not json")
    with pytest.raises(ValueError, match="not valid JSON"):
        verify(d, p)
    with pytest.raises(FileNotFoundError):
        verify(tmp_path / "nowhere", p)


def test_example_protocol_is_valid(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "checks.json"
    report = copy.deepcopy(GOOD_REPORT)
    for b in report["branches"]:
        b["choices"]["solver"] = "cg"
        b["outputs"] = {"l2_error": 1e-7, "iterations": 40, "diagnostics": {"total_mass": 1.0}}
    d, _ = _write(tmp_path, report, {})
    ev = verify(d, example)
    assert ev["status"] == "pass", ev


def test_unselected_failure_cannot_disappear(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    report["branches"][1]["error"] = "run failed"
    ev = _run(tmp_path, report, _protocol(_check(where={"method": "a"})))
    assert ev["status"] == "incomplete"


def test_rejects_truncated_file(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    report["branches"].pop()
    with pytest.raises(ValueError, match="branch_count"):
        _run(tmp_path, report)


def test_timing_requires_positive_execution_evidence(tmp_path):
    report = copy.deepcopy(GOOD_REPORT)
    del report["branches"][0]["stages"][0]["cached"]
    timing = {"name": "fast", "stage": "solve", "op": "<", "value": 1}
    assert _run(tmp_path, report, _protocol(timing))["status"] == "incomplete"


def test_verify_cli(tmp_path, capsys):
    from praxic.cli import main

    for check, expected, code in [
        (_check(), "pass", 0),
        (_check(value=0), "fail", 1),
        (_check(output="unknown"), "incomplete", 3),
        ({"bad": True}, "error", 2),
    ]:
        d, p = _write(tmp_path, GOOD_REPORT, _protocol(check), run_dir=expected)
        assert main(["verify", str(d), str(p), "--json"]) == code
        assert json.loads(capsys.readouterr().out)["status"] == expected


def test_limited_dynamic_run_cannot_pass(tmp_path):
    from praxic import Cache, compare, load_run, run_experiment

    def pipeline(run):
        if run.dry_run:
            from praxic import DryRunPlaceholderError
            raise DryRunPlaceholderError("input", "out")
        return {"error": compare("method", {"a": 0.0, "b": 1.0})}

    report = run_experiment(pipeline, cache=Cache(tmp_path / "cache"), max_branches=1, cores=2)
    assert len(report.branches) == 1
    directory = report.save(tmp_path / "run")
    assert load_run(directory).report.branch_limit == 1
    p = tmp_path / "checks.json"
    p.write_text(json.dumps(_protocol()))
    assert verify(directory, p)["status"] == "incomplete"
