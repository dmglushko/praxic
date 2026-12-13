import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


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
    from praxic import verify
    assert verify(tmp_path / "first", EXAMPLES / "birthday-checks.json")["status"] == "pass"
    assert report["cache_misses"] == 8
    branch = report["branches"][0]
    stages = branch["stages"]
    assert {s["settings"]["seed"] for s in stages} == set(range(8))
    assert len({s["content_ids"]["out"] for s in stages}) > 1
    outputs = branch["outputs"]
    assert 0.50 < outputs["probability"] < 0.52
    assert 0 < outputs["standard_error"] < 0.01
    assert outputs["absolute_error"] < 0.01


def test_native_sort_example(tmp_path, monkeypatch):
    from praxic import Stage, run_experiment

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    Path("data.txt").write_text("beta\nalpha\n")
    sort = Stage.from_cli(
        "sort", binary="sort", input_flags={"source": ""},
        output_flags={"out": "--output"}, output_specs={"out": ".txt"},
    )

    def experiment(run):
        return {"sorted": run.run_stage(sort, inputs={"source": "data.txt"}, env={"LC_ALL": "C"})}

    report = run_experiment(experiment)
    assert report.branches[0].outputs["sorted"].path.read_text() == "alpha\nbeta\n"
    assert run_experiment(experiment).cache_hits == 1


@pytest.fixture
def signal_study(tmp_path):
    root = tmp_path / "signal"
    subprocess.run([sys.executable, EXAMPLES / "smoothing_study.py", root], check=True,
                   env={**os.environ, "PRAXIC_NO_CONFIG": "1"}, timeout=30)
    return root


def test_smoothing_study(tmp_path, signal_study):
    from praxic import check_citation, check_figure, check_table, inspect_study_pack, restore_study, study_status

    root = signal_study
    assert check_table(root / "runs/first", root / "table")["status"] == "verified"
    assert check_figure(root / "runs/first", root / "table", root / "figure")["status"] == "verified"
    report = json.loads((root / "runs/point/report.json").read_bytes())
    assert report["branch_count"] == 1 and report["branches"][0]["index"] == 3
    assert report["cache_hits"] == 2 and report["cache_misses"] == 0
    book = root / "study.json"
    assert study_status(book)["status"] == "current"
    index = inspect_study_pack(root / "notes.pack")
    assert [f["path"] for f in index["files"] if f["included"]] == ["median-5.json"]
    received = tmp_path / "received"
    restore_study(root / "notes.pack", received)
    assert {f.name for f in received.iterdir()} == {"study.json", "median-5.json"}
    assert check_citation(root / "runs/first", received / "median-5.json")["status"] == "verified"
    assert study_status(received / "study.json")["status"] == "stale"
    (root / "data/signal.csv").write_bytes(b"edited")
    assert study_status(book, entry_id="filter")["status"] == "stale"
    assert study_status(book, entry_id="peak")["status"] == "current"


def test_relocate_study_reuse_work_and_trace_a_reference_change(tmp_path, signal_study):
    from praxic import (
        Cache, bundle_saved_run, check_figure, compare_workflow, export_exchange, import_exchange,
        pack_project, pack_study, restore_project, restore_study, run_workflow, saved_run_status,
        study_inventory, study_status,
    )

    book = signal_study / "study.json"
    files = [f["path"] for f in study_inventory(book)["files"]]
    pack_study(book, tmp_path / "study.pack", include=files)
    pack_project(signal_study, tmp_path / "project.pack", include_inputs=True, protocol=signal_study / "review.json")
    export_exchange(signal_study / ".praxic_cache", tmp_path / "exchange", all_requests=True)
    signal_study.rename(tmp_path / "offline")

    lab = tmp_path / "second lab"
    lab.mkdir()
    received = lab / "received"
    restore_study(tmp_path / "study.pack", received)
    assert study_status(received / "study.json")["status"] == "current"
    run = received / "runs/first"
    assert check_figure(run, received / "table", received / "figure")["status"] == "verified"
    before = saved_run_status(run, cache_dir=lab / "empty")
    assert before.missing == before.total > 0

    project = lab / "project"
    restore_project(tmp_path / "project.pack", project)
    cache = Cache(tmp_path / "local")
    import_exchange(cache, tmp_path / "exchange")
    bundle_saved_run(run, cache_dir=cache.root)
    after = saved_run_status(run, cache_dir=lab / "empty", verify=True)
    assert after.bundled == before.total
    repeat = run_workflow(project, cache=cache, out=project / "repeat", require_cached=True, record_impact=True)
    assert repeat.cache_hits == 12 and repeat.cache_misses == 0

    data = project / "data/clean.csv"
    data.write_bytes(data.read_bytes().replace(b"0.1,0.0998", b"0.1,0.1001"))
    result = compare_workflow(project, project / "repeat/workflow-snapshot.json", workspace=lab)
    assert "smoothed" in result["unaffected"]["artifacts"]
    rows = result["workspace"]["review"]
    assert [r["kind"] for r in rows] == [
        "run", "run", "citation", "table", "figure", "observation", "observation", "claim",
    ]
    assert rows[-1]["path"] == "received/study.json" and rows[-1]["entry_id"] == "filter"
