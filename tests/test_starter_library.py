"""Contribute, relocate, inspect and run real offline starters."""

import argparse
import hashlib
import json
import math
import os
import shlex
import shutil
from pathlib import Path

import pytest

from praxic import load_run
from praxic.cli import main
from praxic.config import new_config
from praxic.presets import preset_protocol
from praxic.project import pack_project
from praxic.starter_cli import dispatch, dispatch_library, register, register_library
from praxic.starter_library import add_starter, list_starters, show_starter, verify_starter
from praxic.starters import create_project

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/contributions/decay"
ID = "decay@1.0.0"


@pytest.fixture
def source(tmp_path):
    root = shutil.copytree(EXAMPLE, tmp_path / "contribution")
    protocol = preset_protocol(
        root / "preset.json", baseline="euler", candidate="heun", budget=8,
        cases=[{"case": "slow"}, {"case": "fast"}],
        units={"progress": "steps", "quality": "fraction", "cost": "calls"},
    )
    (root / "review.json").write_text(json.dumps(protocol))
    return root


def pack(root, **kwargs):
    archive = root.parent / "handoff.praxic"
    options = dict(protocol=root / "review.json", preset=root / "preset.json", include_inputs=True)
    pack_project(root, archive, **(options | kwargs))
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()


def test_handoff(source, tmp_path, monkeypatch, capsys):
    for key in list(os.environ):
        if key.startswith("PRAXIC_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    register(commands)
    register_library(commands)

    def invoke(*args):
        parsed = parser.parse_args([*args, "--json"])
        assert (dispatch if parsed.command == "new" else dispatch_library)(parsed) == 0
        return json.loads(capsys.readouterr().out)

    (source / "rates.json").write_text('{"slow": 0.5, "fast": 2.0}')
    archive, pin = pack(source)
    monkeypatch.chdir(tmp_path)
    added = invoke("starter", "add", "library", ID, str(archive), "--sha256", pin)
    archive.unlink()
    source.rename(tmp_path / "old")
    Path("library").rename("moved")
    assert invoke("starter", "list", "moved") == added
    assert invoke("starter", "verify", "moved", ID, "--sha256", pin) == added
    details = invoke("starter", "show", "moved", ID, "--sha256", pin)["starters"][0]
    assert details["preset"]["metrics"]["quality"]["column"] == "error"
    assert details["protocol"]["review"]["budget"] == 8
    assert not details["publisher_verified"]
    result = invoke("new", "copy", "--library", "moved", "--starter", ID, "--sha256", pin)
    monkeypatch.chdir("copy")
    assert set(result["files"]) == {r["path"] for r in details["files"]}
    assert not Path("protocol.py").exists()
    for command in ("run", "review"):
        assert main([*shlex.split(result[command])[1:], "--json"]) == 0
        response = json.loads(capsys.readouterr().out)
    rows = load_run("run")
    assert len(rows) == 12
    slow = next(row for row in rows if row["case"] == "slow")
    assert json.loads(slow["endpoint"].path.read_bytes())["exact"] == pytest.approx(math.exp(-0.5))
    assert response["status"] == "comparable"
    assert {pair["match"]["case"] for pair in response["pairs"]} == {"slow", "fast"}


def test_no_execution_or_overwrite(source, tmp_path):
    marker = tmp_path / "executed"
    (source / "modules/decay/solve.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    archive, pin = pack(source)
    library, copy = tmp_path / "library", tmp_path / "copy"
    row = add_starter(library, ID, archive, sha256=pin)
    assert list_starters(library) == [row]
    assert verify_starter(library, ID, sha256=pin) == row
    assert show_starter(library, ID, sha256=pin)["sha256"] == pin
    create_project(copy, library=library, starter=ID, sha256=pin)
    with pytest.raises(FileExistsError):
        create_project(copy, library=library, starter=ID, sha256=pin)
    with pytest.raises(FileExistsError):
        add_starter(library, ID, archive, sha256=pin)
    assert not marker.exists()


@pytest.mark.parametrize("selection", ["../outside@1.0.0", "decay", "decay@latest", "x@1.0.0/../y", "x@"])
def test_require_specific_id(selection, tmp_path):
    with pytest.raises(ValueError):
        add_starter(tmp_path / "lib", selection, tmp_path / "missing", sha256="a" * 64)


def test_pins_tampering_and_links(source, tmp_path):
    archive, pin = pack(source)
    library, copy = tmp_path / "library", tmp_path / "copy"
    wrong = "0" * 64
    with pytest.raises(ValueError, match="SHA-256"):
        add_starter(library, ID, archive, sha256=wrong)
    add_starter(library, ID, archive, sha256=pin)
    for extra in ({}, {"sha256": wrong}, {"sha256": pin, "profile": "quick"},
                  {"sha256": pin, "preset": "generic"}, {"sha256": pin.upper()}):
        with pytest.raises(ValueError):
            create_project(copy, library=library, starter=ID, **extra)
    entry = library / ID / f"{pin}.praxic"
    entry.write_bytes(entry.read_bytes() + b"x")
    with pytest.raises(ValueError, match="SHA-256"):
        list_starters(library)
    with pytest.raises(ValueError, match="SHA-256"):
        create_project(copy, library=library, starter=ID, sha256=pin)
    entry.unlink()
    entry.symlink_to(archive)
    with pytest.raises(ValueError, match="symlink"):
        verify_starter(library, ID, sha256=pin)
    assert not copy.exists()


@pytest.mark.parametrize("options", [{"include_inputs": False}, {"protocol": None}, {"preset": None},
                                    {"settings": "conflict"}, {"settings": "unsupported"}])
def test_require_self_contained_project(source, tmp_path, options):
    if "settings" in options:
        setting = {"preset": "generic"} if options["settings"] == "conflict" else {"cache": {"mode": "off"}}
        options = {"settings": source / "praxic.json"}
        options["settings"].write_text(json.dumps(new_config() | setting))
    archive, pin = pack(source, **options)
    with pytest.raises(ValueError):
        add_starter(tmp_path / "library", ID, archive, sha256=pin)
    assert not (tmp_path / "library" / ID).exists()


@pytest.mark.parametrize("file,keys,value", [
    ("review", "review.quality", "calls"), ("review", "review.better", "higher"),
    ("review", "units.cost", "seconds"), ("review", "review.candidate", "unknown"),
    ("review", "constraints", []), ("review", "cases", [{"match": {"case": "slow"}}]),
    ("workflow", "labels.cost_unit", "s"), ("workflow", "metrics.cost", "solve.calls"),
    ("modules/decay/module", "metrics.error.direction", "maximize"),
])
def test_reject_inconsistent_declarations(source, tmp_path, file, keys, value):
    path = source / f"{file}.json"
    doc = json.loads(path.read_bytes())
    *parent, key = keys.split(".")
    obj = doc
    for part in parent:
        obj = obj[part]
    if key == "cost" and file == "workflow":
        del obj["calls"]
    obj[key] = value
    path.write_text(json.dumps(doc))
    archive, pin = pack(source)
    with pytest.raises(ValueError):
        add_starter(tmp_path / "library", ID, archive, sha256=pin)


def test_edit_generated_project_and_keep_versions_separate(tmp_path):
    root, library = tmp_path / "draft", tmp_path / "library"
    create_project(root, profile="quick")
    settings = root / "praxic.json"
    for version in (1, 2):
        data = json.loads((root / "data.json").read_bytes())
        data["reference"] -= version
        (root / "data.json").write_text(json.dumps(data))
        archive, pin = pack(root, preset="generic", settings=settings)
        add_starter(library, f"sensor@{version}.0.0", archive, sha256=pin)
        archive.unlink()
    first, second = list_starters(library)
    assert first["sha256"] != second["sha256"]
    restored = tmp_path / "copy"
    create_project(restored, library=library, starter="sensor@2.0.0", sha256=second["sha256"])
    assert (restored / "data.json").read_bytes() == (root / "data.json").read_bytes()
    assert (restored / "praxic.json").read_bytes() == settings.read_bytes()


def test_reject_ambiguous_library_entry(source, tmp_path):
    archive, pin = pack(source)
    library = tmp_path / "library"
    add_starter(library, ID, archive, sha256=pin)
    shutil.copyfile(archive, library / ID / ("a" * 64 + ".praxic"))
    with pytest.raises(ValueError, match="exactly one"):
        verify_starter(library, ID, sha256=pin)


def test_archive_checks_still_apply_with_valid_outer_pin(source, tmp_path):
    archive, _ = pack(source)
    content = archive.read_bytes()
    archive.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    pin = hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        add_starter(tmp_path / "library", ID, archive, sha256=pin)
