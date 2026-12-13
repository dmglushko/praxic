"""Check the optional pandas adapter after a real run has been saved and reloaded."""

import sys
from pathlib import Path

import pytest

from praxic import Cache, compare, load_run, run_experiment

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))
from stagekit import setup_kit


def test_saved_dataframes(tmp_path, monkeypatch):
    pd = pytest.importorskip("pandas")
    stage = setup_kit(tmp_path, monkeypatch).stage("gen")

    def pipeline(run):
        tag = compare("tag", ["01", "02"])
        first = run.run_stage(stage, settings={"tag": tag})
        run.run_stage(stage, inputs={"inp": first}, settings={"tag": tag})
        return {"score": int(tag) / 4, "selected": tag == "02"}

    report = run_experiment(pipeline, cache=Cache(tmp_path / "cache"))
    saved = load_run(report.save(tmp_path / "run"))
    wide = saved.to_dataframe()
    long = saved.to_dataframe(layout="long")
    assert wide["tag"].tolist() == ["01", "02"]
    assert wide["gen#0.depth"].tolist() == [1, 1]
    assert wide["gen#1.depth"].tolist() == [2, 2]
    assert long["branch"].tolist() == [0, 0, 1, 1]
    assert long["step_index"].tolist() == [0, 1, 0, 1]
    assert long["gen.depth"].tolist() == [1, 2, 1, 2]
    for frame, repeats in ((wide, 1), (long, 2)):
        assert isinstance(frame, pd.DataFrame)
        assert pd.api.types.is_float_dtype(frame["res.score"])
        assert pd.api.types.is_bool_dtype(frame["res.selected"])
        assert frame["res.score"].tolist() == [0.25] * repeats + [0.5] * repeats
        assert frame["res.selected"].tolist() == [False] * repeats + [True] * repeats
