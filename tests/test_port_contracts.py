"""Declared file properties across workflows, packages and live module calls."""

import json
import shutil
from pathlib import Path

import pytest

from praxic import Cache, run_experiment
from praxic.authoring import WorkflowDraft
from praxic.impact import compare_workflow, snapshot_workflow
from praxic.modules import (
    ModuleError, Port, check_connection, inspect_module, install_module, load_module,
    pack_module, port_mismatch, run_module, validate_module,
)
from praxic.project import pack_project, restore_project
from praxic.workflow import WorkflowError, load_workflow, plan_workflow, run_workflow

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"
SERIES = "table/csv/series"
PROPERTIES = {"unit": "m/s", "dtype": "float64", "shape": [60], "frame": "lab"}


@pytest.fixture
def project(tmp_path):
    return shutil.copytree(EXAMPLE, tmp_path / "example")


def declare(path, section, key, contract):
    data = json.loads(path.read_text())
    data[section][key]["contract"] = contract
    path.write_text(json.dumps(data))


@pytest.mark.parametrize(("contract", "message"), [
    (None, "nonempty object"), ({}, "nonempty object"), ([], "nonempty object"),
    ({"units": "m"}, "units"), ({"dtype": 32}, "dtype"), ({"unit": ""}, "unit"),
    ({"frame": " lab"}, "frame"), ({"unit": "m\ns"}, "unit"), ({"shape": "3"}, "shape"),
    *[({"shape": [None, size]}, "shape[1]") for size in (True, 1.0, -1, 0, "3", [])],
])
def test_strict_declarations(project, contract, message):
    declare(project / "smooth/module.json", "outputs", "smoothed", contract)
    problem = validate_module(project / "smooth")[0]
    assert "smoothed" in problem and "contract" in problem and message in problem
    declare(project / "workflow.json", "inputs", "clean", contract)
    with pytest.raises(WorkflowError) as error:
        load_workflow(project)
    assert "inputs.clean" in str(error.value) and message in str(error.value)


@pytest.mark.parametrize(("key", "different"), [
    ("unit", "cm/s"), ("dtype", "float32"), ("frame", "Lab"), ("shape", [None]),
    ("shape", [60, 1]), ("shape", []),
])
def test_directional_requirements(key, different):
    source = Port("out", SERIES, contract=PROPERTIES)
    target = Port("in", "table", contract={key: PROPERTIES[key]})
    assert port_mismatch(source, target) is None
    assert port_mismatch(source, Port("in", "file")) is None
    assert key in port_mismatch({"type": SERIES}, target)
    assert key in port_mismatch({"type": SERIES, "contract": {key: different}}, target)
    assert "type" in port_mismatch(source, Port("in", "table/csv/series/detail"))


def test_shape_and_draft(project):
    declare(project / "score/module.json", "inputs", "estimate", {"shape": [None, 3]})
    (project / "workflow.json").rename(project / "original.json")
    draft = WorkflowDraft(project)
    draft.add_node("score", "score")
    draft.add_node("smooth", "smooth")
    draft.add_input("raw", "data/signal.csv", SERIES)
    offered = {"shape": [60, 3]}
    draft.add_input("vectors", "data/signal.csv", SERIES, contract=offered)
    offered["shape"].clear()
    draft.add_input("unknown", "data/signal.csv", SERIES, contract={"shape": [60, None]})
    with pytest.raises(WorkflowError, match="shape"):
        draft.add_input("bad", "data/signal.csv", SERIES, contract={"shape": [False]})
    assert "bad" not in draft.data["inputs"]
    assert draft.sources("score", "estimate") == ["inputs.vectors"]
    with pytest.raises(WorkflowError, match="cannot feed"):
        draft.connect("score", "estimate", "smooth.smoothed")
    draft.connect("score", "estimate", "inputs.vectors")
    draft.connect("score", "reference", "inputs.raw")
    draft.connect("smooth", "signal", "inputs.raw")
    draft.select("metrics", "rmse", "score.rmse")
    assert WorkflowDraft.open(draft.save()).sources("score", "estimate") == ["inputs.vectors"]


def test_reject_before_execution(project, tmp_path):
    marker = tmp_path / "executed"
    (project / "smooth/smooth.py").write_text(f"open({str(marker)!r}, 'w').close()")
    declare(project / "smooth/module.json", "outputs", "smoothed", PROPERTIES)
    declare(project / "score/module.json", "inputs", "estimate", {"unit": "km/h"})
    with pytest.raises(ModuleError, match="unit.*km/h.*m/s"):
        check_connection(load_module(project / "smooth"), "smoothed", load_module(project / "score"), "estimate")
    with pytest.raises(WorkflowError, match="smooth.smoothed.*score.estimate.*unit"):
        run_workflow(project, cache=Cache(tmp_path / "cache"))
    declare(project / "smooth/module.json", "inputs", "signal", {"shape": [None]})
    with pytest.raises(WorkflowError, match="inputs.signal.*smooth.signal.*shape"):
        run_workflow(project, cache=Cache(tmp_path / "cache"))
    assert not marker.exists()


def test_restore_and_run(project, tmp_path):
    declare(project / "workflow.json", "inputs", "signal", PROPERTIES)
    declare(project / "smooth/module.json", "inputs", "signal", {"unit": "m/s"})
    declare(project / "smooth/module.json", "outputs", "smoothed", PROPERTIES)
    declare(project / "score/module.json", "inputs", "estimate", {**PROPERTIES, "shape": [None]})
    archive = tmp_path / "smooth.zip"
    pack_module(project / "smooth", archive)
    assert inspect_module(archive)["outputs"][0]["contract"] == PROPERTIES
    assert install_module(archive, tmp_path / "module").outputs["smoothed"].contract == PROPERTIES
    archive = tmp_path / "example.praxic"
    pack_project(project, archive, include_inputs=True)
    restored = tmp_path / "restored"
    restore_project(archive, restored)
    assert snapshot_workflow(restored) == snapshot_workflow(project)
    cache = Cache(tmp_path / "cache")
    assert plan_workflow(restored, probe_cache=True, cache=cache)["inputs"]["signal"]["contract"] == PROPERTIES
    assert len(run_workflow(restored, cache=cache).branches) == 6
    assert run_workflow(project, cache=cache, require_cached=True).cache_hits == 12


def test_impact(project):
    before = snapshot_workflow(project)
    assert set(before["inputs"]["signal"]) == {"type", "sha256"}
    declare(project / "workflow.json", "inputs", "signal", PROPERTIES)
    report = compare_workflow(project, before)
    assert report["direct"] == {"smooth": ["inputs.signal"]}
    assert report["downstream"] == ["score"]
    assert "float64" not in json.dumps(report)
    declare(project / "smooth/module.json", "outputs", "smoothed", PROPERTIES)
    assert compare_workflow(project, report["current"])["direct"] == {"smooth": ["contract"]}


def test_standalone_and_lazy_provenance(project, tmp_path):
    cache = Cache(tmp_path / "cache")
    signal = project / "data/signal.csv"
    declare(project / "smooth/module.json", "outputs", "smoothed", PROPERTIES)
    declare(project / "score/module.json", "inputs", "estimate", {"frame": "lab"})
    smooth, score = load_module(project / "smooth"), load_module(project / "score")
    good = run_module(smooth, {"signal": signal}, cache=cache)["smoothed"]
    declare(project / "smooth/module.json", "outputs", "smoothed", {"frame": "body"})
    other = load_module(project / "smooth")
    bad = run_module(other, {"signal": signal}, cache=cache)["smoothed"]
    assert bad.cached
    for value in (bad, signal, cache.raw_file(signal)):
        with pytest.raises(ModuleError, match="estimate.*contract"):
            run_module(score, {"estimate": value, "reference": signal}, cache=cache)
    assert run_module(score, {"estimate": good, "reference": signal}, cache=cache)["errors"].path.is_file()

    def pipeline(run):
        with run.lazy():
            result = smooth.run(run, inputs={"signal": signal})["smoothed"]
            return score.run(run, inputs={"estimate": result, "reference": signal})

    assert run_experiment(pipeline, cache=cache).cache_hits == 2


def test_optional_multiple_checks_every_member(project):
    path = project / "smooth/module.json"
    manifest = json.loads(path.read_text())
    manifest["inputs"]["more"] = {
        "type": "file", "optional": True, "multiple": True, "contract": {"shape": []},
    }
    path.write_text(json.dumps(manifest))
    draft = WorkflowDraft.open(project)
    draft.validate()
    draft.add_input("scalar", "data/signal.csv", SERIES, contract={"shape": []})
    draft.add_input("vector", "data/clean.csv", SERIES, contract={"shape": [1]})
    with pytest.raises(WorkflowError, match="inputs.vector.*smooth.more.*contract.shape"):
        draft.bind("smooth", "more", ["inputs.scalar", "inputs.vector"])
    assert "more" not in draft.data["nodes"]["smooth"]["inputs"]
    draft.bind("smooth", "more", ["inputs.scalar"])
    draft.validate()
