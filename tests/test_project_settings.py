"""Portable settings are explicit, byte-preserving and checked on both ends."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from praxic.cli import main
from praxic.config import new_config
from praxic.presets import preset_catalog
from praxic.project import _header, inspect_project, pack_project, restore_project
from praxic.starters import create_project


@pytest.fixture
def starter(tmp_path):
    root = tmp_path / "source"
    create_project(root, preset="numerical-simulation")
    return root


@pytest.mark.parametrize("preset", preset_catalog())
def test_complete_starter(tmp_path, preset, monkeypatch, capsys):
    source = tmp_path / "sender"
    files = create_project(source, preset=preset)["files"]
    (source / "notes.txt").write_text("unrelated")
    archive = tmp_path / "handoff"
    monkeypatch.chdir(source)
    monkeypatch.setenv("PRAXIC_MACHINE_CONFIG", str(tmp_path / "absent"))
    monkeypatch.setenv("PRAXIC_CONFIG", str(tmp_path / "private"))
    monkeypatch.setenv("PRAXIC_PROFILE", "invalid")
    assert main(["project", "pack", ".", "--include-inputs", "--protocol", "review.json",
                 "--settings", "praxic.json", "-o", str(archive), "--json"]) == 0
    records = json.loads(capsys.readouterr().out)["files"]
    assert records == inspect_project(archive)["files"]
    assert str(tmp_path).encode() not in archive.read_bytes()
    assert b"unrelated" not in archive.read_bytes()
    recipient = tmp_path / "recipient"
    recipient.mkdir()
    monkeypatch.chdir(recipient)
    restore_project(archive, "copy")
    expected = set(files) - {"README.md"}
    assert {r["path"] for r in records} == expected
    for name in expected:
        assert (Path("copy") / name).read_bytes() == (source / name).read_bytes()


def test_explicit_settings_only(starter, tmp_path, monkeypatch):
    archive = tmp_path / "default"
    settings = starter / "praxic.json"
    monkeypatch.chdir(starter)
    monkeypatch.setenv("PRAXIC_CONFIG", str(settings))
    pack_project(starter, archive)
    for name in ("praxic.json", "data.json", "review.json"):
        assert (starter / name).read_bytes() not in archive.read_bytes()
    custom = tmp_path / "custom.json"
    raw = json.dumps(new_config(profile="development"), indent=4).encode() + b"\r\n"
    custom.write_bytes(raw)
    explicit = tmp_path / "explicit"
    index = pack_project(starter, explicit, settings=custom)
    assert [r for r in index["files"] if r["role"] == "settings"] == [
        dict(path="praxic.json", role="settings", included=True, size=len(raw),
             sha256=hashlib.sha256(raw).hexdigest())]
    assert (starter / "data.json").read_bytes() not in explicit.read_bytes()
    restore_project(explicit, tmp_path / "copy", inputs={"data": starter / "data.json"})
    assert (tmp_path / "copy/praxic.json").read_bytes() == raw


def test_restored_run(starter, tmp_path, monkeypatch, capsys):
    settings = starter / "praxic.json"
    config = json.loads(settings.read_bytes())
    config.update(execution={"cores": 1, "repeats": 2}, cache={"mode": "off"})
    settings.write_text(json.dumps(config))
    archive, dest = tmp_path / "pack", tmp_path / "restored"
    pack_project(starter, archive, settings=settings, protocol=starter / "review.json", include_inputs=True)
    restore_project(archive, dest)
    for key in list(os.environ):
        if key.startswith("PRAXIC_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty"))

    def run(root):
        monkeypatch.chdir(root)
        assert main(["workflow", "run", ".", "-o", "run", "--cache-dir", "cache", "--json"]) == 0
        result = json.loads(capsys.readouterr().out)
        saved = json.loads(Path("run/report.json").read_bytes())["configuration"]
        assert saved["execution"]["repeats"] == 2 and saved["cache"]["mode"] == "off"
        assert saved["preset"] == "numerical-simulation" and saved["profile"] == "research"
        assert main(["review", "run", "--protocol", "review.json", "--json"]) == 0
        review = json.loads(capsys.readouterr().out)
        assert review["status"] == "comparable" and review["pairs"]
        return saved, result["rows"], review["pairs"]

    assert run(starter) == run(dest)


@pytest.mark.parametrize("change", [{"scope": "machine"}, {"machine": {"max_cores": 2}},
                                    {"unknown": True}, {"execution": {"unknown": True}}])
def test_invalid_settings(starter, tmp_path, change):
    settings = starter / "praxic.json"
    settings.write_text(json.dumps(new_config() | change))
    with pytest.raises(ValueError):
        pack_project(starter, tmp_path / "pack", settings=settings)
    assert not (tmp_path / "pack").exists()


def test_missing_or_aliased_settings(starter, tmp_path):
    archive = tmp_path / "pack"
    with pytest.raises(FileNotFoundError):
        pack_project(starter, archive, settings=tmp_path / "absent")
    (starter / "data.json").write_bytes((starter / "praxic.json").read_bytes())
    with pytest.raises(ValueError, match="duplicate"):
        pack_project(starter, archive, settings=starter / "experiment/../data.json")
    workflow = starter / "workflow.json"
    doc = json.loads(workflow.read_bytes())
    doc["inputs"]["data"]["path"] = "praxic.json"
    workflow.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="reserved"):
        pack_project(starter, archive, include_inputs=True)
    assert not archive.exists()


@pytest.mark.parametrize("kind", ["corrupt", "omitted", "rehashed"])
def test_tampered_settings(starter, tmp_path, kind):
    archive = tmp_path / "pack"
    settings = starter / "praxic.json"
    index = pack_project(starter, archive, settings=settings)
    record = next(r for r in index["files"] if r["role"] == "settings")
    payload = archive.read_bytes()[len(_header(index)):]
    raw = settings.read_bytes()
    replacement = raw.replace(b'"project"', b'"machine"')
    if kind == "rehashed":
        record["sha256"] = hashlib.sha256(replacement).hexdigest()
    elif kind == "omitted":
        record["included"] = False
        replacement = b""
    archive.write_bytes(_header(index) + payload.replace(raw, replacement))
    with pytest.raises(ValueError):
        inspect_project(archive)
    with pytest.raises(ValueError):
        restore_project(archive, tmp_path / "copy", inputs={"data": starter / "data.json"})
    assert not (tmp_path / "copy").exists()


def test_inventory_dry_run_and_recheck_after_edits(starter, tmp_path, capsys):
    from praxic import project_inventory

    before = project_inventory(starter)
    assert main(["project", "pack", str(starter), "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["files"] == before["files"]
    assert not next(item for item in before["files"] if item["role"] == "input")["included"]
    source = starter / "data.json"
    archive = tmp_path / "project.praxic"
    source.write_text(source.read_text() + "\n")
    with pytest.raises(ValueError, match="changed after preview"):
        pack_project(starter, archive, expected=before)
    assert not archive.exists()
    after = project_inventory(starter)
    assert pack_project(starter, archive, expected=after) == after
    with pytest.raises(ValueError, match="changed after preview"):
        restore_project(archive, tmp_path / "new", inputs={"data": source}, expected=before)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("name", ["praxic.json", "PRAXIC.JSON"])
def test_settings_path_cannot_be_a_parent_directory(starter, tmp_path, name):
    (starter / "praxic.json").unlink()
    (starter / name).mkdir()
    (starter / "data.json").rename(starter / name / "data.json")
    file = starter / "workflow.json"
    doc = json.loads(file.read_text())
    doc["inputs"]["data"]["path"] = name + "/data.json"
    file.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="reserved"):
        pack_project(starter, tmp_path / "archive")


@pytest.mark.parametrize("label", ["see (/home/example/private.csv)", "source='/var/data.csv'",
                                    r"see [C:\data\file.txt]", "file:/tmp/data.txt"])
def test_metadata_checks_punctuation_delimited_paths(starter, tmp_path, label):
    file = starter / "workflow.json"
    doc = json.loads(file.read_text())
    doc["labels"]["origin"] = label
    file.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="machine-local"):
        pack_project(starter, tmp_path / "archive", include_inputs=True)
