"""Mixed local queues exercise the installed workflow command and saved runs."""

import argparse
import json
import shutil
import time
from pathlib import Path

import pytest

from praxic import compare_workflow, load_run, queue_cli, snapshot_workflow
from praxic.queue import plan_queue, queue_status, run_queue

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def plan(tmp_path, monkeypatch):
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    shutil.copytree(EXAMPLES / "modules", tmp_path / "modules")
    (tmp_path / "data.txt").write_text("one")
    (tmp_path / "test.py").write_text(
        "import sys, pathlib\npathlib.Path(sys.argv[sys.argv.index('--out') + 1]).mkdir()\n"
    )

    def write(*jobs):
        path = tmp_path / "queue.json"
        path.write_text(json.dumps(dict(version=1, jobs=jobs)))
        return path

    return write


def cli(*args):
    parser = argparse.ArgumentParser()
    queue_cli.register(parser.add_subparsers(required=True))
    return queue_cli.dispatch(parser.parse_args(["queue", *map(str, args)]))


@pytest.mark.parametrize("target", [
    {}, {"workflow": "modules", "script": "test.py"}, {"workflow": None},
    {"workflow": "/modules"}, {"workflow": "test.py"}, {"workflow": "modules", "inputs": []},
    {"script": "test.py", "inputs": "data.txt"}, {"script": "test.py", "inputs": ["/data"]},
    {"script": "test.py", "inputs": ["modules"]}, {"script": "test.py", "inputs": ["missing"]},
])
def test_invalid_target(plan, tmp_path, target):
    with pytest.raises(ValueError):
        run_queue(plan(dict(id="a", **target)), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_plan_is_passive_and_validates_graph(plan, tmp_path):
    path = plan(dict(id="a", workflow="modules/workflow.json"))
    marker = tmp_path / "ran"
    (tmp_path / "modules/smooth/smooth.py").write_text(f"open({str(marker)!r}, 'w').close()")
    assert plan_queue(path)["jobs"][0]["files_sha256"]
    assert not marker.exists()
    graph = tmp_path / "modules/workflow.json"
    graph.write_text(graph.read_text().replace("smooth.smoothed", "smooth.unknown"))
    with pytest.raises(ValueError, match="unknown"):
        plan_queue(path)


def test_queue_run_preserves_the_confirmed_workflow_for_later_comparison(plan, tmp_path):
    path = plan(dict(id="graph", workflow="modules"))
    expected = snapshot_workflow(tmp_path / "modules")["id"]
    preview = plan_queue(path)
    assert preview["jobs"][0]["snapshot_id"] == expected
    out = tmp_path / "out"
    job = run_queue(path, out, expected_plan=preview["confirmation_sha256"])["jobs"][0]
    assert job["state"] == "succeeded"
    run = Path(job["output"])
    assert load_run(run).report.workflow_evidence == {"status": "stable", "snapshot_id": expected}
    snapshot = run / "workflow-snapshot.json"
    assert json.loads(snapshot.read_bytes())["id"] == expected
    (tmp_path / "modules/data/signal.csv").write_text("new input")
    assert compare_workflow(tmp_path / "modules", snapshot)["changes"]["inputs"]


def test_resume_requires_intact_workflow_snapshot(plan, tmp_path):
    path = plan(dict(id="graph", workflow="modules"))
    out = tmp_path / "first"
    job = run_queue(path, out)["jobs"][0]
    snapshot = Path(job["output"]) / "workflow-snapshot.json"
    payload = json.loads(snapshot.read_bytes())
    payload["branches"] += 1
    snapshot.write_text(json.dumps(payload))
    again = run_queue(path, tmp_path / "again", resume_from=out)["jobs"][0]
    assert again["state"] == "succeeded" and again["attempts"] == 1


def test_mixed_queue_and_resume(plan, tmp_path, capsys):
    path = plan(dict(id="graph", workflow="modules"),
                dict(id="after", script="test.py", inputs=["data.txt"], depends_on=["graph"]))
    out = tmp_path / "out"
    assert cli("plan", path) == 0
    assert cli("run", path, "--out", out) == 0
    assert cli("status", out) == 0
    text = capsys.readouterr().out
    assert text.count("workflow ") == text.count("script ") == 3
    graph, after = queue_status(out)["jobs"]
    assert len(load_run(graph["output"]).branches) == 6
    assert graph["report_sha256"] and after["state"] == "succeeded"
    resumed = run_queue(path, tmp_path / "again", resume_from=out)
    assert [job["attempts"] for job in resumed["jobs"]] == [0, 0]
    for name in ("modules/workflow.json", "modules/smooth/module.json", "modules/smooth/smooth.py",
                 "modules/smooth/series.py", "modules/data/signal.csv", "data.txt"):
        file = tmp_path / name
        original = file.read_bytes()
        file.write_bytes(original + b" ")
        with pytest.raises(ValueError, match="same queue"):
            run_queue(path, tmp_path / "reject", resume_from=out)
        file.write_bytes(original)
    (Path(graph["output"]) / "report.json").unlink()
    rerun = run_queue(path, tmp_path / "rerun", resume_from=out)
    assert [job["attempts"] for job in rerun["jobs"]] == [1, 1]


@pytest.mark.parametrize("file", ["modules/smooth/series.py", "data.txt"])
def test_drift_while_waiting(plan, tmp_path, file):
    (tmp_path / "edit.py").write_text(f"open({str(tmp_path / file)!r}, 'a').write(' ')")
    target = dict(workflow="modules") if file.startswith("modules") else dict(script="test.py", inputs=[file])
    path = plan(dict(id="edit", script="edit.py"), dict(id="later", depends_on=["edit"], **target))
    job = run_queue(path, tmp_path / "out")["jobs"][1]
    assert job["state"] == "failed" and "changed" in job["reason"]
    assert job["attempts"] == 0
    assert not {"output", "cpu_ids", "gpu_ids", "stdout", "stderr"}.intersection(job)
    assert not (tmp_path / "out/jobs/later").exists()


def test_supervisor_enforces_timeout_during_other_file_checks(plan, tmp_path, monkeypatch):
    from praxic import queue

    (tmp_path / "slow.py").write_text(
        "import pathlib, time\ntime.sleep(0.7)\npathlib.Path(__file__).with_suffix('.done').touch()\n"
    )
    path = plan(dict(id="slow", script="slow.py", timeout_s=0.4),
                dict(id="other", script="test.py", inputs=["data.txt"]))
    launched = False
    launch = queue._launch
    original = queue._declared_files

    def stall(job, base):
        nonlocal launched
        if launched and job["id"] == "other":
            # Simulate hashing the next large declared input while a
            # successfully launched process outlives its deadline.
            launched = False
            time.sleep(1.3)
        return original(job, base)

    def start(job, directory):
        nonlocal launched
        result = launch(job, directory)
        if job["id"] == "slow":
            launched = True
        return result

    monkeypatch.setattr(queue, "_declared_files", stall)
    monkeypatch.setattr(queue, "_launch", start)
    if plan_queue(path)["limits"]["cores"] < 2:
        pytest.skip("needs two queue slots")
    slow, other = run_queue(path, tmp_path / "out")["jobs"]
    assert slow["state"] == "failed" and slow["reason"] == "timeout"
    assert not (tmp_path / "slow.done").exists()
    assert other["state"] == "succeeded"


def test_script_exit_124_is_not_a_timeout(plan, tmp_path):
    (tmp_path / "exit.py").write_text("raise SystemExit(124)")
    path = plan(dict(id="normal", script="exit.py", timeout_s=20))
    job = run_queue(path, tmp_path / "out")["jobs"][0]
    assert job["reason"] == "exit 124"


def test_workflow_timeout_retries_and_blocks(plan, tmp_path):
    path = plan(dict(id="graph", workflow="modules/workflow.json", retries=1, timeout_s=0.001),
                dict(id="after", script="test.py", depends_on=["graph"]))
    graph, after = run_queue(path, tmp_path / "out")["jobs"]
    assert graph["attempts"] == 2 and graph["reason"] == "timeout"
    assert after["state"] == "blocked"


def test_partial_workflow_is_not_reusable(plan, tmp_path, monkeypatch):
    from praxic import new_config, save_config

    config = tmp_path / "settings.json"
    save_config(config, {**new_config(), "execution": {"max_branches": 1}})
    monkeypatch.delenv("PRAXIC_NO_CONFIG")
    monkeypatch.setenv("PRAXIC_CONFIG", str(config))
    path = plan(dict(id="graph", workflow="modules/workflow.json"))
    job = run_queue(path, tmp_path / "out")["jobs"][0]
    assert job["returncode"] == 0
    assert job["state"] == "failed" and "partial run" in job["reason"]


@pytest.mark.parametrize("request_field", ["cores", "memory_mb", "gpus"])
def test_workflow_obeys_queue_limits(plan, request_field):
    path = plan(dict(id="graph", workflow="modules", **{request_field: 2}))
    with pytest.raises(ValueError, match="exceeds limit"):
        plan_queue(path, cores=1, memory_mb=1, gpu_ids=[])
