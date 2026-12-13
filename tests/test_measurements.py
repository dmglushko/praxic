import json
import sys
from hashlib import sha256

import pytest

from praxic import (
    BranchResult,
    Cache,
    ExperimentReport,
    Stage,
    StageTrace,
    compare,
    run_experiment,
)
from praxic.measurements import audit_measurements

WRITE = "import sys;open(sys.argv[2],'w').write('fixed')"
RANDOM = "import os,sys;open(sys.argv[2],'wb').write(os.urandom(8))"


def stage(name, code):
    return Stage.from_cli(name, binary=sys.executable, extra_args=["-c", code])


def audit(*runs):
    result = audit_measurements(*runs)
    text = json.dumps(result, allow_nan=False, separators=(",", ":"))
    assert json.loads(text) == result
    return result


def observations(result):
    return [o for r in result["requests"] for o in r["observations"]]


def kinds(result):
    return [(o["report"], o["branch"], o["step"], o["kind"]) for o in observations(result)]


def test_cached_and_reused_calls_are_never_counted(tmp_path):
    cache = Cache(tmp_path / "cache")
    shared, labelled = stage("shared", WRITE), stage("labelled", WRITE)

    def pipe(run):
        k = compare("k", ["a", "b"])
        run.run_stage(shared, settings={"tag": "same"})
        with run.stage_group("reference"):
            run.run_stage(labelled, settings={"tag": k})
        return {"k": k}

    first = run_experiment(pipe, cache=cache, repeats=3, warmup=1).save(tmp_path / "first", bundle="none")
    second = run_experiment(pipe, cache=cache, repeats=3).save(tmp_path / "second", bundle="none")
    result = audit(second, first, first / "report.json")

    assert result["status"] == "complete" and result["issues"] == []
    assert result["counts"] == {"fresh": 3, "cached": 5, "reused": 0, "duplicate": 0,
                                "not_run": 0, "unknown": 0, "stage_calls": 8}
    assert [r["sha256"] for r in result["reports"]] == [
        sha256((p / "report.json").read_bytes()).hexdigest() for p in (second, first, first)]
    assert result["reports"][2]["duplicate_of"] == 1
    assert result["flags"] == [{"kind": "duplicate_report", "report": 2, "duplicate_of": 1}]

    by_stage = {r["stage"]: r for r in result["requests"] if r["groups"] == [None]}
    assert by_stage["shared"]["independent_observations"] == 1
    hits = [o for o in by_stage["shared"]["observations"] if o["kind"] == "cached"]
    assert len(hits) == 3 and all(o["same_execution_as"] == [1, 0, 0] for o in hits)
    assert all(o["timing"] is None and o["repeats"] is None for o in hits)

    labelled_requests = [r for r in result["requests"] if r["groups"] == ["reference"]]
    assert len(labelled_requests) == 2
    assert all(r["independent_observations"] == 1 for r in labelled_requests)

    fresh = [o for o in observations(result) if o["kind"] == "fresh"]
    assert {o["report"] for o in fresh} == {1}
    for o in fresh:
        assert (o["repeats"], o["warmup"], o["determinism"]) == (3, 1, "same_bytes")
        wall = o["timing"]["statistics"]["wall_time_s"]
        assert wall["count"] == len(wall["samples"]) == 3
        assert o["timing"]["wall_time_s"] == wall["median"]
        assert o["host"]["cpu_count"] >= 1 and "hostname" in o["host"]
    text = json.dumps(result)
    assert WRITE not in text and "environment" not in text and str(tmp_path) not in text


def test_reuse_within_one_run(tmp_path):
    gen = stage("gen", WRITE)

    def pipe(run):
        compare("k", [1, 2])
        run.run_stage(gen, cache="off")
        return {}

    saved = run_experiment(pipe, cache=Cache(tmp_path / "cache")).save(tmp_path / "run", bundle="none")
    result = audit(saved)
    assert kinds(result) == [(0, 0, 0, "fresh"), (0, 1, 0, "reused")]
    fresh, reused = observations(result)
    assert reused["same_execution_as"] == [0, 0, 0]
    assert fresh["determinism"] == "single_run"
    request, = result["requests"]
    assert request["request_key"] is None and len(request["identity_sha256"]) == 64
    assert request["independent_observations"] == 1


def test_nondeterministic_repeats_and_contradictory_outputs(tmp_path):
    cache = Cache(tmp_path / "cache")
    noisy = stage("noisy", RANDOM)
    a = run_experiment(lambda run: run.run_stage(noisy), cache=cache, repeats=2).save(tmp_path / "a", bundle="none")
    b = run_experiment(lambda run: run.run_stage(noisy, cache="refresh"), cache=cache).save(tmp_path / "b", bundle="none")
    result = audit(a, b)

    assert result["counts"]["fresh"] == 2
    request, = result["requests"]
    assert request["independent_observations"] == 2 and request["content_ids"] is None
    flags = {f["kind"]: f for f in result["flags"]}
    assert flags["nondeterministic_repeats"]["observation"] == [0, 0, 0]
    assert flags["nondeterministic_repeats"]["outputs"] == ["out"]
    variants = flags["contradictory_outputs"]["variants"]
    assert [v["observations"] for v in variants] == [[[0, 0, 0]], [[1, 0, 0]]]
    first = request["observations"][0]
    assert first["determinism"] == "differed" and first["differing_outputs"] == ["out"]


def test_resaved_report_is_not_a_second_execution(tmp_path):
    gen = stage("gen", WRITE)
    saved = run_experiment(lambda run: run.run_stage(gen), cache=Cache(tmp_path / "cache"),
                           repeats=2).save(tmp_path / "run", bundle="none")
    copy = tmp_path / "copy.json"
    copy.write_text(json.dumps(json.loads((saved / "report.json").read_text())))
    result = audit(saved, copy)
    assert kinds(result) == [(0, 0, 0, "fresh"), (1, 0, 0, "duplicate")]
    assert result["flags"] == [{"kind": "duplicate_execution", "observation": [1, 0, 0],
                                "same_execution_as": [0, 0, 0]}]
    assert result["requests"][0]["independent_observations"] == 1
    assert observations(result)[1]["timing"] is None


def synthetic(directory, execution, **trace):
    fields = {"stage": "solve", "cached": False, "request_key": "k" * 64, "content_ids": {"out": "c" * 64},
              "settings": {}, "wall_time_s": 1.0, "max_rss_kb": None, "info": {}, "execution": execution}
    fields.update(trace)
    branch = BranchResult(0, {}, {}, [StageTrace(**fields)], result={"x": 1})
    ExperimentReport([branch], 1.0).save(directory, bundle="none")
    return directory


def test_missing_evidence_stays_unknown(tmp_path):
    result = audit(synthetic(tmp_path / "bare", {}))
    obs, = observations(result)
    assert obs["kind"] == "fresh"
    assert (obs["repeats"], obs["warmup"], obs["determinism"], obs["host"]) == (None, None, "unknown", None)
    assert obs["timing"] == {"time_s": None, "wall_time_s": 1.0, "max_rss_kb": None, "statistics": None}
    assert result["status"] == "incomplete"
    assert result["issues"] == ["1 fresh observation(s) lack a recorded repeat policy or statistics"]

    wrong = {"repeats": 3, "warmup": 0, "wall_time_s": {
        "count": 2, "min": 1.0, "median": 1.5, "mean": 1.5, "max": 2.0, "std": 0.7, "samples": [1.0, 2.0]}}
    result = audit(synthetic(tmp_path / "wrong", {"benchmark": wrong, "command": ["secret"],
                                                  "environment": {"HOME": "/private", "cpu_count": 4}}))
    obs, = observations(result)
    assert obs["timing"]["statistics"] == {"wall_time_s": None}
    assert obs["host"] == {"cpu_count": 4}
    assert "summary is inconsistent" in result["issues"][0]
    assert "secret" not in json.dumps(result) and "/private" not in json.dumps(result)


def test_unknown_status_is_not_counted(tmp_path):
    result = audit(synthetic(tmp_path / "odd", {}, cached=True, reused=True))
    assert result["counts"]["unknown"] == 0  # status HIT wins: cached=True
    path = tmp_path / "odd" / "report.json"
    data = json.loads(path.read_text())
    data["branches"][0]["stages"][0]["status"] = "STRANGE"
    path.write_text(json.dumps(data))
    result = audit(path)
    assert result["counts"]["unknown"] == 1 and result["requests"][0]["independent_observations"] == 0
    assert result["status"] == "incomplete"


@pytest.mark.parametrize("text, message", [
    ('{"saved_run": true, "saved_run": true}', "duplicate JSON key"),
    ('{"saved_run": true, "format_version": 2, "dry_run": false, "branches": [], "x": NaN}', "invalid JSON number"),
    ('{"saved_run": true, "format_version": 2, "dry_run": false, "branches": [], "x": 1e999}', "invalid JSON number"),
    ('{"saved_run": true, "format_version": 2, "dry_run": true, "branches": []}', "dry runs"),
    ('{"saved_run": true, "format_version": 1, "dry_run": false, "branches": []}', "format_version"),
    ('[]', "expected a saved run"),
])
def test_unusable_reports(tmp_path, text, message):
    path = tmp_path / "report.json"
    path.write_text(text)
    result = audit(tmp_path)
    assert result["status"] == "incomplete" and message in result["issues"][0]
    assert result["reports"][0]["sha256"] == sha256(text.encode()).hexdigest()
    assert result["reports"][0]["valid"] is False and result["requests"] == []


def test_arguments(tmp_path):
    with pytest.raises(ValueError):
        audit_measurements()
    with pytest.raises(TypeError):
        audit_measurements(3)
    result = audit(tmp_path / "missing")
    assert result["status"] == "incomplete" and result["reports"][0]["sha256"] is None


def test_duplicate_branch_index_is_skipped(tmp_path):
    path = synthetic(tmp_path / "run", {}) / "report.json"
    data = json.loads(path.read_text())
    data["branches"].append(data["branches"][0])
    path.write_text(json.dumps(data))
    result = audit(path)
    assert "duplicate branch index 0" in result["issues"][0]
    assert result["counts"]["stage_calls"] == 1


def test_distinct_measurements_can_have_identical_samples(tmp_path):
    gen = stage("gen", WRITE)
    cache = Cache(tmp_path / "cache")
    original = run_experiment(lambda run: run.run_stage(gen), cache=cache).save(tmp_path / "original")
    data = json.loads((original / "report.json").read_bytes())
    execution = data["branches"][0]["stages"][0]["execution"]
    assert len(execution["measurement_id"]) == 32
    execution["measurement_id"] = "b" * 32
    other = tmp_path / "other.json"
    other.write_text(json.dumps(data))
    result = audit(original, other)
    assert result["counts"]["fresh"] == 2
    assert {o["measurement_id"] for o in observations(result)} == {
        "b" * 32, json.loads((original / "report.json").read_bytes())["branches"][0]["stages"][0]["execution"]["measurement_id"],
    }
    assert observations(result)[0]["host"]["runner_python"]

    execution["benchmark"]["wall_time_s"]["mean"] += 1
    other.write_text(json.dumps(data))
    assert audit(other)["status"] == "incomplete"


def test_invalid_status_and_empty_report_are_incomplete(tmp_path):
    path = synthetic(tmp_path / "bad", {}) / "report.json"
    data = json.loads(path.read_text())
    data["branches"][0]["stages"][0]["status"] = []
    path.write_text(json.dumps(data))
    assert audit(path)["status"] == "incomplete"
    data.update(branches=[], branch_count=0)
    path.write_text(json.dumps(data))
    assert audit(path)["status"] == "incomplete"


def test_repeated_id_with_changed_identity_is_incomplete(tmp_path):
    gen = stage("gen", WRITE)
    original = run_experiment(lambda run: run.run_stage(gen), cache=Cache(tmp_path / "cache")).save(tmp_path / "run")
    data = json.loads((original / "report.json").read_bytes())
    data["branches"][0]["stages"][0]["request_key"] = "b" * 64
    other = tmp_path / "other.json"
    other.write_text(json.dumps(data))
    result = audit(original, other)
    assert result["status"] == "incomplete"
    assert result["counts"]["unknown"] == 1
    assert "measurement ID" in result["issues"][0]


def test_stable_files_do_not_hide_varying_measurements(tmp_path):
    counter = tmp_path / "count"
    command = """import json, sys
from pathlib import Path
counter = Path(sys.argv[1])
n = int(counter.read_text()) + 1 if counter.exists() else 0
counter.write_text(str(n))
Path(sys.argv[3]).write_text("identical")
info = {"time": n, "score": n, "typed": n == 1 if n == 1 else 1,
        "zero": -0.0 if n == 1 else 0.0, "nested": {"v": [n]}, "fixed": n > 0}
if n == 2:
    info["sometimes"] = None
Path(sys.argv[5]).write_text(json.dumps(info))
"""
    score = Stage.from_cli("score", binary=sys.executable, extra_args=["-c", command, str(counter)],
                           info_flag="--info")

    def pipeline(run):
        return {"score": run.run_stage(score).info["score"]}

    cache = Cache(tmp_path / "cache")
    report = run_experiment(pipeline, cache=cache, repeats=3, warmup=1)
    assert report.branches[0].result == {"score": 3}
    trace = report.branches[0].stages[0]
    assert "final repeat" in trace.warnings[0]
    assert trace.execution["benchmark"]["info_time_s"]["samples"] == [1, 2, 3]
    saved = report.save(tmp_path / "first")
    hit = run_experiment(pipeline, cache=cache).save(tmp_path / "cached")
    result = audit(saved, hit)
    fresh, cached = observations(result)
    assert fresh["determinism"] == "same_bytes"
    assert fresh["varying_info_fields"] == ["nested", "score", "sometimes", "typed", "zero"]
    assert cached["varying_info_fields"] is None
    assert result["flags"] == [{"kind": "varying_info", "request_key": trace.request_key,
                                "observation": [0, 0, 0], "fields": 5}]
    assert result["status"] == "complete"


def test_invalid_info_variation_record_is_incomplete(tmp_path):
    saved = synthetic(tmp_path / "run", {"varying_info_fields": ["time"]})
    result = audit(saved)
    assert "invalid info variation record" in result["issues"][0]
    assert observations(result)[0]["varying_info_fields"] is None


def test_verbose_stage_retains_bounded_failure_tail(tmp_path):
    noisy = stage("verbose", "import sys; print('x' * 200000); sys.exit('y' * 200000 + ' important')")
    with pytest.raises(RuntimeError, match="earlier bytes omitted") as exc:
        run_experiment(lambda run: run.run_stage(noisy), cache=Cache(tmp_path / "cache"))
    assert str(exc.value).endswith("important")
    assert len(str(exc.value)) < 66000


def test_direct_executor_can_capture_all_or_just_the_tail():
    from praxic import ExecutionRequest, LocalExecutor

    executor = LocalExecutor()
    cmd = [sys.executable, "-c", "import sys;print('hello');sys.stderr.write('world')"]
    result = executor.run(ExecutionRequest("logs", cmd))
    assert result.stdout == "hello\n" and result.stderr == "world"
    result = executor.run(ExecutionRequest("logs", cmd, log_tail_bytes=4))
    assert result.stdout == "[2 earlier bytes omitted]\nllo\n"
    assert result.stderr == "[1 earlier bytes omitted]\norld"
    with pytest.raises(ValueError):
        executor.run(ExecutionRequest("logs", cmd, log_tail_bytes=-1))
