"""Static workflow editing and publication."""

import json
import shutil
from copy import deepcopy
from pathlib import Path

import pytest

from praxic.authoring import WorkflowDraft
from praxic.workflow import WorkflowError, load_workflow

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"
SERIES = "table/csv/series"


@pytest.fixture
def root(tmp_path):
    for folder in ("data", "smooth", "score"):
        shutil.copytree(EXAMPLE / folder, tmp_path / folder)
    return tmp_path


@pytest.fixture
def existing(root):
    return Path(shutil.copy(EXAMPLE / "workflow.json", root))


def test_build_without_execution(root):
    marker = root / "executed"
    (root / "smooth/smooth.py").write_text(f"open({str(marker)!r}, 'w').close()")
    draft = WorkflowDraft(root)
    draft.add_node("smooth", root / "smooth")
    draft.add_node("score", "score/module.json")
    draft.add_input("signal", "data/signal.csv", SERIES)
    draft.add_input("clean", root / "data/clean.csv", SERIES)
    assert draft.sources("smooth", "signal") == ["inputs.signal", "inputs.clean"]
    with pytest.raises(WorkflowError, match="missing required input"):
        draft.save()
    assert not draft.path.exists()
    draft.connect("smooth", "signal", "inputs.signal")
    draft.connect("score", "reference", "inputs.clean")
    draft.connect("score", "estimate", "smooth.smoothed")
    draft.set_setting("smooth", "method", "median")
    draft.set_sweep("smooth", "window", "size", [1, 5])
    with pytest.raises(WorkflowError, match="select at least"):
        draft.validate()
    draft.select("artifacts", "estimate", "smooth.smoothed")
    draft.select("metrics", "error", "score.rmse")
    snapshot = draft.validate()
    assert not draft.path.exists()
    assert draft.save() == root / "workflow.json"
    assert snapshot == load_workflow(root)
    assert snapshot.branches == 2
    assert draft.data["inputs"]["clean"]["path"] == "data/clean.csv"
    assert draft.data["nodes"]["smooth"]["module"] == "smooth"
    assert not marker.exists()


def test_round_trip(existing):
    original = existing.read_bytes()
    draft = WorkflowDraft.open(existing.parent)
    draft.save()
    assert existing.read_bytes() == original
    expected = json.loads(original)
    draft.disconnect("score", "reference")
    with pytest.raises(WorkflowError, match="score.reference"):
        draft.save()
    assert existing.read_bytes() == original
    draft.connect("score", "reference", "inputs.signal")
    expected["nodes"]["score"]["inputs"]["reference"] = "inputs.signal"
    draft.select("metrics", "max_error", None)
    del expected["metrics"]["max_error"]
    draft.save()
    assert WorkflowDraft.open(existing).data == expected
    draft.connect("score", "reference", "inputs.clean")
    draft.save()
    assert load_workflow(existing).nodes == draft.data["nodes"]


def test_removal_requires_explicit_edits(existing):
    draft = WorkflowDraft.open(existing)
    with pytest.raises(WorkflowError, match="feeds"):
        draft.remove_input("clean")
    with pytest.raises(WorkflowError, match="feeds"):
        draft.remove_node("smooth")
    with pytest.raises(WorkflowError, match="selected"):
        draft.remove_node("score")
    assert draft.data == json.loads(existing.read_bytes())
    draft.disconnect("score", "reference")
    draft.remove_input("clean")
    draft.connect("score", "reference", "inputs.signal")
    draft.connect("score", "estimate", "inputs.signal")
    draft.select("artifacts", "smoothed", None)
    draft.remove_node("smooth")
    assert list(draft.modules) == ["score"]
    assert draft.validate().sweeps == {}
    assert (draft.root / "data/clean.csv").exists()


def test_multiple_and_cycles(root):
    manifest = root / "smooth/module.json"
    data = json.loads(manifest.read_bytes())
    data["inputs"]["signal"].update(multiple=True, type="table")
    manifest.write_text(json.dumps(data))
    draft = WorkflowDraft(root)
    for name in ("a", "b", "c"):
        draft.add_node(name, "smooth")
    draft.add_input("raw", "data/signal.csv", SERIES)
    draft.bind("a", "signal", "inputs.raw")
    draft.connect("b", "signal", "a.smoothed")
    draft.connect("c", "signal", "b.smoothed")
    draft.connect("c", "signal", "inputs.raw")
    assert draft.sources("a", "signal") == ["inputs.raw"]
    assert draft.sources("b", "signal") == ["inputs.raw", "a.smoothed"]
    with pytest.raises(WorkflowError, match="cyclic"):
        draft.connect("a", "signal", "c.smoothed")
    draft.select("artifacts", "out", "c.smoothed")
    draft.save()
    draft = WorkflowDraft.open(root)
    port = draft.data["nodes"]["c"]["inputs"]
    for bad in ([], ["inputs.raw", "missing.output"]):
        with pytest.raises(WorkflowError):
            draft.bind("c", "signal", bad)
    assert port["signal"] == ["b.smoothed", "inputs.raw"]
    draft.disconnect("c", "signal", "inputs.raw")
    assert port["signal"] == ["b.smoothed"]
    draft.bind("c", "signal", ["inputs.raw", "a.smoothed"])
    assert draft.validate().nodes["c"]["inputs"]["signal"] == ["inputs.raw", "a.smoothed"]


def test_shared_sweep(existing):
    draft = WorkflowDraft.open(existing)
    draft.add_node("second", "smooth")
    draft.connect("second", "signal", "inputs.signal")
    draft.set_sweep("second", "window", "window")
    with pytest.raises(WorkflowError, match="already in use"):
        draft.set_sweep("smooth", "window", "window", [3])
    draft.set_setting("smooth", "window", 3)
    assert draft.validate().sweeps["window"] == [1, 5, 9]
    draft.set_sweep("second", "window", "width", [3, 5])
    assert "window" not in draft.validate().sweeps
    draft.clear_setting("second", "window")
    assert draft.validate().sweeps == {"method": ["mean", "median"]}


def test_rejected_edits_are_atomic(existing):
    draft = WorkflowDraft.open(existing)
    before = deepcopy(draft.data)
    for method, args in [
        (draft.add_node, ("inputs", "smooth")), (draft.add_node, ("smooth", "score")),
        (draft.add_input, ("bad", "data/clean.csv", "Bad!")),
        (draft.add_input, ("clean", "data/clean.csv", SERIES)),
        (draft.add_input, ("new", "missing", SERIES)),
        (draft.bind, ("smooth", "signal", ["inputs.clean"])),
        (draft.connect, ("smooth", "signal", "score.errors")),
        (draft.set_setting, ("smooth", "window", False)),
        (draft.set_sweep, ("smooth", "window", "window", [2, 2])),
        (draft.set_sweep, ("smooth", "window", "new", [1, 52])),
        (draft.set_sweep, ("smooth", "window", "series", [1])),
        (draft.select, ("metrics", "series", "score.rmse")),
        (draft.select, ("artifacts", "new", "score.rmse")),
    ]:
        with pytest.raises(WorkflowError):
            method(*args)
        assert draft.data == before


def test_paths_and_revisions(existing):
    root = existing.parent
    first = WorkflowDraft.open(existing)
    second = WorkflowDraft.open(existing)
    (root / "outside").symlink_to(EXAMPLE, target_is_directory=True)
    for path in (EXAMPLE / "smooth", "../smooth", "outside/smooth"):
        with pytest.raises(WorkflowError):
            first.add_node("extra", path)
    with pytest.raises(WorkflowError):
        first.add_input("extra", "outside/data/clean.csv", SERIES)
    new = WorkflowDraft(root)
    new.add_node("filter", "smooth")
    new.add_input("raw", "data/signal.csv", SERIES)
    new.connect("filter", "signal", "inputs.raw")
    new.select("artifacts", "out", "filter.smoothed")
    with pytest.raises(WorkflowError, match="exists"):
        new.save()
    first.set_setting("smooth", "method", "median")
    first.save()
    second.clear_setting("smooth", "window")
    with pytest.raises(WorkflowError, match="changed"):
        second.save()
    assert WorkflowDraft.open(root).data == first.data
    existing.unlink()
    existing.symlink_to(EXAMPLE / "workflow.json")
    with pytest.raises(WorkflowError, match="regular"):
        first.save()
    with pytest.raises(WorkflowError, match="regular"):
        WorkflowDraft.open(root)


def test_save_rechecks_files(existing):
    draft = WorkflowDraft.open(existing)
    (existing.parent / "data/clean.csv").unlink()
    for check in (draft.validate, draft.save, lambda: load_workflow(existing)):
        with pytest.raises(WorkflowError, match="missing file"):
            check()


def test_failed_update_leaves_original_and_no_temp_files(existing, monkeypatch):
    draft = WorkflowDraft.open(existing)
    original = existing.read_bytes()
    contents = set(existing.parent.iterdir())
    draft.clear_setting("smooth", "method")

    def fail(source, target):
        raise OSError("replace failed")

    monkeypatch.setattr("praxic.authoring.os.replace", fail)
    with pytest.raises(WorkflowError, match="replace failed"):
        draft.save()
    assert existing.read_bytes() == original
    assert set(existing.parent.iterdir()) == contents


def test_cannot_rewrite_declared_input(existing):
    draft = WorkflowDraft.open(existing)
    draft.add_input("self", existing, "file")
    with pytest.raises(WorkflowError, match="declared input"):
        draft.save()
    assert "self" not in load_workflow(existing).inputs


def test_label_edits_preserve_types_and_names(tmp_path):
    draft = WorkflowDraft(tmp_path)
    for value in (True, 1, 1.0, "1"):
        draft.set_label("seed", value)
        assert type(draft.data["labels"]["seed"]) is type(value)
    for bad in ([], {}, float("inf"), float("nan")):
        with pytest.raises(WorkflowError):
            draft.set_label("seed", bad)
    with pytest.raises(WorkflowError):
        draft.set_label("invalid.name", 1)
    assert draft.data["labels"] == {"seed": "1"}
    draft.set_label("seed", None)
    assert draft.data["labels"] == {}
