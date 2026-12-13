"""Exercise the foreground runner and controllers in separate Linux processes."""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from praxic.queue import plan_queue, queue_status, request_queue_control, run_queue

CLI = [sys.executable, "-m", "praxic", "queue"]
SCRIPT = """
import signal, subprocess, sys, time
from pathlib import Path

out = Path(sys.argv[sys.argv.index("--out") + 1])
out.mkdir()
base = Path(__file__).parent
name = out.parents[1].name
if name.startswith("tree") and not (base / "release").exists():
    if name == "tree2":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, "-c", '''
import os, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(30)
''', str(base / name)], start_new_session=name == 'tree2')
    child.wait()
(base / (name + ".started")).touch()
if name == "wait":
    while not (base / "release").exists():
        time.sleep(0.01)
if name == "retry" and out.parent.name == "1":
    sys.exit(7)
"""


@pytest.fixture
def plan(tmp_path, monkeypatch):
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    for key in list(os.environ):
        if key.startswith("SLURM_") or key == "CUDA_VISIBLE_DEVICES":
            monkeypatch.delenv(key)
    (tmp_path / "job.py").write_text(SCRIPT)

    def write(*jobs, **limits):
        path = tmp_path / "plan.json"
        targets = [job if "workflow" in job else dict(script="job.py", **job) for job in jobs]
        path.write_text(json.dumps(dict(version=1, jobs=targets, limits=limits)))
        return path

    return write


def cli(*args, code=0):
    result = subprocess.run([*CLI, *args, "--json"], capture_output=True, timeout=15)
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


@contextmanager
def runner(path, out, code=0):
    with subprocess.Popen([*CLI, "run", path, "--out", out, "--json"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            yield
            stdout, stderr = proc.communicate(timeout=20)
            assert proc.returncode == code, (stdout, stderr)
            assert json.loads(stdout) == queue_status(out)
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.communicate(timeout=10)


def until(out, ready):
    deadline = time.monotonic() + 15
    status = None
    while time.monotonic() < deadline:
        if (out / "status.json").exists():
            status = queue_status(out)
            if ready(status):
                return status
        time.sleep(0.01)
    pytest.fail(f"queue did not reach expected state: {status}")


def test_pause_drain_continue_mixed_queue(plan, tmp_path):
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "modules")
    path = plan(dict(id="wait"), dict(id="graph", workflow="modules", depends_on=["wait"]), cores=1)
    out = tmp_path / "out"
    with runner(path, out):
        until(out, lambda s: (tmp_path / "wait.started").exists())
        assert cli("pause", out) == dict(action="pause", accepted=True, state="running")
        until(out, lambda s: s["state"] == "paused")
        assert request_queue_control(out, "pause")["state"] == "paused"
        (tmp_path / "release").touch()
        until(out, lambda s: s["jobs"][0]["state"] == "succeeded")
        snapshot = cli("status", out)
        assert snapshot["state"] == "paused" and snapshot["jobs"][1]["attempts"] == 0
        assert cli("continue", out)["accepted"]
    assert queue_status(out)["jobs"][1]["report_sha256"]
    assert "closed" in cli("cancel", out, code=2)["error"]


def test_paused_deadline_and_idle_cancel(plan, tmp_path):
    path = plan(dict(id="wait", timeout_s=1, retries=2, retry_backoff_s=30), dict(id="later"), cores=1)
    out = tmp_path / "out"
    with runner(path, out, code=1):
        until(out, lambda s: (tmp_path / "wait.started").exists())
        request_queue_control(out, "pause")
        snapshot = until(out, lambda s: "retry_at" in s["jobs"][0])
        assert snapshot["state"] == "paused"
        assert "timeout" in snapshot["jobs"][0]["reason"]
        assert cli("cancel", out)["accepted"]
    result = queue_status(out)
    assert result["state"] == "cancelled"
    assert [j["attempts"] for j in result["jobs"]] == [1, 0]
    assert all(j["state"] == "cancelled" and "retry_at" not in j for j in result["jobs"])


@pytest.mark.skipif(len(os.sched_getaffinity(0)) < 2, reason="needs two allowed CPUs")
def test_concurrent_controls_cancel_parallel_groups_and_resume(plan, tmp_path):
    path = plan(dict(id="done"), dict(id="tree1", retries=2, depends_on=["done"]),
                dict(id="tree2", depends_on=["done"]), dict(id="later", depends_on=["tree1"]), cores=2)
    out = tmp_path / "out"
    markers = [tmp_path / name for name in ("tree1", "tree2")]
    with runner(path, out, code=1):
        until(out, lambda s: all(p.exists() and p.stat().st_size for p in markers))

        def control(action):
            try:
                return request_queue_control(out, action)["action"]
            except ValueError as exc:
                assert "cancellation" in str(exc) and action != "cancel"

        with ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(control, ["pause", "continue", "cancel"] * 4))
        assert responses.count("cancel") == 4
        until(out, lambda s: s["state"] == "cancelling")
        with pytest.raises(ValueError, match="cancellation"):
            request_queue_control(out, "continue")
    result = queue_status(out)
    assert result["state"] == "cancelled"
    assert [j["state"] for j in result["jobs"]] == ["succeeded"] + ["cancelled"] * 3
    assert [j["attempts"] for j in result["jobs"]] == [1, 1, 1, 0]
    for marker in markers:
        assert not (Path("/proc") / marker.read_text()).exists()
    (tmp_path / "release").touch()
    resumed = run_queue(path, tmp_path / "again", resume_from=out)
    assert resumed["state"] == "succeeded"
    assert [j["attempts"] for j in resumed["jobs"]] == [0, 1, 1, 1]
    assert resumed["jobs"][0]["output"] == result["jobs"][0]["output"]


def test_backoff_releases_all_capacity(plan, tmp_path):
    request = dict(memory_mb=1, gpus=1)
    path = plan(dict(id="retry", retries=1, retry_backoff_s=0.4, **request), dict(id="other", **request),
                cores=1, memory_mb=1, gpu_ids=[0])
    result = run_queue(path, tmp_path / "out")
    assert result["state"] == "succeeded"
    starts = [e for e in result["events"] if e["state"] == "running"]
    assert [e["id"] for e in starts] == ["retry", "other", "retry"]
    failure = next(e for e in result["events"] if "retry scheduled" in e["reason"])
    assert starts[-1]["time"] - failure["time"] >= 0.39
    assert "retry_at" not in result["jobs"][0]


@pytest.mark.parametrize("delay", [-1, None, False, "2", float("inf"), float("nan")])
def test_bad_backoff(plan, delay):
    with pytest.raises(ValueError):
        plan_queue(plan(dict(id="retry", retry_backoff_s=delay)))


def test_no_runner_or_unverified_signal(plan, tmp_path, monkeypatch):
    from praxic import queue

    with pytest.raises(ValueError, match="expected"):
        request_queue_control(tmp_path, "stop")
    assert "error" in cli("continue", tmp_path / "missing", code=2)
    out = tmp_path / "out"
    run_queue(plan(dict(id="done")), out)
    status = queue_status(out)
    status.update(state="running", pid=os.getpid())
    (out / "status.json").write_text(json.dumps(status))
    monkeypatch.setattr(os, "killpg", lambda *_: pytest.fail("unverified signal"))
    with pytest.raises(ValueError, match="no longer active"):
        request_queue_control(out, "cancel")
    queue._signal(SimpleNamespace(pid=os.getpid(), returncode=None), signal.SIGTERM)


def test_interrupt_during_launch_tracks_new_session(plan, tmp_path, monkeypatch):
    from praxic import queue

    launch = queue._launch
    children = []

    def interrupt(job, directory):
        run = launch(job, directory)
        children.append(run.process)
        signal.raise_signal(signal.SIGINT)
        return run

    monkeypatch.setattr(queue, "_launch", interrupt)
    out = tmp_path / "out"
    # Non-interactive shells often leave SIGINT ignored in background
    # commands. Simulate an interactive launch independently of that choice.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            run_queue(plan(dict(id="wait", timeout_s=5)), out)
    finally:
        signal.signal(signal.SIGINT, previous)
    assert children[0].returncode is not None
    assert queue_status(out)["state"] == "interrupted"


@pytest.mark.skipif(len(os.sched_getaffinity(0)) < 2, reason="needs two allowed CPUs")
def test_cancel_workflow_with_parallel_stage_session(plan, tmp_path):
    modules = tmp_path / "modules"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", modules)
    marker = tmp_path / "stage"
    (modules / "smooth/smooth.py").write_text(f"""
import os, signal, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path({str(marker)!r} + str(os.getpid())).touch()
time.sleep(30)
""")
    path = plan(dict(id="graph", workflow="modules", cores=2), dict(id="later"), cores=2)
    out = tmp_path / "out"
    with runner(path, out, code=1):
        until(out, lambda s: any(tmp_path.glob("stage*")))
        request_queue_control(out, "cancel")
    assert [j["state"] for j in queue_status(out)["jobs"]] == ["cancelled", "cancelled"]
    for file in tmp_path.glob("stage*"):
        assert not Path("/proc", file.name.removeprefix("stage")).exists()


def test_cancel_during_idle_backoff(plan, tmp_path):
    path = plan(dict(id="retry", retries=1, retry_backoff_s=60))
    out = tmp_path / "out"
    with runner(path, out, code=1):
        until(out, lambda s: "retry_at" in s["jobs"][0])
        assert request_queue_control(out, "cancel")["accepted"]
    job, = queue_status(out)["jobs"]
    assert job["state"] == "cancelled" and job["attempts"] == 1
