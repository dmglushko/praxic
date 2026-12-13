"""Static sweep planning must produce the same branches as ordinary callable replay."""

import json
from dataclasses import asdict

import pytest

from praxic import Cache, RunContext, run_experiment
from praxic import driver
from praxic.workflow import Workflow, load_workflow


def synthetic(root, sweeps):
    module = root / "emit"
    module.mkdir()
    (module / "module.json").write_text(json.dumps({
        "praxic_module": 1, "name": "emit", "version": "1", "entry": "main.py",
        "inputs": {}, "outputs": {"out": {"type": "file", "ext": ".txt"}},
        "settings": {key: {"type": "int"} for key in sweeps},
    }))
    (module / "main.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        "args = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n"
        "Path(args.pop('--out')).write_text(str(args))\n"
    )
    (root / "workflow.json").write_text(json.dumps({
        "praxic_workflow": 1, "sweeps": sweeps,
        "nodes": {"emit": {"module": "emit", "settings": {k: {"sweep": k} for k in sweeps}}},
        "artifacts": {"output": "emit.out"},
    }))
    return load_workflow(root)


def evidence(report):
    return [(b.index, b.choices, b.choice_labels, b.decisions,
             [asdict(step) for step in b._path], [s.request_key for s in b.stages])
            for b in report.branches]


@pytest.mark.parametrize("cores", [1, 2])
@pytest.mark.parametrize("select,limit,indices", [
    ({"z": ["9", "2", "9"], "b": "4"}, None, [1, 3, 9, 11]),
    ({"a": "7"}, 3, [2, 3, 6]),
    (None, 2, [0, 1]),
])
def test_matches_callable_and_reuses_cache(tmp_path, cores, select, limit, indices):
    workflow = synthetic(tmp_path, {"z": [2, 5, 9], "a": [3, 7], "b": [8, 4]})
    options = dict(cache=Cache(tmp_path / "cache"), select=select, max_branches=limit, cores=cores)
    original = run_experiment(lambda run: workflow(run), **options)
    assert [b.index for b in original.branches] == indices
    for extra in (dict(dry_run=True, probe_cache=True), dict(require_cached=True)):
        report = run_experiment(workflow, **options, **extra)
        assert report.cache_hits == len(indices)
        assert evidence(report) == evidence(original)
        assert report.selection == original.selection
        assert report.branch_limit == limit


@pytest.mark.parametrize("selected", [True, False])
def test_large_sweep_visits_only_requested_points(tmp_path, monkeypatch, selected):
    sweeps = {f"x{i}": list(range(10)) for i in range(7)}
    workflow = synthetic(tmp_path, sweeps)
    assert workflow.branches == 10_000_000

    def unexpected(*args, **kwargs):
        pytest.fail("full discovery of a ten-million-point sweep")

    monkeypatch.setattr(driver, "_discover_branch_paths", unexpected)
    branch = driver._DiscoveredBranch
    planned = []

    def bounded(path, *args, **kwargs):
        planned.append(path)
        assert len(planned) <= 2
        return branch(path, *args, **kwargs)

    monkeypatch.setattr(driver, "_DiscoveredBranch", bounded)
    cache = Cache(tmp_path / "cache")
    before = set(cache.root.rglob("*"))
    report = run_experiment(
        workflow, cache=cache, select={k: "9" for k in sweeps} if selected else None,
        max_branches=None if selected else 2, cores=2, dry_run=selected, probe_cache=selected,
    )
    assert [b.index for b in report.branches] == ([9_999_999] if selected else [0, 1])
    assert len(planned) == len(report.branches)
    if selected:
        assert set(cache.root.rglob("*")) == before
        assert report.branches[0].choices == dict.fromkeys(sweeps, 9)


@pytest.mark.parametrize("select", [{"absent": "0"}, {"x": ["0", "4"]}])
def test_validation_precedes_limit(tmp_path, select):
    workflow = synthetic(tmp_path, {"x": [0, 1]})
    options = dict(cache=Cache(tmp_path / "cache"), select=select, max_branches=1)
    with pytest.raises(ValueError) as expected:
        run_experiment(lambda run: workflow(run), **options)
    with pytest.raises(ValueError) as actual:
        run_experiment(workflow, **options)
    assert str(actual.value) == str(expected.value)
    assert not run_experiment(workflow, select=select, max_branches=0,
                              cache=Cache(tmp_path / "cache")).branches


def test_overrides_keep_dynamic_choices(tmp_path):
    workflow = synthetic(tmp_path, {"x": [0, 1]})

    class ExtraChoice(Workflow):
        def __call__(self, run):
            run.compare("extra", [2, 3])
            return super().__call__(run)

    class ExtraContext(RunContext):
        def compare(self, name, options):
            super().compare("extra", [2, 3])
            return super().compare(name, options)

    for pipeline, context in ((ExtraChoice(**vars(workflow)), RunContext), (workflow, ExtraContext)):
        report = run_experiment(pipeline, context_type=context, cache=Cache(tmp_path / "cache"),
                                dry_run=True, select={"extra": "3"})
        assert [b.index for b in report.branches] == [2, 3]


def test_no_sweeps_still_has_one_point(tmp_path):
    workflow = synthetic(tmp_path, {})
    report = run_experiment(workflow, cache=Cache(tmp_path / "cache"), max_branches=2, dry_run=True)
    assert [(b.index, b.decisions) for b in report.branches] == [(0, [])]
