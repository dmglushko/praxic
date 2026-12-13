"""Operation counts and replay invariants for bounded local discovery."""

import gc
import threading
import weakref

import pytest

from praxic import Cache, Compare, driver, run_experiment


def test_parallel_cap_bounds_discovery_and_sibling_paths(tmp_path, monkeypatch):
    visits = []
    steps = []
    step = driver._ChoiceStep

    def counted(*args, **kwargs):
        steps.append(args)
        return step(*args, **kwargs)

    monkeypatch.setattr(driver, "_ChoiceStep", counted)

    def grid(run):
        visits.append(run.dry_run)
        return {name: run.compare(name, range(12)) for name in ("a", "b", "c")}

    report = run_experiment(grid, cache=Cache(tmp_path), cores=2, max_branches=1)
    assert visits == [True, False]
    assert len(steps) == 3
    assert report.branch_limit == 1
    assert report.branches[0].choices == {"a": 0, "b": 0, "c": 0}
    assert [d["options"] for d in report.branches[0].decisions] == [12, 12, 12]


@pytest.mark.parametrize("cores", [1, 2])
def test_selected_cap_scans_to_matches_and_validates_other_labels(tmp_path, cores):
    visited = []

    def grid(run):
        a = run.compare("a", range(20))
        b = run.compare("b", range(a + 1))
        if run.dry_run:
            visited.append((a, b))

    options = dict(cache=Cache(tmp_path), max_branches=2, cores=cores)
    report = run_experiment(grid, select={"b": "1"}, **options)
    assert [b.index for b in report.branches] == [2, 4]
    assert visited == [(0, 0), (1, 0), (1, 1), (2, 0), (2, 1)]
    assert report.branch_limit == 2 and report.selection == {"b": ["1"]}
    with pytest.raises(ValueError, match="no option labelled '20'"):
        run_experiment(grid, select={"b": ["1", "20"]}, **options)


@pytest.mark.parametrize("cores", [1, 2])
def test_capped_adaptive_paths_keep_gaps_and_count_new_leaves(tmp_path, cores):
    def adaptive(run):
        k = run.compare("k", range(6))
        if not run.dry_run and k == 1:
            run.compare("late", range(8))

    report = run_experiment(adaptive, cache=Cache(tmp_path), cores=cores,
                            select={"k": ["1", "4"]}, max_branches=4)
    assert [(b.index, b.choices) for b in report.branches] == [
        (1, {"k": 1, "late": 0}), (2, {"k": 1, "late": 1}),
        (3, {"k": 1, "late": 2}), (6, {"k": 4}),
    ]


def test_replay_digests_ranges_once_and_matches_explicit_options(tmp_path, monkeypatch):
    axis = range(170, -10, -3)
    cache = Cache(tmp_path)
    expected = run_experiment(lambda run: run.compare(list(axis)), cache=cache)
    digested = []
    digest = driver.value_digest

    def counted(value):
        digested.append(value)
        return digest(value)

    monkeypatch.setattr(driver, "value_digest", counted)
    result = run_experiment(lambda run: run.compare(range(170, -10, -3)), cache=cache)
    assert digested == list(axis)
    assert [b.decisions for b in result.branches] == [b.decisions for b in expected.branches]
    assert [b.result for b in result.branches] == list(axis)


def test_capped_replay_checks_unselected_range_labels(tmp_path):
    def drift(run):
        # The selected first value and the option count are the same in both runs.
        run.compare("x", range(4) if run.dry_run else range(0, 8, 2))

    with pytest.raises(RuntimeError, match="ordered option labels changed"):
        run_experiment(drift, cache=Cache(tmp_path), cores=2, max_branches=1)


def test_compare_from_range_is_still_mutable(tmp_path):
    spec = Compare(range(3))

    def drift(run):
        run.compare(spec)
        spec.values[-1] = 4

    with pytest.raises(RuntimeError, match="one of its other labels changed"):
        run_experiment(drift, cache=Cache(tmp_path))


def test_dispatch_releases_finished_threads_without_resetting_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(driver, "_MAX_BRANCH_THREADS", 1)
    first = []

    def adaptive(run):
        run.compare("seed", [0])
        if run.dry_run:
            return
        i = run.compare("late", range(20))
        if i == 0:
            first.append(weakref.ref(threading.current_thread()))
        if i == 1 and (previous := first[0]()) is not None:
            previous.join()  # Ensure terminal cleanup even if the dispatcher woke up first.
        if i == 4:
            gc.collect()
            assert first[0]() is None

    report = run_experiment(adaptive, cache=Cache(tmp_path), cores=2, max_branches=6, select={"seed": "0"})
    assert [b.index for b in report.branches] == list(range(6))
