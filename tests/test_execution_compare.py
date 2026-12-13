"""`run_experiment` and `compare()`: branch enumeration and numbering, selection, dry runs and
cache probes, `require_cached`, error handling, and repeats."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from praxic import (
    Artifact,
    Cache,
    CacheMissError,
    Compare,
    RunContext,
    compare,
    run_experiment,
)
from stagekit import StageKit, setup_kit, statuses


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)


def _labels(report) -> list[tuple[int, dict[str, str]]]:
    return [(b.index, b.choice_labels) for b in report.branches]


def test_branches_follow_choice_order_with_nested_and_conditional_choices(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> dict[str, object]:
        size = compare("size", [1, 2])
        method = compare("method", {"fast": "F", "exact": "E"})
        extra = compare("extra", ["x", "y"]) if size == 2 and method == "E" else None
        out = run.run_stage(gen, settings={"tag": f"{size}{method}{extra or ''}"})
        return {"out": out, "method": method}

    report = run_experiment(pipe, cache=cache)
    assert _labels(report) == [
        (0, {"size": "1", "method": "fast"}),
        (1, {"size": "1", "method": "exact"}),
        (2, {"size": "2", "method": "fast"}),
        (3, {"size": "2", "method": "exact", "extra": "x"}),
        (4, {"size": "2", "method": "exact", "extra": "y"}),
    ]
    assert report.branches[1].choices == {"size": 1, "method": "E"}  # values, not labels
    assert report.branches[1]["method"] == "E"
    assert report.branches[4].outputs["out"].path.read_text() == "2Ey"
    assert all(b.ok for b in report.branches)
    assert kit.tags("gen") == ["1F", "1E", "2F", "2Ex", "2Ey"]


def test_compare_spellings_and_invalid_options(kit: StageKit) -> None:
    def pipe(run: RunContext) -> dict[str, object]:
        a = run.compare("a", [1, 2])
        b = compare(Compare(["p"], name="b"))
        c = compare(["only"])  # unnamed: gets a positional name
        return {"v": (a, b, c)}

    report = run_experiment(pipe, cache=Cache(kit.root / "cache"))
    assert [b["v"] for b in report.branches] == [(1, "p", "only"), (2, "p", "only")]

    with pytest.raises(ValueError):
        Compare([])
    with pytest.raises(TypeError):
        Compare("ab")
    with pytest.raises(ValueError, match="Duplicate"):
        run_experiment(lambda run: (compare("k", [1]), compare("k", [2])), cache=Cache(kit.root / "cache"))


def test_choices_must_replay_deterministically(kit: StageKit) -> None:
    calls = []

    def pipe(run: RunContext) -> None:
        calls.append(1)
        # The option list changes between the first branch and its replay.
        compare("k", ["a", "b"] if len(calls) == 1 else ["c", "d"])

    with pytest.raises(RuntimeError, match="Non-deterministic"):
        run_experiment(pipe, cache=Cache(kit.root / "cache"))


def test_select_and_max_branches_keep_global_indices(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> Artifact:
        a = compare("a", ["1", "2", "3"])
        b = compare("b", ["x", "y"])
        return run.run_stage(gen, settings={"tag": a + b})

    sel = run_experiment(pipe, cache=cache, select={"b": "y"})
    assert _labels(sel) == [(1, {"a": "1", "b": "y"}), (3, {"a": "2", "b": "y"}), (5, {"a": "3", "b": "y"})]
    assert sorted(kit.tags("gen")) == ["1y", "2y", "3y"]
    assert sel.selection == {"b": ["y"]}

    both = run_experiment(pipe, cache=cache, select={"a": ["1", "3"], "b": "x"})
    assert [b.index for b in both.branches] == [0, 4]

    first_two = run_experiment(pipe, cache=cache, max_branches=2)
    assert [b.index for b in first_two.branches] == [0, 1]
    assert run_experiment(pipe, cache=cache, max_branches=0).branches == []

    with pytest.raises(ValueError):
        run_experiment(pipe, cache=cache, select={"nope": "x"})
    with pytest.raises(ValueError):
        run_experiment(pipe, cache=cache, select={"b": "zzz"})


def test_dry_run_executes_nothing_and_predicts_the_real_run(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    prefix, leaf = kit.stage("prefix"), kit.stage("leaf")

    def pipe(run: RunContext) -> Artifact:
        shared = run.run_stage(prefix, settings={"tag": "shared"})
        k = compare("k", ["a", "b", "c"])
        return run.run_stage(leaf, inputs={"inp": shared}, settings={"tag": k})

    dry = run_experiment(pipe, cache=cache, dry_run=True)
    assert dry.dry_run
    assert statuses(dry) == [["WOULD_RUN", "WOULD_RUN"], ["REUSED", "WOULD_RUN"], ["REUSED", "WOULD_RUN"]]
    assert kit.runs() == [] and cache.stats().request_count == 0
    predicted = sum(s.status == "WOULD_RUN" for b in dry.branches for s in b.stages)

    real = run_experiment(pipe, cache=cache)
    assert real.cache_misses == predicted == 4
    # Dry-run request keys of stages without placeholder inputs match the real ones.
    assert dry.branches[0].stages[0].request_key == real.branches[0].stages[0].request_key

    warm = run_experiment(pipe, cache=cache, dry_run=True)
    assert statuses(warm) == [["HIT", "HIT"]] * 3
    assert len(kit.runs()) == 4


def test_probe_counts_hits_without_touching_the_cache(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": compare("k", ["a", "b"])})
    run_experiment(lambda run: run.run_stage(gen, settings={"tag": "a"}), cache=cache)
    obj = next(cache.objects_dir.iterdir())
    old = time.time() - 3600
    os.utime(obj, (old, old))

    probe = run_experiment(pipe, cache=cache, dry_run=True, probe_cache=True)
    assert statuses(probe) == [["HIT"], ["WOULD_RUN"]]
    assert abs(obj.stat().st_mtime - old) < 1  # no LRU refresh
    assert list(cache.leases_dir.iterdir()) == []

    run_experiment(pipe, cache=cache, dry_run=True)  # an ordinary lookup refreshes the use time
    assert obj.stat().st_mtime > old + 1800

    with pytest.raises(ValueError):
        run_experiment(pipe, cache=cache, probe_cache=True)


def test_require_cached_refuses_to_execute(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": "x"})
    with pytest.raises(CacheMissError) as info:
        run_experiment(pipe, cache=cache, require_cached=True)
    assert info.value.stage_name == "gen"
    assert kit.runs() == []
    run_experiment(pipe, cache=cache)
    assert statuses(run_experiment(pipe, cache=cache, require_cached=True)) == [["HIT"]]


def test_continue_on_error_records_failures_and_runs_the_rest(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> Artifact:
        k = compare("k", ["ok1", "bad", "ok2"])
        return run.run_stage(gen, settings={"tag": k, "fail": k == "bad"})

    report = run_experiment(pipe, cache=cache, continue_on_error=True)
    assert [b.ok for b in report.branches] == [True, False, True]
    assert report.branches[1].error
    assert kit.tags("gen") == ["ok1", "ok2"]

    with pytest.raises(RuntimeError, match="failing on purpose"):
        run_experiment(pipe, cache=Cache(kit.root / "other"))
    assert kit.tags("gen") == ["ok1", "ok2", "ok1"]  # stopped at the first failure


def test_pipeline_errors_fail_the_branch_not_the_cache(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> None:
        k = compare("k", ["a", "b"])
        run.run_stage(gen, settings={"tag": k})
        if k == "b":
            raise KeyError("pipeline bug")

    report = run_experiment(pipe, cache=cache, continue_on_error=True)
    assert [b.ok for b in report.branches] == [True, False]
    assert "pipeline bug" in report.branches[1].error
    assert cache.stats().request_count == 2  # the stage itself finished and was stored
    StageKit.assert_no_leftovers(cache)


def test_repeats_run_the_stage_again_but_hits_ignore_them(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")
    pipe = lambda run: run.run_stage(gen, settings={"tag": "r"})

    r = run_experiment(pipe, cache=cache, repeats=3, warmup=1)
    trace = r.branches[0].stages[0]
    assert len(kit.runs("gen")) == 4
    bench = trace.execution["benchmark"]
    assert (bench["repeats"], bench["warmup"]) == (3, 1)
    assert trace.execution["nondeterministic_outputs"] == []
    assert trace.warnings == []

    assert statuses(run_experiment(pipe, cache=cache, repeats=5)) == [["HIT"]]
    assert len(kit.runs("gen")) == 4
    with pytest.raises(ValueError):
        run_experiment(pipe, cache=cache, repeats=0)


def test_branch_results_and_report_exports(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> dict[str, object]:
        k = compare("k", ["a", "b"])
        out = run.run_stage(gen, settings={"tag": k})
        return {"out": out, "depth": out.info["depth"] if not run.dry_run else None}

    report = run_experiment(pipe, cache=cache)
    assert [b["depth"] for b in report.branches] == [1, 1]
    data = report.to_dict()
    assert [b["choices"] for b in data["branches"]] == [{"k": "a"}, {"k": "b"}]
    csv_path = kit.root / "report.csv"
    report.save_csv(csv_path, layout="long")
    assert csv_path.read_text().count("\n") >= 3
    assert "gen" in report.format_table()
