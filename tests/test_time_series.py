"""Check the generated forecasting code against hand-calculated daily demand."""

import json
import runpy

import pytest

from praxic.cli import main


@pytest.fixture
def project(tmp_path, capsys):
    root = tmp_path / "forecast"
    assert main(["new", str(root), "--preset", "time-series", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["preset"] == "time-series"
    module = runpy.run_path(str(root / "experiment/experiment.py"))
    return module["measure"], json.loads((root / "data.json").read_text())


@pytest.mark.parametrize("method,weeks,predictions,total_error,terms", [
    ("trailing-mean", 1, [[16] * 3, [13] * 3, [17] * 3], 30, 21),
    ("trailing-mean", 2, [[14] * 3, [14.5] * 3, [15] * 3], 17.5, 42),
    ("weekday-mean", 1, [[14, 16, 18], [11, 13, 15], [15, 17, 19]], 30, 9),
    ("weekday-mean", 2, [[12, 14, 16], [12.5, 14.5, 16.5], [13, 15, 17]], 13.5, 18),
])
def test_reference(project, method, weeks, predictions, total_error, terms):
    measure, data = project
    result = measure(data, method, weeks)
    assert result["forecasts"] == [
        {"cutoff": cutoff, "predictions": values}
        for cutoff, values in zip((14, 21, 28), predictions, strict=True)
    ]
    assert result["mae"] == pytest.approx(total_error / 9)
    assert result["terms"] == terms


@pytest.mark.parametrize("method", ["trailing-mean", "weekday-mean"])
@pytest.mark.parametrize("weeks", [1, 2])
def test_future_changes_only_affect_scores_and_later_forecasts(project, method, weeks):
    measure, data = project
    original = measure(data, method, weeks)
    for index, cutoff in enumerate((14, 21, 28)):
        items = data["items"]
        changed = measure({"items": items[:cutoff] + [1000] * (len(items) - cutoff)}, method, weeks)
        assert changed["forecasts"][:index + 1] == original["forecasts"][:index + 1]
        assert changed["mae"] > original["mae"]
        if cutoff < 28:
            assert changed["forecasts"][index + 1] != original["forecasts"][index + 1]


def test_missing_last_target(project):
    measure, data = project
    with pytest.raises(ValueError, match="day 30"):
        measure({"items": data["items"][:30]}, "weekday-mean", 2)
