"""Exercise the actual starter commands and inspect their saved measurements."""

import argparse
import json
import math
import shlex
from pathlib import Path

import pytest

from praxic import load_run
from praxic.cli import main
from praxic.presets import preset_catalog
from praxic.starter_cli import dispatch, register
from praxic.starters import create_project


@pytest.mark.parametrize("slug", preset_catalog())
def test_starter(tmp_path, monkeypatch, capsys, slug):
    root = tmp_path / "new project"
    monkeypatch.delenv("PRAXIC_MACHINE_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("PRAXIC_CONFIG", str(root / "praxic.json"))
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("PRAXIC_PROFILE", raising=False)
    summary = create_project(root, preset=slug)
    monkeypatch.chdir(root)
    assert set(summary["files"]) == {str(p) for p in Path().rglob("*") if p.is_file()}
    assert sum(Path(p).stat().st_size for p in summary["files"]) < 16_384
    assert not (tmp_path / "cache").exists()
    assert json.loads(Path("praxic.json").read_text()) == {
        "format": "praxic-config", "version": 1, "scope": "project",
        "profile": "research", "preset": slug,
    }

    def invoke(command):
        prog, *args = shlex.split(command)
        assert prog == "praxic"
        assert main([*args, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    readme = Path("README.md").read_text()
    assert summary["run"] in readme and summary["review"] in readme
    cold = invoke(summary["run"])
    assert cold["cache_misses"] == cold["branches"] == 4
    review = invoke(summary["review"])
    assert review["status"] == "comparable"
    assert len(review["pairs"]) == 1
    if slug == "time-series":
        pair = review["pairs"][0]
        assert pair["baseline"]["quality"] == pytest.approx(17.5 / 9)
        assert pair["candidate"]["quality"] == 1.5
        assert pair["baseline"]["cost"] == 42 and pair["candidate"]["cost"] == 18
    warm = invoke("praxic workflow run . --out warm --require-cached")
    assert warm["cache_hits"] == 4 and warm["cache_misses"] == 0
    assert warm["rows"] == cold["rows"]

    metrics = preset_catalog()[slug]["metrics"]
    for row in load_run("run"):
        result = json.loads(row["result"].path.read_text())
        for role in ("quality", "cost"):
            key = metrics[role]["column"]
            assert math.isfinite(result[key]) and result[key] == row[key]
        assert row[metrics["cost"]["column"]] > 0
        if slug == "generic":
            assert row["score"] == 100 - abs(result["estimate"] - 10)
        elif slug == "optimization":
            factor = 0.9 if row["method"] == "slow" else 0.5
            assert row["objective"] == pytest.approx((6 * factor ** row["iteration"]) ** 2)
            assert row["evaluations"] == row["iteration"]
        elif slug == "numerical-simulation":
            assert row["relative_error"] == pytest.approx(abs(result["endpoint"] * math.e - 1))
            calls = 4 if row["refinement"] == 1 else 12
            assert row["evaluations"] == calls * (1 if row["method"] == "euler" else 2)
        elif slug == "machine-learning":
            validation = json.loads(Path("data.json").read_text())["validation"]
            correct = sum((result["weight"] * x + result["bias"] >= 0) == y for x, y in validation)
            assert row["accuracy"] == correct / len(validation)
        elif slug == "stochastic-simulation":
            assert abs(result["estimate"] - 1 / 3) < 4 * row["standard_error"]
        elif slug == "signal-processing":
            assert 5 < row["snr"] < 25


def test_new_cli(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PRAXIC_PROFILE", "hpc")
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers())
    for name, options, expected in (("default", [], "research"), ("custom", ["--profile", "quick"], "quick")):
        root = tmp_path / name
        assert dispatch(parser.parse_args(["new", str(root), "--json", *options])) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "created" and result["preset"] == "generic"
        assert result["profile"] == json.loads((root / "praxic.json").read_text())["profile"] == expected


def test_refuse_overwrite_and_invalid_options(tmp_path):
    root = tmp_path / "project"
    for options in ({"preset": "missing"}, {"profile": "missing"}):
        with pytest.raises(ValueError):
            create_project(root, **options)
        assert not root.exists()
    root.mkdir()
    with pytest.raises(FileExistsError):
        create_project(root)
    marker = root / "workflow.json"
    marker.write_text("original")
    with pytest.raises(FileExistsError):
        create_project(root)
    assert marker.read_text() == "original"
    assert list(root.iterdir()) == [marker]


def test_changed_input_recomputes_scores(tmp_path):
    from praxic import Cache
    from praxic.workflow import run_workflow

    root = tmp_path / "sensor"
    create_project(root)
    cache = Cache(tmp_path / "cache")
    original = run_workflow(root, cache=cache)
    fixture = root / "data.json"
    data = json.loads(fixture.read_text())
    data["reference"] -= 1
    fixture.write_text(json.dumps(data))
    changed = run_workflow(root, cache=cache)
    assert changed.cache_misses == 4
    for before, after in zip(original.branches, changed.branches, strict=True):
        assert after["score"] == pytest.approx(before["score"] - 1)
