"""Parallel local runs (`run_experiment(cores=N)`): branches really run side by side within the
core budget, a request two branches make runs once, results match a sequential run, the first
failure stops the rest, and `run.lazy()` overlaps independent calls of one branch."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from praxic import Artifact, Cache, RunContext, compare, run_experiment
from stagekit import StageKit, pid_is_gone, setup_kit, statuses, wait_until


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)


def _max_overlap(records: list[dict[str, Any]]) -> int:
    """Most [start, end] intervals that overlap at one moment."""
    events = sorted([(r["start"], 1) for r in records] + [(r["end"], -1) for r in records])
    now = best = 0
    for _, delta in events:
        now += delta
        best = max(best, now)
    return best


def test_branches_run_concurrently(kit: StageKit) -> None:
    gen = kit.stage("gen")
    rendezvous = kit.root / "rdv"

    def pipe(run: RunContext) -> Artifact:
        k = compare("k", ["a", "b", "c"])
        return run.run_stage(gen, settings={"tag": k, "rendezvous": str(rendezvous), "peers": 3})

    report = run_experiment(pipe, cache=Cache(kit.root / "cache"), cores=3)
    assert all(b.ok for b in report.branches), [b.error for b in report.branches]
    # Each stage waited until all three had started: only possible if they ran at the same time.
    assert [b.stages[0].info["together"] for b in report.branches] == [True, True, True]
    assert [b.index for b in report.branches] == [0, 1, 2]


def test_core_budget_bounds_concurrency(kit: StageKit) -> None:
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> Artifact:
        k = compare("k", [f"b{i}" for i in range(5)])
        return run.run_stage(gen, settings={"tag": k, "sleep": 0.3})

    report = run_experiment(pipe, cache=Cache(kit.root / "cache"), cores=2)
    assert all(b.ok for b in report.branches)
    assert len(kit.runs("gen")) == 5
    assert _max_overlap(kit.runs("gen")) <= 2

    # A stage that needs both cores runs alone.
    wide = kit.stage("wide")

    def wide_pipe(run: RunContext) -> Artifact:
        k = compare("k", ["x", "y", "z"])
        return run.run_stage(wide, settings={"tag": k, "sleep": 0.2}, resources={"cpus": 2})

    run_experiment(wide_pipe, cache=Cache(kit.root / "cache"), cores=2)
    assert _max_overlap(kit.runs("wide")) == 1


def test_shared_request_runs_once_and_waiters_reuse_it(kit: StageKit) -> None:
    prefix, leaf = kit.stage("prefix"), kit.stage("leaf")

    def pipe(run: RunContext) -> Artifact:
        shared = run.run_stage(prefix, settings={"tag": "shared", "sleep": 0.4})
        k = compare("k", ["1", "2", "3", "4"])
        return run.run_stage(leaf, inputs={"inp": shared}, settings={"tag": k})

    for mode in ("use", "refresh", "off"):
        cache = Cache(kit.root / f"cache_{mode}")
        before = len(kit.runs("prefix"))
        report = run_experiment(pipe, cache=cache, cores=4, stage_cache_modes={"prefix": mode})
        assert all(b.ok for b in report.branches), [b.error for b in report.branches]
        assert len(kit.runs("prefix")) - before == 1, mode
        assert sorted(b.stages[0].status for b in report.branches) == ["MISS", "REUSED", "REUSED", "REUSED"]
        assert len({b.stages[0].content_ids["out"] for b in report.branches}) == 1
        StageKit.assert_no_leftovers(cache, ephemeral=mode != "off")


def test_parallel_and_sequential_runs_agree(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    mesh, solve = kit.stage("mesh"), kit.stage("solve")

    def pipe(run: RunContext) -> dict[str, Any]:
        m = compare("mesh", ["coarse", "fine"])
        grid = run.run_stage(mesh, settings={"tag": m, "sleep": 0.1})
        s = compare("solver", {"x": 1, "y": 2})
        return {"sol": run.run_stage(solve, inputs={"inp": grid}, settings={"tag": f"s{s}"})}

    par = run_experiment(pipe, cache=cache, cores=4)
    seq = run_experiment(pipe, cache=cache)
    assert [(b.index, b.choice_labels) for b in par.branches] == [(b.index, b.choice_labels) for b in seq.branches]
    assert [b.outputs["sol"].content_id for b in par.branches] == [b.outputs["sol"].content_id for b in seq.branches]
    assert all(s == ["HIT", "HIT"] for s in statuses(seq))
    assert len(kit.runs("mesh")) == 2 and len(kit.runs("solve")) == 4


def test_first_failure_stops_the_other_branches(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> Artifact:
        k = compare("k", ["slow", "bad", "never1", "never2"])
        return run.run_stage(gen, settings={"tag": k, "sleep": 60.0 if k == "slow" else 0.3, "fail": k == "bad"})

    start = time.monotonic()
    with pytest.raises(RuntimeError, match="failing on purpose"):
        run_experiment(pipe, cache=cache, cores=2)
    assert time.monotonic() - start < 30
    started = {r["tag"]: r["pid"] for r in kit.starts("gen")}
    assert set(started) == {"slow", "bad"}  # nothing new started after the failure
    assert wait_until(lambda: pid_is_gone(started["slow"])), "the running sibling was not killed"
    assert cache.stats().request_count == 0
    StageKit.assert_no_leftovers(cache)


def test_continue_on_error_keeps_the_other_branches(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen = kit.stage("gen")

    def pipe(run: RunContext) -> Artifact:
        k = compare("k", ["a", "bad", "c", "d"])
        return run.run_stage(gen, settings={"tag": k, "fail": k == "bad"})

    report = run_experiment(pipe, cache=cache, cores=2, continue_on_error=True)
    assert [b.ok for b in report.branches] == [True, False, True, True]
    assert sorted(kit.tags("gen")) == ["a", "c", "d"]


def test_lazy_calls_of_one_branch_overlap_and_dependants_wait(kit: StageKit) -> None:
    left, right, join = kit.stage("left"), kit.stage("right"), kit.stage("join")
    rendezvous = kit.root / "rdv"

    def pipe(run: RunContext) -> dict[str, Any]:
        with run.lazy():
            a = run.run_stage(left, settings={"tag": "L", "rendezvous": str(rendezvous), "peers": 2})
            b = run.run_stage(right, settings={"tag": "R", "rendezvous": str(rendezvous), "peers": 2})
            c = run.run_stage(join, inputs={"inp": [a, b]}, settings={"tag": "J"})
        return {"a": a, "c": c}

    report = run_experiment(pipe, cache=Cache(kit.root / "cache"), cores=2)
    branch = report.branches[0]
    assert branch.ok, branch.error
    assert [s.stage for s in branch.stages] == ["left", "right", "join"]  # call order
    assert [s.info.get("together") for s in branch.stages[:2]] == [True, True]
    assert branch.outputs["c"].path.read_text() == "L>R>J"
    join_start = kit.runs("join")[0]["start"]
    assert all(r["end"] <= join_start for r in kit.runs("left") + kit.runs("right"))

    # Outside a parallel run the same pipeline runs eagerly, one call after another.
    seq = run_experiment(lambda run: run.run_stage(left, settings={"tag": "solo"}), cache=Cache(kit.root / "c2"))
    assert statuses(seq) == [["MISS"]]


def test_thread_counts_are_runtime_only(kit: StageKit) -> None:
    gen = kit.stage("gen")
    cache = Cache(kit.root / "cache")
    pipe = lambda run: run.run_stage(gen, settings={"tag": compare("k", ["a", "b"])})
    par = run_experiment(pipe, cache=cache, cores=2)
    # The runtime thread env a parallel run adds is not part of the request key.
    assert statuses(run_experiment(pipe, cache=cache)) == [["HIT"], ["HIT"]]
    assert [b.stages[0].request_key for b in par.branches] == [
        b.stages[0].request_key for b in run_experiment(pipe, cache=cache).branches]
    # An explicit thread count is, and must fit the core budget.
    explicit = run_experiment(lambda run: run.run_stage(gen, settings={"tag": "a"}, threads=2), cache=cache)
    assert statuses(explicit) == [["MISS"]]
    with pytest.raises(ValueError):
        run_experiment(lambda run: run.run_stage(gen, settings={"tag": "a"}, threads=4), cache=cache, cores=2)
