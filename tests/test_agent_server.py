import asyncio
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys

import pytest

from praxic import agent_server


@pytest.fixture
def root(tmp_path):
    directory = tmp_path / "share"
    directory.mkdir()
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        yield fd
    finally:
        os.close(fd)


def test_restricted_paths(tmp_path, root):
    share = tmp_path / "share"
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (share / "report.json").symlink_to(outside)
    (share / "sub").symlink_to(tmp_path, target_is_directory=True)
    (share / "bad.txt").write_text("{}")
    (share / "table.csv").touch()
    os.mkfifo(share / "pipe.json")
    for path in ("", ".", "report.json", "sub/outside.json", "../outside.json", str(outside),
                 "bad.txt", "pipe.json", "table.csv", "missing.json"):
        with pytest.raises(ValueError), agent_server._evidence(root, path):
            pytest.fail(path)


def test_file_pinned_and_protocol_must_be_file(tmp_path, root):
    report = tmp_path / "share/report.json"
    report.write_text("{}")
    with pytest.raises(ValueError), agent_server._evidence(root, ".", protocol=True):
        pytest.fail("accepted directory as protocol")
    with agent_server._evidence(root, ".") as path:
        report.unlink()
        report.symlink_to(tmp_path / "other.json")
        assert path.read_text() == "{}"


def test_requires_root_and_optional_sdk(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["praxic-mcp"])
    with pytest.raises(SystemExit):
        agent_server.main()
    assert "--root" in capsys.readouterr().err
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", None)
    monkeypatch.setattr(sys, "argv", ["praxic-mcp", "--root", str(tmp_path)])
    with pytest.raises(SystemExit):
        agent_server.main()
    assert "praxic[agents]" in capsys.readouterr().err


def test_stdio(tmp_path):
    if find_spec("mcp") is None:
        pytest.skip("optional MCP SDK is not installed")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    report = {
        "saved_run": True, "format_version": 2, "dry_run": False, "branch_count": 1, "warnings": [],
        "branches": [{"index": 0, "choices": {}, "stages": [], "error": None,
                      "outputs": {"case": 1, "score": 3}}],
    }
    protocol = {
        "format": "praxic-verification-protocol", "version": 1,
        "checks": [{"name": "limit", "output": "score", "op": "<=", "value": 4}],
    }
    (tmp_path / "report.json").write_text(json.dumps(report))
    (tmp_path / "checks.json").write_text(json.dumps(protocol))
    (tmp_path / "table.csv").write_text("case,method,n,score,time\nx,a,1,3,2\nx,b,1,4,1\n")
    spec = {
        "format": "praxic-review-protocol", "version": 1, "name": "score",
        "review": {"match": ["case"], "method": "method", "baseline": "a", "candidate": "b",
                   "progress": "n", "quality": "score", "cost": "time", "better": "higher", "target": 3},
        "cases": [{"match": {"case": "x"}}], "units": {"quality": "points", "cost": "s"},
    }
    (tmp_path / "review.json").write_text(json.dumps(spec))
    (tmp_path / "escape").mkdir()
    (tmp_path / "escape/report.json").symlink_to(tmp_path.parent / "outside.json")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "praxic.agent_server", "--root", str(tmp_path)],
        env={"PYTHONPATH": str(Path(agent_server.__file__).resolve().parents[1])},
    )

    async def exercise():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert {t.name for t in tools} == {
                "inspect_run", "compare_runs", "review_methods", "verify", "audit_measurements", "review_protocol",
                "compare_reproduction", "paired_uncertainty",
            }
            assert all(t.annotations.readOnlyHint for t in tools)

            async def call(name, **kwargs):
                response = await session.call_tool(name, kwargs)
                assert not response.isError, response.content
                assert str(tmp_path) not in str(response)
                return response.structuredContent

            assert (await call("inspect_run", run="."))["status"] == "complete"
            comparison = await call("compare_runs", baseline=".", candidate="report.json",
                                    metric="score", match=["case"], better="lower")
            assert comparison["pairs"][0]["delta"] == 0
            review = await call("review_methods", source="table.csv", method="method", match=["case"],
                                baseline="a", candidate="b", progress="n", quality="score",
                                cost="time", better="higher", target=3)
            assert review["pairs"][0]["delta"] == -1
            checked = await call("review_protocol", source="table.csv", protocol="review.json")
            assert checked["pairs"] == review["pairs"]
            matched = await call("compare_reproduction", baseline=".", reproduced="report.json")
            assert matched["status"] == "match" and matched["changes"] == []
            result = await call("paired_uncertainty", source="table.csv", protocol="review.json", replicate="case")
            assert result["groups"][0]["summary"]["mean"] == -1
            assert result["groups"][0]["summary"]["interval"] is None
            audited = await call("audit_measurements", runs=[".", "report.json"])
            assert audited["counts"]["fresh"] == 0
            assert audited["flags"][0]["kind"] == "duplicate_report"
            assert "requests" not in audited
            verification = await call("verify", report_path=".", protocol_path="checks.json")
            assert verification["status"] == "pass"
            assert "branches" not in verification["checks"][0]
            for run in ("escape", "../outside.json", str(tmp_path / "report.json")):
                error = await session.call_tool("inspect_run", {"run": run})
                assert error.isError and str(tmp_path) not in str(error.content)

    asyncio.run(asyncio.wait_for(exercise(), timeout=30))
