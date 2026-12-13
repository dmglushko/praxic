"""Portable projects keep the workflow graph and data identities intact."""

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from praxic import review_protocol
from praxic.project import _header, inspect_project, pack_project, restore_project
from praxic.project_cli import dispatch, register
from praxic.workflow_cli import dispatch as workflow_dispatch, register as workflow_register

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"
INPUTS = {name: EXAMPLE / f"data/{name}.csv" for name in ("signal", "clean")}


@pytest.fixture
def source(tmp_path):
    return shutil.copytree(EXAMPLE, tmp_path / "source")


@pytest.fixture
def cli():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="cmd")
    register(commands)
    workflow_register(commands)

    def invoke(*args):
        parsed = parser.parse_args(list(map(str, args)))
        return (dispatch if parsed.cmd == "project" else workflow_dispatch)(parsed)
    return invoke


def test_round_trip(tmp_path, cli, capsys):
    archive, dest = tmp_path / "sample.praxic", tmp_path / "restored"
    protocol = EXAMPLE / "workflow-review.json"
    assert cli("project", "pack", EXAMPLE, "-o", archive, "--protocol", protocol,
               "--preset", "signal-processing") == 0
    assert "omitted" in capsys.readouterr().out
    assert cli("project", "inspect", archive, "--json") == 0
    inventory = json.loads(capsys.readouterr().out)
    assert inventory["publisher_verified"] is False
    assert {r["input"] for r in inventory["files"] if not r["included"]} == INPUTS.keys()
    assert cli("project", "restore", archive, dest, "--input", "clean=x", "--input", "clean=y") == 2
    assert cli("project", "restore", archive, dest, "--input", f"signal={INPUTS['signal']}",
               "--input", f"clean={INPUTS['clean']}") == 0
    assert (dest / "preset.json").exists()
    assert (dest / "workflow.json").read_bytes() == (EXAMPLE / "workflow.json").read_bytes()
    pairs = []
    for root, review in [(EXAMPLE, protocol), (dest, dest / "review.json")]:
        out = tmp_path / f"run-{root.name}"
        assert cli("workflow", "run", root, "-o", out, "--cache-dir", tmp_path / f"cache-{root.name}") == 0
        result = review_protocol(out, review)
        assert result["status"] == "comparable"
        pairs.append(result["pairs"])
    assert pairs[0] and pairs[0] == pairs[1]


@pytest.mark.parametrize("include", [False, True])
def test_scope_and_determinism(tmp_path, source, include):
    marker = tmp_path / "executed"
    (source / "smooth/smooth.py").write_text(f"open({str(marker)!r}, 'w').close()")
    first, second = tmp_path / "a", tmp_path / "b"
    index = pack_project(source, first, include_inputs=include)
    for name in (".env", "smooth/credentials.json", "config.json", "score/unlisted.py"):
        (source / name).write_text("PRIVATE")
    assert pack_project(source / "workflow.json", second, include_inputs=include) == inspect_project(first) == index
    assert first.read_bytes() == second.read_bytes()
    assert b"PRIVATE" not in first.read_bytes()
    for record in index["files"]:
        if record["role"] == "input":
            raw = INPUTS[record["input"]].read_bytes()
            assert record["size"] == len(raw) and record["sha256"] == hashlib.sha256(raw).hexdigest()
            assert (raw in first.read_bytes()) == include
    dest = tmp_path / "dest"
    assert restore_project(first, dest, inputs={} if include else INPUTS) == index
    assert not marker.exists()
    with pytest.raises(FileExistsError):
        restore_project(first, dest)
    with pytest.raises(FileExistsError):
        pack_project(source, first)


def test_input_matching(tmp_path):
    archive, dest = tmp_path / "a", tmp_path / "d"
    pack_project(EXAMPLE, archive)
    bad = tmp_path / "bad"
    bad.write_bytes(b"x" * INPUTS["signal"].stat().st_size)
    for supplied in ({}, dict(INPUTS, extra=bad), dict(INPUTS, signal=bad), dict(INPUTS, signal=INPUTS["clean"])):
        with pytest.raises(ValueError):
            restore_project(archive, dest, inputs=supplied)
        assert not dest.exists()


@pytest.mark.parametrize("kind", ["link", "ancestor", "hardlink", "fifo", "module", "missing"])
def test_source_files(tmp_path, source, kind):
    path = source / "data/signal.csv"
    if kind in ("ancestor", "module"):
        path = source / ("smooth" if kind == "module" else "data")
    old = path.rename(tmp_path / "old")
    if kind == "fifo":
        os.mkfifo(path)
    elif kind == "hardlink":
        os.link(old, path)
    elif kind != "missing":
        path.symlink_to(old)
    with pytest.raises((ValueError, OSError)):
        pack_project(source, tmp_path / "a")


def test_local_links(tmp_path):
    archive = tmp_path / "a"
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    pack_project(EXAMPLE, archive)
    for operation in (lambda: pack_project(EXAMPLE, link / "b"), lambda: inspect_project(link / "a"),
                      lambda: restore_project(archive, link / "d", inputs=INPUTS),
                      lambda: restore_project(archive, tmp_path / "d", inputs=dict(INPUTS, clean=link / "a"))):
        with pytest.raises(ValueError, match="symlink"):
            operation()


@pytest.mark.parametrize("kind", ["duplicate", "extra", "escape", "absolute", "digest", "size",
                                  "corrupt", "trailing", "truncated", "checksum", "role", "credentials"])
def test_bad_archive(tmp_path, kind):
    archive, dest = tmp_path / "a", tmp_path / "d"
    index = pack_project(EXAMPLE, archive, include_inputs=True)
    data = archive.read_bytes()[len(_header(index)):]
    first = index["files"][0]
    if kind == "duplicate":
        index["files"].insert(0, first)
    elif kind == "extra":
        index["files"].append(dict(first, path="zzz", size=0, sha256=hashlib.sha256(b"").hexdigest()))
    elif kind in ("escape", "absolute", "credentials"):
        first["path"] = {"escape": "../outside", "absolute": "/tmp/outside", "credentials": ".env"}[kind]
    elif kind == "digest":
        first["sha256"] = "0" * 64
    elif kind == "size":
        first["size"] += 1
    elif kind == "role":
        first["role"] = "code"
    elif kind == "corrupt":
        data = b"!" + data[1:]
    elif kind == "trailing":
        data += b"!"
    elif kind == "truncated":
        data = data[:-1]
    header = _header(index)
    archive.write_bytes((b"!" + header[1:] if kind == "checksum" else header) + data)
    with pytest.raises((ValueError, OSError)):
        inspect_project(archive)
    with pytest.raises((ValueError, OSError)):
        restore_project(archive, dest)
    assert not dest.exists()


def test_contracts(tmp_path, source):
    archive = tmp_path / "a"
    workflow = source / "workflow.json"
    for field in ("protocol", "preset"):
        with pytest.raises(ValueError):
            pack_project(source, archive, **{field: workflow})
    doc = json.loads(workflow.read_text())
    for change in ({"labels": {"series": "/home/person/raw"}}, {"artifacts": {"bad": "score.missing"}},
                   {"nodes": {"bad": {}}}, {"inputs": {"bad": {"path": "../data"}}}):
        workflow.write_text(json.dumps(doc | change))
        with pytest.raises(ValueError):
            pack_project(source, archive)
        assert not archive.exists()


def test_rehashed_invalid_workflow(tmp_path):
    archive = tmp_path / "a"
    index = pack_project(EXAMPLE, archive)
    payload = archive.read_bytes()[len(_header(index)):]
    workflow = index["files"][-1]
    assert workflow["path"] == "workflow.json"
    payload = payload.replace(b"score.rmse", b"score.typo")
    workflow["sha256"] = hashlib.sha256(payload[-workflow["size"]:]).hexdigest()
    archive.write_bytes(_header(index) + payload)
    with pytest.raises(ValueError, match="unknown metric"):
        inspect_project(archive)


def test_executable_entry_and_shared_module(source, tmp_path):
    manifest = source / "smooth/module.json"
    manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"runtime": "executable"}))
    (source / "smooth/smooth.py").chmod(0o700)
    workflow = source / "workflow.json"
    doc = json.loads(workflow.read_text())
    doc["nodes"]["again"] = doc["nodes"]["smooth"] | {"module": "smooth/module.json"}
    workflow.write_text(json.dumps(doc))
    archive, dest = tmp_path / "a", tmp_path / "d"
    pack_project(source, archive, include_inputs=True)
    restore_project(archive, dest)
    assert os.access(dest / "smooth/smooth.py", os.X_OK)
    assert not os.access(dest / "smooth/series.py", os.X_OK)
