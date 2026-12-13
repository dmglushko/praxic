import asyncio
import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import sys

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
                              out=root / "run-1", cache=root / "cache", use_config=False)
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
