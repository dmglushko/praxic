import argparse
import csv
import json

import pytest

from praxic import preset_cli, review_cli
from praxic.presets import load_preset, preset_catalog, preset_protocol
from praxic.review import review_protocol


def cli(*argv):
    parser = argparse.ArgumentParser()
    preset_cli.register(parser.add_subparsers(dest="command", required=True))
    return preset_cli.dispatch(parser.parse_args(["preset", *map(str, argv)]))


def bind(doc, **changes):
    options = dict(baseline="a", candidate="b", cases=[dict.fromkeys(doc["match"], "01")],
                   units={k: v["unit"] for k, v in doc["metrics"].items()}, budget=2)
    return preset_protocol(doc, **{**options, **changes})


@pytest.mark.parametrize("slug", ["generic", "numerical-simulation", "optimization", "machine-learning",
                                  "stochastic-simulation", "signal-processing", "time-series"])
def test_builtin(slug, tmp_path, capsys):
    doc = load_preset(slug)
    assert json.loads(json.dumps(doc)) == preset_catalog()[slug]
    protocol = bind(doc, target=0, budget=None)
    assert protocol["review"]["target"] == 0
    assert "budget" not in protocol["review"]
    assert protocol["review"]["better"] == doc["metrics"]["quality"]["direction"]
    out = tmp_path / "example"
    assert cli("init", slug, out, "--json") == 0
    assert json.loads(capsys.readouterr().out)["synthetic"]
    assert load_preset(out / "preset.json") == doc
    assert "synthetic" in (out / "README.md").read_text()
    assert review_cli.main(["review", str(out / "observations.csv"), "--protocol",
                            str(out / "review.json"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "comparable"


def test_custom(tmp_path, capsys):
    assert cli("list", "--json") == 0
    assert json.loads(capsys.readouterr().out) == preset_catalog()
    assert cli("show", "generic", "--json") == 0
    doc = json.loads(capsys.readouterr().out)
    doc.update(title="Sorting", match={"array": "Input array identifier."},
               constraints=[dict(name="correct", column="sorted", op="==", value=1)],
               synthetic={"sorted": 1})
    doc["metrics"]["cost"].update(column="comparisons", unit="calls", description="Key comparisons.")
    path = tmp_path / "my own.template"
    path.write_text(json.dumps(doc))
    assert cli("validate", path, "--json") == 0
    assert json.loads(capsys.readouterr().out)["title"] == "Sorting"
    out = tmp_path / "copy"
    assert cli("init", path, out) == 0
    assert load_preset(out / "preset.json") == doc
    with (out / "observations.csv").open() as file:
        rows = list(csv.DictReader(file))
    assert rows[0]["cost_unit"] == "calls"
    assert review_protocol(out / "observations.csv", out / "review.json")["status"] == "comparable"
    protocol = preset_protocol(path, baseline="old", candidate="new", cases=[{"array": "01"}],
                               units={"progress": "steps", "quality": "points", "cost": "calls"}, budget=2)
    records = [dict(array="01", method=name, step=1, score=1, comparisons=2, sorted=1,
                    progress_unit="steps", quality_unit="points", cost_unit="calls") for name in ("old", "new")]
    assert review_protocol(records, protocol)["status"] == "comparable"
    for change in (dict(array="1"), dict(cost_unit="s"), dict(sorted=0)):
        result = review_protocol([records[0], records[1] | change], protocol)
        assert result["status"] == "incomplete" and not result["pairs"]


@pytest.mark.parametrize("change", [
    {"units": {"progress": "steps", "quality": "points", "cost": "ms"}},
    {"cases": []}, {"cases": [{"wrong": "01"}]}, {"cases": [{"case": "01"}] * 2},
    {"budget": None}, {"target": 1}, {"budget": -1}, {"candidate": "a"},
])
def test_bad_binding(change):
    with pytest.raises(ValueError):
        bind(load_preset("generic"), **change)


@pytest.mark.parametrize("change", [
    {"version": True}, {"version": 2}, {"format": "other"}, {"match": {}}, {"settings": []},
    {"title": " "}, {"unknown": "ignored?"}, {"metrics": {}}, {"method": None},
    {"constraints": [{"column": "score", "name": "bad", "op": "~"}]},
    {"constraints": [{"column": "extra", "name": "missing", "op": "integer"}]},
    {"synthetic": {"method": 1}},
])
def test_bad_definition(change, tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(load_preset("generic") | change))
    with pytest.raises(ValueError):
        cli("init", path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_strict_json_and_independent_copies(tmp_path):
    path = tmp_path / "local"
    for raw in ('{"x":1,"x":2}', '{"x":NaN}', 'import os', 'null'):
        path.write_text(raw)
        with pytest.raises(ValueError):
            load_preset(path)
    for field in ("direction", "scale", "unit", "column"):
        doc = load_preset("generic")
        doc["metrics"]["quality"][field] = {"unit": "", "column": "cost_unit"}.get(field, "unknown")
        with pytest.raises(ValueError):
            load_preset(doc)
    assert load_preset("generic")["metrics"]["quality"]["column"] == "score"


def test_no_overwrite(tmp_path):
    out = tmp_path / "project"
    cli("init", "generic", out)
    (out / "review.json").write_text("keep")
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    with pytest.raises(FileExistsError):
        cli("init", "optimization", out)
    assert before == {p.name: p.read_bytes() for p in out.iterdir()}
