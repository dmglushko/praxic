import asyncio
import hashlib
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
    stage = {"stage": "score", "status": "MISS", "cached": False, "reused": False, "dry_run": False,
             "execution": {"benchmark": {"repeats": 2, "warmup": 0}, "varying_info_fields": ["Private key"]}}
    measured = {**report, "branches": [{**report["branches"][0], "stages": [stage]}]}
    (tmp_path / "measured.json").write_text(json.dumps(measured))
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
    from praxic.study import add_study_entry, create_study

    create_study(tmp_path / "notes.json", "Private title")
    add_study_entry(tmp_path / "notes.json", "a", "observation", "Private note", files=[("run", "report.json")])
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
                "compare_reproduction", "paired_uncertainty", "cite_result", "check_citation", "inspect_study",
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
            varied = await call("audit_measurements", runs=["measured.json"])
            assert varied["flags"][0]["kind"] == "varying_info"
            assert varied["flags"][0]["fields"] == 1 and "Private key" not in str(varied)
            verification = await call("verify", report_path=".", protocol_path="checks.json")
            assert verification["status"] == "pass"
            assert "branches" not in verification["checks"][0]
            cited = await call("cite_result", run=".", branch=0, output="score")
            assert cited["result"] == {"kind": "scalar", "type": "int", "value": 3}
            assert (await call("check_citation", run="report.json", citation=cited))["status"] == "verified"
            summary = await call("inspect_study", notebook="notes.json")
            assert summary["text"] == "hidden" and summary["entries"][0]["files"] == {"run": 1}
            assert "Private" not in str(summary) and "report.json" not in str(summary)
            denied = await session.call_tool("inspect_study", {"notebook": "notes.json", "entry_id": "a",
                                                               "include_text": True})
            assert denied.isError and "--allow-study-text" in str(denied.content)
            for run in ("escape", "../outside.json", str(tmp_path / "report.json")):
                error = await session.call_tool("inspect_run", {"run": run})
                assert error.isError and str(tmp_path) not in str(error.content)
            for notebook in ("escape/report.json", "../notes.json", str(tmp_path / "notes.json"), "checks.json"):
                error = await session.call_tool("inspect_study", {"notebook": notebook})
                assert error.isError and str(tmp_path) not in str(error.content)

        text = StdioServerParameters(command=params.command, args=[*params.args, "--allow-study-text"], env=params.env)
        async with stdio_client(text) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            shown = await session.call_tool("inspect_study", {"notebook": "notes.json", "entry_id": "a",
                                                              "include_text": True})
            assert not shown.isError and shown.structuredContent["entries"][0]["text"] == "Private note"
            assert "report.json" not in str(shown) and str(tmp_path) not in str(shown)

    before = _tree(tmp_path)
    asyncio.run(asyncio.wait_for(exercise(), timeout=30))
    assert _tree(tmp_path) == before


REPORT = {
    "saved_run": True, "format_version": 2, "dry_run": False, "branch_count": 2, "warnings": [],
    "cache_root": "/private/cache",
    "branches": [
        {"index": 0, "choices": {"method": "a"}, "stages": [], "error": None,
         "outputs": {"score": 3, "summary": {"values": [1.5, -0.0]},
                     "mesh": {"$artifact": {"content_id": "c" * 64, "size_bytes": 9, "path": "/private/mesh"}}}},
        {"index": 1, "choices": {"method": "b"}, "stages": [], "error": None, "outputs": {"score": 4}},
    ],
}


def _share(tmp_path):
    """A shared root with one saved run and a study whose evidence is outside the response."""
    from praxic.study import add_study_entry, create_study

    share = tmp_path / "share"
    (share / "run").mkdir(parents=True)
    (share / "run/report.json").write_text(json.dumps(REPORT))
    (share / "data.csv").write_text("secret,value\n")
    book = share / "notes.json"
    create_study(book, "Private title")
    add_study_entry(book, "q", "question", "Private question text?")
    add_study_entry(book, "h", "hypothesis", "Private hypothesis", depends_on=["q"])
    add_study_entry(book, "o1", "observation", "Private observation",
                    supports=["h"], files=[("run", "run/report.json"), ("dataset", "data.csv")])
    add_study_entry(book, "o2", "observation", "Other", contradicts=["h"], files=[("dataset", "data.csv")])
    return share


def _tree(path):
    """Names, types, sizes, times and bytes, to detect any change below the root."""
    state = {}
    for item in sorted(path.rglob("*")):
        info = item.lstat()
        data = item.read_bytes() if item.is_file() and not item.is_symlink() else None
        state[str(item.relative_to(path))] = (info.st_mode, info.st_size, info.st_mtime_ns, data)
    return state


def _call(server, name, **arguments):
    return asyncio.run(server.call_tool(name, arguments))[1]


def _mcp_server(share, **options):
    if find_spec("mcp") is None:
        pytest.skip("optional MCP SDK is not installed")
    fd = os.open(share, os.O_PATH | os.O_DIRECTORY)
    return fd, agent_server._server(fd, **options)


def test_study_summary_hides_text_paths_and_digests(tmp_path, monkeypatch):
    share = _share(tmp_path)
    fd = os.open(share, os.O_PATH | os.O_DIRECTORY)
    opened = []
    real_open = os.open

    def track(path, *args, **kwargs):
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    def refuse(*args, **kwargs):
        raise AssertionError("opened linked evidence")

    monkeypatch.setattr(agent_server.study, "_read", refuse)
    monkeypatch.setattr(agent_server.study, "_snapshot", refuse)
    monkeypatch.setattr(os, "open", track)
    try:
        digest, data = agent_server._notebook(fd, "notes.json")
    finally:
        monkeypatch.setattr(os, "open", real_open)
        os.close(fd)
    assert opened == ["notes.json"]
    assert digest == hashlib.sha256((share / "notes.json").read_bytes()).hexdigest()

    result = agent_server._study_summary(digest, data, None, None, False)
    text = json.dumps(result)
    for private in ("Private", "Other", "data.csv", "run/report.json", str(tmp_path)):
        assert private not in text
    for item in data["entries"]:
        for record in item["files"]:
            assert record["sha256"] not in text
    assert result["text"] == "hidden" and "title" not in result
    assert result["entry_count"] == result["selected"] == 4 and not result["truncated"]
    assert result["kinds"] == {"question": 1, "hypothesis": 1, "claim": 0, "observation": 2}
    assert result["links"] == {"supports": 1, "contradicts": 1, "depends_on": 1}
    hypothesis = next(item for item in result["entries"] if item["id"] == "h")
    assert hypothesis == {
        "id": "h", "kind": "hypothesis", "files": {},
        "outgoing": {"supports": {"count": 0, "ids": []}, "contradicts": {"count": 0, "ids": []},
                     "depends_on": {"count": 1, "ids": ["q"]}},
        "incoming": {"supports": {"count": 1, "ids": ["o1"]}, "contradicts": {"count": 1, "ids": ["o2"]},
                     "depends_on": {"count": 0, "ids": []}},
    }
    assert next(item for item in result["entries"] if item["id"] == "o1")["files"] == {"run": 1, "dataset": 1}

    picked = agent_server._study_summary(digest, data, None, "observation", False)
    assert [item["id"] for item in picked["entries"]] == ["o1", "o2"] and picked["entry_count"] == 4
    shown = agent_server._study_summary(digest, data, "q", None, True)
    assert shown["title"] == "Private title" and not shown["title_truncated"]
    assert shown["entries"][0]["text"] == "Private question text?"
    for entry_id, kind in (("missing", None), ("h", "claim")):
        with pytest.raises(ValueError) as error:
            agent_server._study_summary(digest, data, entry_id, kind, False)
        assert "missing" not in str(error.value)


def test_study_summary_bounds(tmp_path, root, monkeypatch):
    share = tmp_path / "share"
    entries = [{"id": "hub", "kind": "claim", "text": "x" * 5000, "files": [],
                "supports": [], "contradicts": [], "depends_on": []}]
    entries += [{"id": f"n{i}", "kind": "observation", "text": "t", "files": [],
                 "supports": ["hub"], "contradicts": [], "depends_on": []} for i in range(70)]
    data = {"format_version": 1, "title": "y" * 4001, "entries": entries}
    (share / "big.json").write_text(json.dumps(data))
    digest, loaded = agent_server._notebook(root, "big.json")
    result = agent_server._study_summary(digest, loaded, None, None, False)
    assert result["selected"] == 71 and result["truncated"] and len(result["entries"]) == agent_server._ENTRIES
    hub = result["entries"][0]["incoming"]["supports"]
    assert hub["count"] == 70 and len(hub["ids"]) == agent_server._LINKS
    shown = agent_server._study_summary(digest, loaded, "hub", None, True)
    assert len(shown["entries"][0]["text"]) == agent_server._TEXT and shown["entries"][0]["text_truncated"]
    assert len(shown["title"]) == agent_server._TEXT and shown["title_truncated"]

    entries[0]["id"] = "h" * (agent_server._ID + 1)
    for entry in entries[1:]:
        entry["supports"] = [entries[0]["id"]]
    (share / "long.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="longer than"):
        agent_server._study_summary(*agent_server._notebook(root, "long.json"), None, None, False)
    monkeypatch.setattr(agent_server, "_NOTEBOOK_BYTES", 64)
    with pytest.raises(ValueError):
        agent_server._notebook(root, "big.json")


def test_study_rejects_paths_and_malformed_notebooks(tmp_path, root):
    share = tmp_path / "share"
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"format_version": 1, "title": "t", "entries": []}))
    (share / "link.json").symlink_to(outside)
    (share / "dir.json").mkdir()
    (share / "dir.json/report.json").write_text(outside.read_text())
    (share / "notes.txt").write_text(outside.read_text())
    os.mkfifo(share / "pipe.json")
    entry = {"id": "a", "kind": "claim", "text": "t", "files": [], "supports": [], "contradicts": [],
             "depends_on": []}
    bad = {
        "invalid.json": b"{",
        "binary.json": b'{"format_version": 1, "title": "\xff", "entries": []}',
        "duplicate.json": b'{"format_version": 1, "format_version": 1, "title": "t", "entries": []}',
        "nan.json": b'{"format_version": 1, "title": "t", "entries": [], "x": NaN}',
        "list.json": b"[]",
        "version.json": json.dumps({"format_version": 2, "title": "t", "entries": []}).encode(),
        "kind.json": json.dumps({"format_version": 1, "title": "t", "entries": [{**entry, "kind": "x"}]}).encode(),
        "dangling.json": json.dumps({"format_version": 1, "title": "t",
                                     "entries": [{**entry, "supports": ["b"]}]}).encode(),
        "cycle.json": json.dumps({"format_version": 1, "title": "t", "entries": [
            {**entry, "depends_on": ["b"]}, {**entry, "id": "b", "depends_on": ["a"]}]}).encode(),
        "file.json": json.dumps({"format_version": 1, "title": "t", "entries": [{**entry, "files": [
            {"kind": "dataset", "path": "/etc/passwd", "sha256": "0" * 64}]}]}).encode(),
        "deep.json": b'{"format_version": 1, "title": "t", "entries": ' + b"[" * 100000 + b"]" * 100000 + b"}",
    }
    for name, raw in bad.items():
        (share / name).write_bytes(raw)
    for path in ("", ".", "..", "../outside.json", str(outside), "link.json", "dir.json", "notes.txt",
                 "pipe.json", "missing.json", *bad):
        with pytest.raises(ValueError) as error:
            agent_server._notebook(root, path)
        assert str(error.value) in {"Invalid evidence, path or tool arguments.",
                                    "Expected a relative evidence path below the root."}, path


def test_citation_tools(tmp_path):
    share = _share(tmp_path)
    fd, server = _mcp_server(share)
    from mcp.server.fastmcp.exceptions import ToolError

    try:
        before = _tree(share)
        cited = _call(server, "cite_result", run="run", branch=0, output=["summary", "values", 1])
        assert cited == {
            "praxic_citation": 1, "report_sha256": hashlib.sha256((share / "run/report.json").read_bytes()).hexdigest(),
            "coverage": "full", "branch": 0, "choices": {"method": "a"}, "output": ["summary", "values", 1],
            "result": {"kind": "scalar", "type": "float", "value": -0.0},
        }
        mesh = _call(server, "cite_result", run="run/report.json", branch=0, output="mesh")
        assert mesh["result"] == {"kind": "artifact", "content_id": "c" * 64, "size_bytes": 9}
        assert "private" not in json.dumps(mesh)
        assert _call(server, "check_citation", run="run", citation=cited) == {
            "status": "verified", "coverage": "full", "issues": []}
        forged = {**cited, "report_sha256": "0" * 64}
        assert _call(server, "check_citation", run="run", citation=forged)["status"] == "mismatch"
        assert _call(server, "check_citation", run="run", citation={**cited, "branch": 5})["status"] == "incomplete"
        assert _call(server, "check_citation", run="run", citation={"x": 1})["status"] == "incomplete"
        assert _tree(share) == before

        (share / "point.json").write_text(json.dumps(mesh))
        (share / "nested").mkdir()
        (share / "nested/report.json").write_text(json.dumps(mesh))
        (share / "escape.json").symlink_to(tmp_path / "outside.json")
        before = _tree(share)
        assert _call(server, "check_citation", run="run", citation="point.json")["status"] == "verified"
        for citation in ("nested", "escape.json", "../point.json", str(share / "point.json"), "data.csv"):
            with pytest.raises(ToolError) as error:
                _call(server, "check_citation", run="run", citation=citation)
            assert str(tmp_path) not in str(error.value)
        for arguments in ({"branch": -1, "output": "score"}, {"branch": 2, "output": "score"},
                          {"branch": 0, "output": []}, {"branch": 0, "output": "missing"},
                          {"branch": 0, "output": ["summary", "values", 2]}, {"branch": 0, "output": "summary"},
                          {"branch": "x", "output": "score"}, {"branch": 0, "output": {"a": 1}}):
            with pytest.raises(ToolError) as error:
                _call(server, "cite_result", run="run", **arguments)
            assert str(tmp_path) not in str(error.value)
        for run in ("data.csv", "../share/run", str(share / "run"), "missing"):
            with pytest.raises(ToolError):
                _call(server, "cite_result", run=run, branch=0, output="score")
        assert _tree(share) == before
    finally:
        os.close(fd)


def test_study_text_requires_operator_opt_in(tmp_path):
    share = _share(tmp_path)
    before = _tree(share)
    fd, closed = _mcp_server(share)
    from mcp.server.fastmcp.exceptions import ToolError

    try:
        summary = _call(closed, "inspect_study", notebook="notes.json")
        assert summary["text"] == "hidden" and "Private" not in json.dumps(summary)
        with pytest.raises(ToolError, match="--allow-study-text"):
            _call(closed, "inspect_study", notebook="notes.json", entry_id="q", include_text=True)
        with pytest.raises(ToolError, match="kind"):
            _call(closed, "inspect_study", notebook="notes.json", kind="note")
        with pytest.raises(ToolError, match="Unknown entry ID"):
            _call(closed, "inspect_study", notebook="notes.json", entry_id="zz")
    finally:
        os.close(fd)
    fd, open_server = _mcp_server(share, study_text=True)
    try:
        with pytest.raises(ToolError, match="entry_id"):
            _call(open_server, "inspect_study", notebook="notes.json", include_text=True)
        shown = _call(open_server, "inspect_study", notebook="notes.json", entry_id="o1", include_text=True)
        assert [item["text"] for item in shown["entries"]] == ["Private observation"]
        assert "data.csv" not in json.dumps(shown) and shown["entries"][0]["files"] == {"run": 1, "dataset": 1}
        hidden = _call(open_server, "inspect_study", notebook="notes.json", entry_id="o1")
        assert "text" not in hidden["entries"][0] and "title" not in hidden
    finally:
        os.close(fd)
    assert _tree(share) == before
