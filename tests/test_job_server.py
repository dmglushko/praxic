import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import threading
import time

import pytest

from praxic import job_server, launch
from praxic._jobs import open_jobs


SCRIPT = '''
from pathlib import Path
from praxic import experiment_main, python_stage

print("private diagnostics")
@python_stage
def seed(inputs):
    return 2

def experiment(run):
    return seed(run)

if __name__ == "__main__":
    with Path(__file__).with_name("calls").open("a") as log:
        log.write("called\\n")
    raise SystemExit(experiment_main(experiment))
'''


@pytest.fixture
def config(tmp_path):
    script = tmp_path / "demo.py"
    script.write_text(SCRIPT)
    data = tmp_path / "data"
    data.write_bytes(b"demo")
    manifest = tmp_path / "jobs.json"
    manifest.write_text(json.dumps({"version": 1, "jobs": {"demo": {
        "script": script.name, "sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
        "files": {"data": hashlib.sha256(data.read_bytes()).hexdigest()},
        "cores": 1, "timeout": 10, "max_new_stage_executions": 1, "max_runs": 1, "max_plans": 1,
    }}}))
    root = tmp_path / "results"
    root.mkdir()
    return manifest, root


@pytest.mark.parametrize("changes", [
    {"cores": True}, {"timeout": float("inf")}, {"timeout": 0}, {"max_plans": -1},
    {"max_runs": 1.0}, {"max_new_stage_executions": False}, {"script": "../demo.py"},
    {"script": "/demo.py"}, {"args": []}, {"files": []}, {"sha256": "0" * 64},
    {"files": {"data": "invalid"}}, {"cores": 0},
])
def test_strict_manifest(config, changes):
    manifest, root = config
    doc = json.loads(manifest.read_text())
    doc["jobs"]["demo"].update(changes)
    manifest.write_text(json.dumps(doc))
    with pytest.raises(ValueError), open_jobs(*config):
        pytest.fail()
    assert not list(root.iterdir())


def test_duplicate_and_missing_fields(config):
    manifest, _ = config
    original = manifest.read_text()
    for bad in (original.replace('"version": 1', '"version": 2, "version": 1'),
                original.replace('"max_runs": 1, ', ''), original.replace('"version": 1', '"version": true')):
        manifest.write_text(bad)
        with pytest.raises(ValueError), open_jobs(*config):
            pytest.fail()


@pytest.mark.parametrize("file", ["data", "demo.py"])
def test_recheck_pins_and_lock(config, tmp_path, file):
    with open_jobs(*config) as jobs:
        with pytest.raises(BlockingIOError), open_jobs(*config):
            pytest.fail()
        path = tmp_path / file
        path.rename(tmp_path / "copy")
        path.symlink_to(tmp_path / "copy")
        assert jobs.request("plan_job", "demo", "p")["status"] == "pin_mismatch"
        path.unlink()
        path.write_text("changed")
        assert jobs.request("execute_job", "demo", "r")["status"] == "pin_mismatch"
        assert jobs.discover()["jobs"][0]["runs_left"] == 1
        assert not (tmp_path / "calls").exists()


def test_crash_and_changed_policy(config, monkeypatch):
    manifest, root = config

    def crash(script, **kwargs):
        assert kwargs == dict(cores=1, timeout=10, max_new_stage_executions=1,
                              out=root / "run-1", cache=root / "cache", use_config=False, cancelled=None)
        raise KeyboardInterrupt

    monkeypatch.setattr(launch, "run_script", crash)
    with open_jobs(*config) as jobs, pytest.raises(KeyboardInterrupt):
        jobs.request("execute_job", "demo", "once")
    with open_jobs(*config) as jobs:
        assert jobs.request("execute_job", "demo", "once")["status"] == "unresolved"
        assert jobs.request("plan_job", "demo", "another")["status"] == "unresolved"
        assert jobs.discover()["jobs"][0]["runs_left"] == 0
    manifest.write_text(manifest.read_text().replace('"cores": 1', '"cores": 2'))
    with pytest.raises(ValueError), open_jobs(*config):
        pytest.fail()


def test_existing_directory(config):
    _, root = config
    with open_jobs(*config) as jobs:
        out = root / "run-1"
        out.mkdir()
        (out / "report.json").write_text("keep")
        assert jobs.request("execute_job", "demo", "one") == {"status": "error"}
        assert (out / "report.json").read_text() == "keep"


def test_stdio(config, tmp_path):
    if find_spec("mcp") is None:
        pytest.skip("optional MCP SDK is not installed")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    manifest, root = config
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "praxic.job_server", "--manifest", str(manifest), "--output-root", str(root)],
        env={"PYTHONPATH": str(Path(job_server.__file__).resolve().parents[1])},
    )

    async def exercise(restart):
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert {t.name: t.annotations.readOnlyHint for t in tools} == {
                "plan_job": False, "execute_job": False, "list_jobs": True}

            async def call(name, **args):
                response = await session.call_tool(name, args)
                assert not response.isError, response.content
                assert str(tmp_path) not in str(response) and "private diagnostics" not in str(response)
                return response.structuredContent

            assert (await call("list_jobs"))["jobs"][0]["runs_left"] == int(not restart)
            for invalid in ({"job": "unknown"}, {"request_id": "../x"}, {"args": []}, {"script": "demo.py"}):
                args = {"job": "demo", "request_id": "x", **invalid}
                assert (await session.call_tool("execute_job", args)).isError
            plan = await call("plan_job", job="demo", request_id="p")
            assert plan["status"] == "planned" and plan["new"] == 1
            conflict = await call("execute_job", job="demo", request_id="p")
            assert conflict["status"] == "request_conflict"
            run = await call("execute_job", job="demo", request_id="r")
            assert run["status"] == "complete" and run["new_stage_executions"] == 1
            assert (root / run["report"]).is_file()
            for name in ("plan_job", "execute_job"):
                assert (await call(name, job="demo", request_id="extra"))["status"] == "limit_reached"
            return plan, run

    first = asyncio.run(exercise(False))
    assert asyncio.run(exercise(True)) == first
    assert (tmp_path / "calls").read_text().splitlines() == ["called", "called"]


@pytest.mark.parametrize(("key", "limit", "status"), [
    ("max_new_stage_executions", 0, "budget_exceeded"), ("timeout", 0.001, "timeout"),
])
def test_failed_attempt_is_spent(config, key, limit, status):
    manifest, _ = config
    doc = json.loads(manifest.read_text())
    doc["jobs"]["demo"][key] = limit
    manifest.write_text(json.dumps(doc))
    with open_jobs(*config) as jobs:
        result = jobs.request("execute_job", "demo", "once")
        assert result["status"] == status
        assert "error" not in result and "script" not in result
    with open_jobs(*config) as jobs:
        assert jobs.request("execute_job", "demo", "once") == result
        assert jobs.request("execute_job", "demo", "again")["status"] == "limit_reached"


@pytest.mark.parametrize("action", ["plan_job", "execute_job"])
def test_cancel_active_script(config, tmp_path, action):
    manifest, _ = config
    script = tmp_path / "demo.py"
    marker = tmp_path / "pid"
    # Block inside the planning interpreter or a separately tracked parallel stage.
    script.write_text('''
import os, signal, sys, time
from pathlib import Path
from praxic import experiment_main, python_stage

def block():
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path(__file__).with_name("pid").write_text(str(os.getpid()))
    time.sleep(20)

@python_stage
def seed(inputs):
    block()

def experiment(run):
    return seed(run)

if __name__ == "__main__":
    assert sys.flags.safe_path
    if "--count" in sys.argv:
        block()
    raise SystemExit(experiment_main(experiment))
''')
    doc = json.loads(manifest.read_text())
    doc["jobs"]["demo"].update(cores=2, sha256=hashlib.sha256(script.read_bytes()).hexdigest())
    manifest.write_text(json.dumps(doc))
    cancelled = threading.Event()
    with job_server.open_jobs(*config) as jobs, ThreadPoolExecutor(1) as pool:
        future = pool.submit(jobs.request, action, "demo", "once", cancelled=cancelled)
        try:
            deadline = time.monotonic() + 8
            while not marker.exists() and not future.done() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert marker.exists()
        finally:
            cancelled.set()
        assert future.result(timeout=3) == {"status": "cancelled"}
        stat = Path(f"/proc/{int(marker.read_text())}/stat")
        # A killed grandchild may briefly remain a zombie until reaped by init.
        deadline = time.monotonic() + 1
        while stat.exists():
            try:
                if stat.read_text().split()[2] in ("Z", "X"):
                    break
            except FileNotFoundError:
                break
            assert time.monotonic() < deadline
            time.sleep(0.01)
    with job_server.open_jobs(*config) as jobs:
        assert jobs.request(action, "demo", "once") == {"status": "cancelled"}
        assert jobs.request(action, "demo", "again") == {"status": "limit_reached"}
        other = "plan_job" if action == "execute_job" else "execute_job"
        assert jobs.request(other, "demo", "once") == {"status": "request_conflict"}


@pytest.mark.parametrize("action", ["plan_job", "execute_job"])
def test_cancel_before_script_spawn(config, tmp_path, action):
    cancelled = threading.Event()
    cancelled.set()
    with job_server.open_jobs(*config) as jobs:
        assert jobs.request(action, "demo", "once", cancelled=cancelled) == {"status": "cancelled"}
        assert jobs.request(action, "demo", "once") == {"status": "cancelled"}
        assert jobs.request(action, "demo", "again") == {"status": "limit_reached"}
    assert not (tmp_path / "calls").exists()


def test_unknown_cleanup_blocks_new_jobs(config, monkeypatch):
    cancelled = threading.Event()

    class Process:
        returncode = None

        def __init__(self, *args, **kwargs):
            cancelled.set()

    def failed_stop(proc, directory):
        raise OSError("cleanup failed")

    monkeypatch.setattr(launch.subprocess, "Popen", Process)
    monkeypatch.setattr(launch, "_stop", failed_stop)
    with job_server.open_jobs(*config) as jobs:
        with pytest.raises(RuntimeError, match="cleanup"):
            jobs.request("plan_job", "demo", "once", cancelled=cancelled)
        assert jobs.request("plan_job", "demo", "once") == {"status": "unresolved"}
        assert jobs.request("execute_job", "demo", "another") == {"status": "unresolved"}


def test_repeated_cancellation_holds_lock_until_recorded(config, monkeypatch):
    pytest.importorskip("anyio")
    started, stopping, release = threading.Event(), threading.Event(), threading.Event()

    def plan(script, *, cancelled, **options):
        started.set()
        assert cancelled.wait(5)
        stopping.set()
        assert release.wait(5)
        return {"status": "cancelled", "error": "private diagnostics", "script": str(script)}

    monkeypatch.setattr(launch, "plan_script", plan)

    async def exercise(jobs):
        lock = asyncio.Lock()
        args = {"job": "demo", "request_id": "once"}
        task = asyncio.create_task(job_server._call(jobs, lock, "plan_job", args))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            assert await asyncio.to_thread(stopping.wait, 3)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert await job_server._call(jobs, lock, "list_jobs", {}) == {"status": "busy"}
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await job_server._call(jobs, lock, "plan_job", args) == {"status": "cancelled"}

    with job_server.open_jobs(*config) as jobs:
        asyncio.run(exercise(jobs))


def test_required_flags_and_optional_sdk(config, monkeypatch, capsys):
    manifest, root = config
    monkeypatch.setattr(sys, "argv", ["praxic-jobs-mcp"])
    with pytest.raises(SystemExit):
        job_server.main()
    error = capsys.readouterr().err
    assert "--manifest" in error and "--output-root" in error
    monkeypatch.setitem(sys.modules, "mcp", None)
    monkeypatch.setitem(sys.modules, "mcp.server", None)
    monkeypatch.setattr(sys, "argv", ["praxic-jobs-mcp", "--manifest", str(manifest),
                                     "--output-root", str(root)])
    with pytest.raises(SystemExit):
        job_server.main()
    assert "praxic[agents]" in capsys.readouterr().err


def test_job_ignores_ambient_cache_policy(config, monkeypatch):
    manifest, root = config
    monkeypatch.setenv("PRAXIC_CACHE_LOCK_MODE", "flock")
    with open_jobs(*config) as jobs:
        assert jobs.request("plan_job", "demo", "first")["status"] in ("partial", "planned")
        monkeypatch.setenv("PRAXIC_CACHE_LOCK_MODE", "lockfile")
        monkeypatch.setenv("PRAXIC_CACHE_MAX_GB", "invalid")
        monkeypatch.setenv("PRAXIC_PROFILE", "publication")
        monkeypatch.setenv("PRAXIC_CONFIG", str(manifest))
        result = jobs.request("execute_job", "demo", "second")
        assert result["status"] == "complete", result
        data = json.loads((root / result["report"]).read_bytes())
        assert data["configuration"]["profile"] == "quick"
