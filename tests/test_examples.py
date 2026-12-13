import json
import os
from pathlib import Path
import subprocess
import sys


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def run_twice(tmp_path, script, branches):
    def invoke(*args):
        return subprocess.run(
            [sys.executable, EXAMPLES / script, *args],
            env={**os.environ, "PRAXIC_CACHE_DIR": str(tmp_path / "cache")},
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        ).stdout

    def save(directory):
        invoke("--out", directory)
        return json.loads((directory / "report.json").read_text())

    cold = json.loads(invoke("--count", "--json"))
    assert cold["partial"] is (script == "optimize.py")
    assert cold["new"] == (1 if cold["partial"] else 8)
    first = save(tmp_path / "first")
    assert f"branches: {branches}" in invoke("--count").splitlines()
    second = save(tmp_path / "second")
    assert first["branch_count"] == second["branch_count"] == branches
    assert second["cache_misses"] == 0
    assert second["cache_hits"] >= first["cache_misses"]
    def scalars(report):
        return [{k: v for k, v in b["outputs"].items() if k != "matrix"} for b in report["branches"]]
    assert scalars(first) == scalars(second)
    return first


def test_optimize(tmp_path):
    report = run_twice(tmp_path, "optimize.py", 4)
    from praxic import verify
    assert verify(tmp_path / "first", EXAMPLES / "tour-checks.json")["status"] == "pass"
    assert report["cache_misses"] == 5  # One matrix and four tours.
    branches = report["branches"]
    assert len({b["stages"][0]["request_key"] for b in branches}) == 1
    assert len({b["choice_values"]["start"] for b in branches}) == 2
    results = {(b["choices"]["start"], b["choices"]["method"]): b["outputs"] for b in branches}
    for start in ("central", "remote"):
        improved = results[start, "2-opt"]
        assert 0 < improved["travel_time"] < results[start, "greedy"]["travel_time"]
        assert improved["savings_pct"] > 10


def test_simulate(tmp_path):
    report = run_twice(tmp_path, "simulate.py", 1)
    assert report["cache_misses"] == 8
    branch = report["branches"][0]
    stages = branch["stages"]
    assert {s["settings"]["seed"] for s in stages} == set(range(8))
    assert len({s["content_ids"]["out"] for s in stages}) > 1
    outputs = branch["outputs"]
    assert 0.50 < outputs["probability"] < 0.52
    assert 0 < outputs["standard_error"] < 0.01
    assert outputs["absolute_error"] < 0.01
