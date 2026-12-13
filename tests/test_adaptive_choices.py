"""Adaptive experiments: choices and loops that depend on stage outputs read while the experiment
runs, how parallel and selected runs discover them, and what a dry run can and cannot see."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from praxic import Artifact, Cache, DryRunPlaceholderError, RunContext, compare, run_experiment
from stagekit import StageKit, setup_kit, statuses


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StageKit:
    return setup_kit(tmp_path, monkeypatch)


def _rows(report) -> list[tuple[int, dict[str, str]]]:
    return [(b.index, b.choice_labels) for b in report.branches]


def _late_choice_pipe(kit: StageKit):
    """Branch `b` opens a further choice only after reading its first stage's output."""
    first, second = kit.stage("first"), kit.stage("second")

    def pipe(run: RunContext) -> dict[str, Artifact]:
        k = compare("k", ["a", "b"])
        out = run.run_stage(first, settings={"tag": k})
        late = compare("late", ["p", "q", "r"]) if out.path.read_text() == "b" else "-"
        return {"leaf": run.run_stage(second, inputs={"inp": out}, settings={"tag": f"{k}{late}"})}

    return pipe


EXPECTED_LATE = [(0, {"k": "a"}), (1, {"k": "b", "late": "p"}), (2, {"k": "b", "late": "q"}),
                 (3, {"k": "b", "late": "r"})]


def test_choice_after_a_stage_output_read_runs_sequentially(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    report = run_experiment(_late_choice_pipe(kit), cache=cache)
    assert _rows(report) == EXPECTED_LATE
    assert all(b.ok for b in report.branches)
    assert kit.tags("first") == ["a", "b"]  # "b" ran once for its three branches
    # The later branches find the entry the first "b" branch stored (looked up once, still a hit).
    assert [b.stages[0].status for b in report.branches] == ["MISS", "MISS", "HIT", "HIT"]
    assert sorted(kit.tags("second")) == ["a-", "bp", "bq", "br"]


@pytest.mark.parametrize("options", [{"cores": 3}, {"select": {"k": ["a", "b"]}}],
                         ids=["parallel", "selected"])
def test_planned_runs_discover_late_choices_while_running(kit: StageKit, options: dict) -> None:
    report = run_experiment(_late_choice_pipe(kit), cache=Cache(kit.root / "cache"), **options)
    assert all(b.ok for b in report.branches), [b.error for b in report.branches]
    assert _rows(report) == EXPECTED_LATE  # same branches and indices as a sequential run
    assert sorted(kit.tags("first")) == ["a", "b"]
    assert sorted(kit.tags("second")) == ["a-", "bp", "bq", "br"]


def test_selecting_a_late_label_and_reusing_the_cache(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    run_experiment(_late_choice_pipe(kit), cache=cache)
    for options in ({}, {"cores": 2}):
        sel = run_experiment(_late_choice_pipe(kit), cache=cache, select={"late": ["q", "r"]}, **options)
        # Labels and order only: the deselected late sibling "p" is never queued, so the numbering of
        # choices found while running counts only the branches that were found.
        assert [b.choice_labels for b in sel.branches] == [labels for _, labels in EXPECTED_LATE[2:]]
        assert sel.cache_misses == 0
    assert len(kit.runs()) == 6


def test_cold_dry_run_stops_a_branch_at_its_first_output_read(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    dry = run_experiment(_late_choice_pipe(kit), cache=cache, dry_run=True)
    assert kit.runs() == []
    # Branch "a" also reads its output (to compare it), so both stop there; the late choice is invisible.
    assert _rows(dry) == [(0, {"k": "a"}), (1, {"k": "b"})]
    assert statuses(dry) == [["WOULD_RUN"], ["WOULD_RUN"]]
    for branch in dry.branches:
        assert branch.ok
        assert branch.dry_run_stopped and "first" in branch.dry_run_stopped


def test_dry_run_probe_of_a_warm_cache_sees_the_late_choices(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    run_experiment(_late_choice_pipe(kit), cache=cache)
    probe = run_experiment(_late_choice_pipe(kit), cache=cache, dry_run=True, probe_cache=True)
    assert _rows(probe) == EXPECTED_LATE
    assert all(s.status == "HIT" for b in probe.branches for s in b.stages)
    assert all(b.dry_run_stopped is None for b in probe.branches)


def _adaptive_loop(kit: StageKit, *, guard: bool, max_cycles: int = 6):
    """An adaptive refinement loop: each cycle refines the previous output and stops once the
    stage reports `status == "done"` (after 1 cycle for "coarse", 3 for "fine")."""
    seed, refine = kit.stage("seed"), kit.stage("refine")

    def pipe(run: RunContext) -> dict[str, object]:
        level = compare("level", {"coarse": 2, "fine": 4})
        cur = run.run_stage(seed, settings={"tag": "s"})
        cycles = 0
        for cycle in range(max_cycles):
            cur = run.run_stage(refine, inputs={"inp": cur}, settings={"tag": f"c{cycle}", "done_at": level})
            cycles += 1
            if guard and run.dry_run:
                continue
            if cur.info["status"] == "done":
                break
        return {"cycles": cycles, "result": cur}

    return pipe


def test_adaptive_loop_stops_on_stage_info(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    seq = run_experiment(_adaptive_loop(kit, guard=True), cache=cache)
    assert [b["cycles"] for b in seq.branches] == [1, 3]
    assert seq.branches[1].outputs["result"].path.read_text() == "s>c0>c1>c2"
    assert kit.tags("refine") == ["c0", "c0", "c1", "c2"]  # nothing past either stop
    par = run_experiment(_adaptive_loop(kit, guard=True), cache=Cache(kit.root / "par"), cores=2)
    assert [b["cycles"] for b in par.branches] == [1, 3]


def test_guarded_dry_run_over_counts_and_unguarded_stops_at_the_read(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    # With a `run.dry_run` guard the loop can't see when it would stop: it predicts every cycle.
    guarded = run_experiment(_adaptive_loop(kit, guard=True), cache=cache, dry_run=True)
    assert [b["cycles"] for b in guarded.branches] == [6, 6]
    assert all(b.dry_run_stopped is None for b in guarded.branches)
    # Without one, the branch stops cleanly at the first read of a placeholder.
    unguarded = run_experiment(_adaptive_loop(kit, guard=False), cache=cache, dry_run=True)
    assert statuses(unguarded) == [["WOULD_RUN", "WOULD_RUN"], ["REUSED", "WOULD_RUN"]]
    assert all(b.dry_run_stopped for b in unguarded.branches)
    assert kit.runs() == []

    # Once the cache is warm, a probing dry run follows the real loop exactly.
    run_experiment(_adaptive_loop(kit, guard=True), cache=cache)
    probe = run_experiment(_adaptive_loop(kit, guard=False), cache=cache, dry_run=True, probe_cache=True)
    assert [b["cycles"] for b in probe.branches] == [1, 3]
    assert all(s.status == "HIT" for b in probe.branches for s in b.stages)


def test_dry_run_placeholders_refuse_every_read(kit: StageKit) -> None:
    cache = Cache(kit.root / "cache")
    gen, down = kit.stage("gen"), kit.stage("down")
    seen: dict[str, object] = {}

    def pipe(run: RunContext) -> None:
        art = run.run_stage(gen, settings={"tag": "x"})
        seen["content_id"] = art.content_id
        seen["name"] = art.path.name
        for what, read in {
            "path": lambda: art.path.read_text(),
            "open": lambda: open(art.path),  # noqa: SIM115
            "info": lambda: art.info["status"],
            "info_get": lambda: art.info.get("status"),
            "info_len": lambda: len(art.info),
            "execution": lambda: art.execution["wall_time_s"],
        }.items():
            try:
                read()
            except DryRunPlaceholderError as exc:
                seen[what] = exc.stage
        # A placeholder can still feed a downstream stage, which is then a would-run too.
        d = run.run_stage(down, inputs={"inp": art}, settings={"tag": "d"})
        seen["down_key"] = d.request_key

    report = run_experiment(pipe, cache=cache, dry_run=True)
    assert statuses(report) == [["WOULD_RUN", "WOULD_RUN"]]
    assert str(seen["content_id"]).startswith("dryrun:")
    assert seen["name"] == "out.txt"
    for what in ("path", "open", "info", "info_get", "info_len", "execution"):
        assert seen.get(what) == "gen", what
    first_key = seen["down_key"]
    run_experiment(pipe, cache=cache, dry_run=True)
    assert seen["down_key"] == first_key  # placeholder ids are deterministic
    assert kit.runs() == []


def test_choice_count_read_from_a_stage_output(kit: StageKit) -> None:
    """The number of options itself comes from a stage output (like a candidate count)."""
    count, work = kit.stage("count"), kit.stage("work")

    def pipe(run: RunContext) -> dict[str, object]:
        n_out = run.run_stage(count, settings={"tag": "n", "payload": "3"})
        if run.dry_run:
            return {}
        i = compare("candidate", [str(j) for j in range(int(n_out.path.read_text()))])
        return {"out": run.run_stage(work, inputs={"inp": n_out}, settings={"tag": i})}

    expected = [(0, {"candidate": "0"}), (1, {"candidate": "1"}), (2, {"candidate": "2"})]
    seq = run_experiment(pipe, cache=Cache(kit.root / "seq"))
    assert _rows(seq) == expected
    par = run_experiment(pipe, cache=Cache(kit.root / "par"), cores=3)
    assert _rows(par) == expected
    assert [b.outputs["out"].path.read_text() for b in par.branches] == ["3>0", "3>1", "3>2"]
    # The guarded dry run sees one branch and no candidates.
    dry = run_experiment(pipe, cache=Cache(kit.root / "dry"), dry_run=True)
    assert _rows(dry) == [(0, {})]
