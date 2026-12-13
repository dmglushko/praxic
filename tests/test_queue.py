import argparse
import json
import os
from pathlib import Path

import pytest

from praxic import queue_cli
from praxic.queue import plan_queue, queue_status, run_queue

SCRIPT = """
import argparse, json, os, signal, subprocess, sys, time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--out", type=Path, required=True)
parser.add_argument("--cores", type=int, required=True)
parser.add_argument("--json", action="store_true", required=True)
args = parser.parse_args()
args.out.mkdir()
name = args.out.parents[1].name
base = Path(__file__).parent
print(json.dumps(dict(gpus=os.environ['CUDA_VISIBLE_DEVICES'], cpus=sorted(os.sched_getaffinity(0)),
                      cores=args.cores)), flush=True)
print(name, file=sys.stderr)
(base / (name + ".started")).touch()
if name in ("left", "right"):
    other = "right" if name == "left" else "left"
    deadline = time.monotonic() + 3
    while not (base / (other + ".started")).exists():
        assert time.monotonic() < deadline
        time.sleep(0.01)
if name == "fail" or (name == "retry" and args.out.parent.name == "1"):
    sys.exit(7)
if name == "timeout":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    (base / "timeout.child").write_text(str(child.pid))
    time.sleep(30)
time.sleep(0.08)
"""


@pytest.fixture
def plan(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("SLURM_") or key == "CUDA_VISIBLE_DEVICES":
            monkeypatch.delenv(key)
    (tmp_path / "trusted script.py").write_text(SCRIPT)

    def write(*jobs, **limits):
        path = tmp_path / "plan.json"
        path.write_text(json.dumps(dict(version=1, limits=limits, jobs=[
            {"script": "trusted script.py", **job} for job in jobs])))
        return path

    return write


def cli(*argv):
    parser = argparse.ArgumentParser()
    queue_cli.register(parser.add_subparsers(required=True))
    return queue_cli.dispatch(parser.parse_args(["queue", *map(str, argv)]))


def test_plan_and_status_are_passive(plan, tmp_path, capsys):
    path = plan(dict(id="a"))
    assert cli("plan", path, "--json") == 0
    assert json.loads(capsys.readouterr().out)["jobs"][0]["cores"] == 1
    assert not (tmp_path / "a.started").exists()
    out = tmp_path / "out"
    out.mkdir()
    assert cli("run", path, "--out", out, "--json") == 2
    assert "error" in json.loads(capsys.readouterr().out)
    assert not list(out.iterdir()) and not (tmp_path / "a.started").exists()
    fresh = tmp_path / "fresh"
    assert cli("run", path, "--out", fresh, "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert cli("status", fresh, "--json") == 0
    assert json.loads(capsys.readouterr().out) == data == queue_status(fresh)


@pytest.mark.parametrize("job", [
    dict(id="a"), dict(id="../bad"), dict(script="/tmp/test.py"), dict(script="missing.py"),
    dict(depends_on=["b"]), dict(depends_on=["missing"]), dict(cores=2), dict(cores=True),
    dict(memory_mb=11), dict(gpus=1), dict(timeout_s=0), dict(retries=-1), dict(shell="bad"),
])
def test_invalid_before_launch(job, plan, tmp_path):
    path = plan(dict(id="a", depends_on=["b"]), {"id": "b", **job}, cores=1, memory_mb=10)
    with pytest.raises(ValueError):
        run_queue(path, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_machine_caps(plan, monkeypatch):
    monkeypatch.setenv("SLURM_CPUS_PER_TASK", "1")
    monkeypatch.setenv("SLURM_STEP_GPUS", "2,3")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-a")
    path = plan(dict(id="job"), cores=1000, memory_mb=20)
    assert plan_queue(path, cores=8, memory_mb=10)["limits"] == dict(cores=1, memory_mb=10, gpu_ids=["GPU-a"])
    with pytest.raises(ValueError, match="visible"):
        plan_queue(path, gpu_ids=["2"])
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    assert not plan_queue(path)["limits"]["gpu_ids"]
    monkeypatch.delenv("SLURM_CPUS_PER_TASK")
    assert plan_queue(path)["limits"]["cores"] == len(os.sched_getaffinity(0))


@pytest.mark.skipif(len(os.sched_getaffinity(0)) < 2, reason="needs two allowed CPUs")
def test_concurrent_distinct_resources(plan, tmp_path):
    path = plan(dict(id="left", gpus=1, priority=2), dict(id="large", cores=2, priority=1),
                dict(id="right", gpus=1), cores=2)
    result = run_queue(path, tmp_path / "new", gpu_ids=[4, 7])
    assert result["state"] == "succeeded"
    left, large, right = [json.loads(Path(j["stdout"]).read_text()) for j in result["jobs"]]
    assert large["cores"] == len(large["cpus"]) == 2 and large["gpus"] == ""
    assert any(e["id"] == "large" and e["reason"] == "waiting for cores" for e in result["events"])
    assert left["gpus"] == "4" and right["gpus"] == "7"
    assert left["cpus"] != right["cpus"]
    assert left["cores"] == right["cores"] == len(left["cpus"]) == len(right["cpus"]) == 1


@pytest.mark.parametrize("limits,request_fields", [
    (dict(cores=1), {}), (dict(memory_mb=10), dict(memory_mb=6)), (dict(gpu_ids=[3]), dict(gpus=1)),
])
def test_priority_and_capacity(plan, tmp_path, limits, request_fields):
    path = plan(dict(id="low", **request_fields), dict(id="high", priority=3, **request_fields), **limits)
    result = run_queue(path, tmp_path / "out")
    assert [(e["id"], e["state"]) for e in result["events"] if e["state"] != "pending"] == [
        ("high", "running"), ("high", "succeeded"), ("low", "running"), ("low", "succeeded")]
    if not request_fields.get("gpus"):
        assert json.loads(Path(result["jobs"][0]["stdout"]).read_text())["gpus"] == ""


def test_failures_retries_dependencies_resume(plan, tmp_path):
    path = plan(dict(id="never", depends_on=["blocked"]), dict(id="blocked", depends_on=["fail"]),
                dict(id="fail"), dict(id="retry", retries=1), dict(id="last", depends_on=["retry"]))
    out = tmp_path / "first"
    assert cli("run", path, "--out", out) == 1
    result = queue_status(out)
    assert [j["state"] for j in result["jobs"]] == ["blocked", "blocked", "failed", "succeeded", "succeeded"]
    assert not (tmp_path / "blocked.started").exists() and not (tmp_path / "never.started").exists()
    assert result["jobs"][2]["reason"] == "exit 7"
    assert result["jobs"][3]["attempts"] == 2
    assert (out / "jobs/retry/1/stderr.log").read_text().strip() == "retry"
    assert [e["id"] for e in result["events"] if e["state"] == "succeeded"] == ["retry", "last"]
    resumed = run_queue(path, tmp_path / "second", resume_from=out)
    assert [j["attempts"] for j in resumed["jobs"]] == [0, 0, 1, 0, 0]
    assert resumed["jobs"][-1]["output"] == result["jobs"][-1]["output"]
    (tmp_path / "trusted script.py").write_text("pass")
    with pytest.raises(ValueError, match="same queue"):
        run_queue(path, tmp_path / "third", resume_from=out)


def test_timeout_kills_process_group_and_releases_capacity(plan, tmp_path):
    # Allow for two Python interpreter starts on a shared CI worker.
    path = plan(dict(id="timeout", timeout_s=2), dict(id="next"), cores=1)
    result = run_queue(path, tmp_path / "result")
    assert result["jobs"][0]["reason"] == "timeout"
    assert result["jobs"][1]["state"] == "succeeded"
    assert (tmp_path / "timeout.started").exists()
    child = (tmp_path / "timeout.child").read_text()
    assert not (Path("/proc") / child).exists()


def test_real_experiment_main(plan, tmp_path, monkeypatch):
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    path = plan(dict(id="experiment"))
    (tmp_path / "trusted script.py").write_text("""
from praxic import experiment_main

def experiment(run):
    return {"value": 42}

if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
""")
    result = run_queue(path, tmp_path / "out")
    job = result["jobs"][0]
    assert result["state"] == "succeeded", Path(job["stderr"]).read_text()
    assert Path(job["output"]).is_dir()
    assert json.loads(Path(job["stdout"]).read_text())


def test_changed_script_cannot_become_a_reusable_success(plan, tmp_path):
    changed = tmp_path / "later.py"
    changed.write_text(SCRIPT)
    (tmp_path / "edit.py").write_text(
        "from pathlib import Path\nPath(__file__).with_name('later.py').write_text('pass')\n"
    )
    path = plan(dict(id="edit", script="edit.py"), dict(id="later", script="later.py", depends_on=["edit"]))
    result = run_queue(path, tmp_path / "out")
    assert result["state"] == "failed"
    assert result["jobs"][1]["reason"] == "script changed after planning"
    assert not (tmp_path / "later.started").exists()


def test_resume_requires_same_settings_and_saved_report(tmp_path, plan, monkeypatch):
    from praxic import new_config, save_config

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("PRAXIC_NO_CONFIG", raising=False)
    monkeypatch.setenv("PRAXIC_CONFIG", str(tmp_path / "settings.json"))
    config = tmp_path / "settings.json"
    initial = save_config(config, new_config(profile="quick"))
    path = plan(dict(id="example"))
    (tmp_path / "trusted script.py").write_text(SCRIPT + '''
(args.out / "report.json").write_text('{"value":42}')
''')
    run = run_queue(path, tmp_path / "one")
    assert run["jobs"][0]["report_sha256"]
    assert run_queue(path, tmp_path / "two", resume_from=tmp_path / "one")["jobs"][0]["attempts"] == 0
    (Path(run["jobs"][0]["output"]) / "report.json").write_text('{"changed":true}')
    assert run_queue(path, tmp_path / "three", resume_from=tmp_path / "two")["jobs"][0]["attempts"] == 1
    save_config(config, new_config(profile="publication"), expected_sha256=initial)
    with pytest.raises(ValueError, match="configuration"):
        run_queue(path, tmp_path / "four", resume_from=tmp_path / "three")
    assert not (tmp_path / "four").exists()


def test_deeply_nested_report_is_a_job_failure_and_not_reused(plan, tmp_path):
    import hashlib

    path = plan(dict(id="nested"), dict(id="independent"), cores=1)
    (tmp_path / "trusted script.py").write_text(SCRIPT + """
if name == 'nested':
    (args.out / 'report.json').write_text('[' * 100000 + ']' * 100000)
""")
    first = tmp_path / "first"
    result = run_queue(path, first)
    job, other = result["jobs"]
    assert job["state"] == "failed" and "invalid saved run" in job["reason"]
    assert other["state"] == "succeeded"
    report = Path(job["output"]) / "report.json"
    job.update(state="succeeded", report_sha256=hashlib.sha256(report.read_bytes()).hexdigest())
    (first / "status.json").write_text(json.dumps(result))
    retry, reused = run_queue(path, tmp_path / "again", resume_from=first)["jobs"]
    assert retry["attempts"] == 1 and retry["state"] == "failed"
    assert reused["attempts"] == 0 and reused["state"] == "succeeded"


def test_partial_script_fails_and_cannot_be_reused(plan, tmp_path, monkeypatch):
    import hashlib

    from praxic import new_config, save_config

    config = tmp_path / "settings.json"
    save_config(config, {**new_config(), "execution": {"max_branches": 1}})
    monkeypatch.delenv("PRAXIC_NO_CONFIG", raising=False)
    monkeypatch.setenv("PRAXIC_CONFIG", str(config))
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    (tmp_path / "experiment.py").write_text("""
from praxic import experiment_main

def experiment(run):
    return {"x": run.compare("x", [1, 2])}

if __name__ == "__main__":
    raise SystemExit(experiment_main(experiment))
""")
    path = plan(dict(id="a", script="experiment.py"), dict(id="b", depends_on=["a"]))
    first = tmp_path / "first"
    result = run_queue(path, first)
    job, dependent = result["jobs"]
    assert job["returncode"] == 0
    assert json.loads(Path(job["stdout"]).read_bytes())["status"] == "partial"
    assert job["state"] == "failed" and "partial run" in job["reason"]
    assert dependent["state"] == "blocked" and dependent["attempts"] == 0

    # An older queue could record success and a matching digest for this partial run.
    report = Path(job["output"]) / "report.json"
    job.update(state="succeeded", report_sha256=hashlib.sha256(report.read_bytes()).hexdigest())
    (first / "status.json").write_text(json.dumps(result))
    retry, dependent = run_queue(path, tmp_path / "second", resume_from=first)["jobs"]
    assert retry["attempts"] == 1 and retry["state"] == "failed"
    assert dependent["state"] == "blocked" and not (tmp_path / "b.started").exists()
