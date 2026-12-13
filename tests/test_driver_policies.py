"""Ordered calls of the same request must honor each call's cache policy."""

from itertools import product

import pytest

from praxic import Cache, Stage, _launch_control, run_experiment


@pytest.fixture
def copy(tmp_path):
    source = tmp_path / "input"
    source.write_text("A")
    stage = Stage.from_cli("copy", binary="cp", input_flags={"source": ""}, output_flags={"out": ""})

    def call(run, mode):
        return run.run_stage(stage, inputs={"source": source}, cache=mode)

    return call


# Second call's status, by first call. A warm read is a hit, not a fresh execution.
MODES = ("use", "read_only", "refresh", "off")
COLD = {
    "use":       ("HIT",  "HIT",  "REUSED", "REUSED"),
    "read_only": ("MISS", "REUSED", "MISS", "REUSED"),
    "refresh":   ("HIT",  "HIT",  "REUSED", "REUSED"),
    "off":       ("MISS", "REUSED", "MISS", "REUSED"),
}
WARM = {
    "use":       ("HIT", "HIT", "MISS",   "MISS"),
    "read_only": ("HIT", "HIT", "MISS",   "MISS"),
    "refresh":   ("HIT", "HIT", "REUSED", "REUSED"),
    "off":       ("HIT", "HIT", "MISS",   "REUSED"),
}


@pytest.mark.parametrize("cores,lazy", [(1, False), (2, False), (2, True)])
@pytest.mark.parametrize("warm", [False, True])
def test_ordered_cache_modes(tmp_path, copy, cores, lazy, warm):
    for first, second in product(MODES, repeat=2):
        cache = Cache(tmp_path / f"{first}-{second}")
        if warm:
            run_experiment(lambda run: copy(run, "use"), cache=cache)

        def pipeline(run):
            run.wait(copy(run, first))  # Keep the order explicit even inside a lazy scope.
            return copy(run, second)

        report = run_experiment(pipeline, cache=cache, cores=cores, lazy=lazy)
        stages = report.branches[0].stages
        expected = (WARM if warm else COLD)[first][MODES.index(second)]
        assert [s.status for s in stages] == [
            "HIT" if warm and first in ("use", "read_only") else "MISS", expected,
        ], (first, second)
        assert [s.cache_mode for s in stages] == [first, second]
        published = warm or bool({"use", "refresh"} & {first, second})
        assert cache.stats().request_count == int(published), (first, second)
        for trace in stages:
            if trace.cache_mode in ("use", "refresh"):
                assert trace.request_key and trace.outputs["out"].path.parent == cache.objects_dir


@pytest.mark.parametrize("cores", [1, 2])
def test_publication_after_ephemeral_execution_respects_budget(tmp_path, copy, cores):
    cache = Cache(tmp_path / "cache")

    def pipeline(run):
        copy(run, "off")
        return copy(run, "refresh")

    plan = run_experiment(pipeline, cache=cache, dry_run=True, probe_cache=True)
    assert [s.status for s in plan.branches[0].stages] == ["WOULD_RUN", "WOULD_RUN"]
    with _launch_control.workflow_budget(1) as control:
        with pytest.raises(_launch_control.BudgetExceeded):
            run_experiment(pipeline, cache=cache, cores=cores, continue_on_error=True)
        assert control.used == 1
    assert cache.stats().request_count == 0


def test_planned_refresh_supersedes_a_warm_hit(tmp_path, copy):
    cache = Cache(tmp_path / "cache")
    run_experiment(lambda run: copy(run, "use"), cache=cache)

    def pipeline(run):
        for mode in ("use", "refresh", "use"):
            copy(run, mode)

    plan = run_experiment(pipeline, cache=cache, dry_run=True, probe_cache=True)
    assert [s.status for s in plan.branches[0].stages] == ["HIT", "WOULD_RUN", "REUSED"]
    result = run_experiment(pipeline, cache=cache)
    first, refresh, last = result.branches[0].stages
    assert [first.status, refresh.status, last.status] == ["HIT", "MISS", "HIT"]
    assert last.execution["measurement_id"] == refresh.execution["measurement_id"] != first.execution["measurement_id"]


def test_lazy_reader_joins_refresh_over_earlier_ephemeral_result(tmp_path, copy, monkeypatch):
    import threading

    from praxic import driver

    started = threading.Event()
    joined = threading.Event()
    execute = driver.execute_stage
    wait_for = driver._Scheduler.wait_for

    def hold_refresh(*args, **kwargs):
        if kwargs["mode"] == "refresh":
            started.set()
            assert joined.wait(10)
        return execute(*args, **kwargs)

    def signal_join(*args, **kwargs):
        joined.set()
        return wait_for(*args, **kwargs)

    monkeypatch.setattr(driver, "execute_stage", hold_refresh)
    monkeypatch.setattr(driver._Scheduler, "wait_for", signal_join)

    def pipeline(run):
        run.wait(copy(run, "off"))
        copy(run, "refresh")
        if not run.dry_run:
            assert started.wait(10)
        return copy(run, "read_only")

    report = run_experiment(pipeline, cache=Cache(tmp_path / "cache"), cores=2, lazy=True)
    ephemeral, writer, reader = report.branches[0].stages
    assert reader.status == "REUSED"
    assert reader.execution["measurement_id"] == writer.execution["measurement_id"] != ephemeral.execution["measurement_id"]
