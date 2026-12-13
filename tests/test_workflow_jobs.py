"""Approved workflow pins, passive planning and real budgeted launches."""

import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import sys

import pytest

from praxic import job_server
from praxic.job_server import open_jobs


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def project(tmp_path):
    source = Path(__file__).resolve().parents[1] / "examples" / "modules"
    folder = tmp_path / "graph"
    for name in ("data", "smooth", "score"):
        shutil.copytree(source / name, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
    graph = json.loads((source / "workflow.json").read_text())
    graph["sweeps"] = {"window": [5], "method": ["mean"]}
    workflow = folder / "workflow.json"
    workflow.write_text(json.dumps(graph))
    root = tmp_path / "results"
    root.mkdir(mode=0o700)

    def approve(**changes):
        spec = {"workflow": "graph/workflow.json", "sha256": digest(workflow),
                "files": {str(p.relative_to(tmp_path)): digest(p) for p in folder.rglob("*")
                          if p.is_file() and p != workflow},
                "cores": 2, "timeout": 15, "max_new_stage_executions": 2, "max_runs": 2, "max_plans": 1}
        manifest = tmp_path / "jobs.json"
        manifest.write_text(json.dumps({"version": 1, "jobs": {"demo": {**spec, **changes}}}))
        return manifest, root

    return folder, approve


def test_plan_and_run(project, tmp_path, monkeypatch):
    folder, approve = project
    helper = folder / "smooth/series.py"
    marker = tmp_path / "called"
    with helper.open("a") as stream:
        stream.write(f"\nopen({str(marker)!r}, 'a').write('x')\n")
    config = approve()
    _, root = config
    monkeypatch.setenv("PRAXIC_CONFIG", "/missing")
    monkeypatch.setenv("PRAXIC_CACHE_MAX_GB", "invalid")
    monkeypatch.setenv("PRAXIC_PROFILE", "publication")
    with open_jobs(*config) as jobs:
        assert jobs.discover()["jobs"][0]["kind"] == "workflow"
        assert jobs.request("plan_job", "demo", "p") == {"status": "planned", "branches": 1, "nodes": 2}
        assert not marker.exists() and not list((root / "cache").iterdir())
        assert jobs.request("plan_job", "demo", "q")["status"] == "limit_reached"
        assert jobs.request("execute_job", "demo", "p")["status"] == "request_conflict"
        first = jobs.request("execute_job", "demo", "r")
        assert first["status"] == "complete", first
        assert first["new_stage_executions"] == 2 and first["cached"] == 0
        assert json.loads((root / first["report"]).read_bytes())["configuration"]["profile"] == "quick"
    with open_jobs(*config) as jobs:
        assert jobs.request("execute_job", "demo", "r") == first
        second = jobs.request("execute_job", "demo", "s")
        assert second["cached"] == 2 and second["new_stage_executions"] == 0
        assert second["report"] != first["report"]
        assert jobs.request("execute_job", "demo", "t")["status"] == "limit_reached"
    assert marker.read_text() == "x"


@pytest.mark.parametrize("filename", ["smooth/module.json", "smooth/series.py", "score/score.py",
                                      "data/clean.csv", "workflow.json", "smooth/shadow.py"])
def test_changed_files(project, filename):
    folder, approve = project
    with open_jobs(*approve()) as jobs:
        with (folder / filename).open("ab") as stream:
            stream.write(b"\n")
        for action in ("plan_job", "execute_job"):
            assert jobs.request(action, "demo", "id") == {"status": "pin_mismatch"}
        assert jobs.discover()["jobs"][0]["runs_left"] == 2


@pytest.mark.parametrize("case", ["missing", "extra", "traversal", "symlink", "hardlink", "mixed", "input"])
def test_bad_policy(project, tmp_path, case):
    folder, approve = project
    manifest, root = approve()
    doc = json.loads(manifest.read_text())
    spec = doc["jobs"]["demo"]
    helper = folder / "smooth/series.py"
    if case == "missing":
        del spec["files"]["graph/smooth/series.py"]
    elif case == "extra":
        extra = folder / "unused"
        extra.write_text("extra")
        spec["files"]["graph/unused"] = digest(extra)
    elif case == "traversal":
        spec["workflow"] = "graph/../graph/workflow.json"
    elif case == "symlink":
        helper.rename(tmp_path / "helper")
        helper.symlink_to(tmp_path / "helper")
    elif case == "hardlink":
        (tmp_path / "helper").hardlink_to(helper)
    elif case == "mixed":
        spec["script"] = "also.py"
    else:
        (folder / "data/clean.csv").unlink()
        del spec["files"]["graph/data/clean.csv"]
    manifest.write_text(json.dumps(doc))
    with pytest.raises((OSError, ValueError)), open_jobs(manifest, root):
        pytest.fail()
    assert not list(root.iterdir())


@pytest.mark.parametrize("settings,status", [({"max_new_stage_executions": 1}, "budget_exceeded"),
                                             ({"timeout": 0.001}, "timeout")])
def test_spent(project, settings, status):
    _, approve = project
    with open_jobs(*approve(max_runs=1, **settings)) as jobs:
        result = jobs.request("execute_job", "demo", "r")
        assert result["status"] == status
        if status == "budget_exceeded":
            assert result["new_stage_executions"] == 1
        assert jobs.request("execute_job", "demo", "r") == result
        assert jobs.request("execute_job", "demo", "s")["status"] == "limit_reached"


def test_stdio(project):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    _, approve = project
    manifest, root = approve()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "praxic.job_server", "--manifest", str(manifest), "--output-root", str(root)],
        env={"PYTHONPATH": str(Path(job_server.__file__).resolve().parents[1])},
    )

    async def exercise():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            for action, status in (("plan_job", "planned"), ("execute_job", "complete")):
                args = {"job": "demo", "request_id": action}
                assert (await session.call_tool(action, dict(args, workflow="other"))).isError
                response = await session.call_tool(action, args)
                assert response.structuredContent["status"] == status
                assert str(root.parent) not in str(response) and "rmse" not in str(response)
                assert "graph/" not in str(response)

    asyncio.run(exercise())


def test_cancel_parallel_stage(project, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time

    folder, approve = project
    marker = tmp_path / "stage"
    (folder / "smooth/smooth.py").write_text(
        f"import time, pathlib\np = pathlib.Path({str(marker)!r})\n"
        "p.write_text('started')\ntime.sleep(1)\np.write_text('finished')\n")
    cancelled = threading.Event()
    with open_jobs(*approve()) as jobs, ThreadPoolExecutor(1) as pool:
        future = pool.submit(jobs.request, "execute_job", "demo", "r", cancelled=cancelled)
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        cancelled.set()
        assert future.result(timeout=3) == {"status": "cancelled"}
        assert jobs.request("execute_job", "demo", "r") == {"status": "cancelled"}
        time.sleep(1.1)
        assert marker.read_text() == "started"


def test_shared_ledger_and_fresh_output(project, tmp_path):
    _, approve = project
    manifest, root = approve()
    doc = json.loads(manifest.read_text())
    script = tmp_path / "demo.py"
    script.write_text("raise SystemExit(1)")
    policy = dict(doc["jobs"]["demo"], script="demo.py", sha256=digest(script), files={})
    del policy["workflow"]
    doc["jobs"]["script"] = policy
    manifest.write_text(json.dumps(doc))
    with open_jobs(manifest, root) as jobs:
        assert jobs.request("plan_job", "demo", "p")["status"] == "planned"
        assert jobs.request("execute_job", "script", "p")["status"] == "request_conflict"
        out = root / "run-2"
        out.mkdir()
        (out / "report.json").write_text("keep")
        assert jobs.request("execute_job", "demo", "r") == {"status": "error"}
        assert (out / "report.json").read_text() == "keep"


def test_cache_only_job(project):
    _, approve = project
    manifest, root = approve()
    doc = json.loads(manifest.read_text())
    doc["jobs"]["cached"] = dict(doc["jobs"]["demo"], max_new_stage_executions=0)
    manifest.write_text(json.dumps(doc))
    with open_jobs(manifest, root) as jobs:
        cold = jobs.request("execute_job", "cached", "cold")
        assert cold == {"status": "budget_exceeded", "new_stage_executions": 0}
        assert jobs.request("execute_job", "demo", "fill")["status"] == "complete"
        warm = jobs.request("execute_job", "cached", "warm")
        assert warm["status"] == "complete" and warm["cached"] == 2 and warm["new_stage_executions"] == 0
