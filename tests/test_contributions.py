"""Exercise the public contribution using only a restored solver."""

import json
import math
import shutil
import subprocess
import sys
from itertools import product
from pathlib import Path

import pytest

from praxic import Cache, load_run, review_protocol
from praxic.catalog import add_module, lock_modules, restore_modules, verify_modules
from praxic.modules import pack_module, validate_module
from praxic.workflow import run_workflow, validate_workflow

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/contributions/decay"


@pytest.fixture
def protocol(tmp_path):
    for name in ("preset.json", "protocol.py"):
        shutil.copy(EXAMPLE / name, tmp_path)
    return json.loads(subprocess.check_output([sys.executable, tmp_path / "protocol.py"]))


def test_restored_decay(tmp_path, protocol):
    source = EXAMPLE / "modules/decay"
    archive = tmp_path / "decay.zip"
    catalog = tmp_path / "catalog"
    lock = tmp_path / "lock.json"
    modules = tmp_path / "modules"
    assert validate_module(source) == []
    pack_module(source, archive)
    add_module(catalog, archive)
    pins = lock_modules(catalog, ["decay@1.0.0"], lock)
    restore_modules(catalog, lock, modules)
    for name in ("workflow.json", "rates.json"):
        shutil.copy(EXAMPLE / name, tmp_path)
    assert validate_workflow(tmp_path) == []
    assert verify_modules(lock, modules) == pins
    out = tmp_path / "run"
    run_workflow(tmp_path, cache=Cache(tmp_path / "cache"), out=out)

    rates = {"slow": 1, "fast": 2}
    rows = load_run(out)
    assert len(rows) == 12
    assert {(r["case"], r["method"], r["steps"]) for r in rows} == set(
        product(rates, ["euler", "heun"], [2, 4, 8])
    )
    for row in rows:
        rate = rates[row["case"]]
        steps = row["steps"]
        heun = row["method"] == "heun"
        # Independent check using the one-step amplification factor.
        z = rate / steps
        expected = (1 - z + (z**2 / 2 if heun else 0)) ** steps
        exact = math.exp(-rate)
        endpoint = json.loads(row["endpoint"].path.read_text())
        assert endpoint == pytest.approx({"estimate": expected, "exact": exact})
        assert row["error"] == pytest.approx(abs(expected - exact))
        assert row["calls"] == steps * (2 if heun else 1)

    result = review_protocol(out, protocol)
    assert result["status"] == "comparable"
    assert {pair["match"]["case"] for pair in result["pairs"]} == set(rates)
    for pair in result["pairs"]:
        assert pair["baseline"]["cost"] == pair["candidate"]["cost"] == 8
        assert pair["baseline"]["progress"] == 8
        assert pair["candidate"]["progress"] == 4
        assert pair["direction"] == "improved"


def test_missing_case_or_wrong_unit_blocks_comparison(protocol):
    rows = [
        dict(case=case, method=method, steps=2, error=0.1, calls=calls,
             progress_unit="steps", quality_unit="fraction", cost_unit="calls")
        for case in ("slow", "fast")
        for method, calls in (("euler", 2), ("heun", 4))
    ]
    assert review_protocol(rows, protocol)["status"] == "comparable"
    assert review_protocol(rows[:2], protocol)["status"] == "incomplete"
    rows[-1]["cost_unit"] = "seconds"
    assert review_protocol(rows, protocol)["status"] == "incomplete"
