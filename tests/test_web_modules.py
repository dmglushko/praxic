"""Module authoring actions behind the web Studio, against disposable projects."""

import json
import os
import shutil
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from praxic.web_modules import request

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def project(root):
    return SimpleNamespace(root=Path(root).resolve(), python=Path(sys.executable), lock=threading.Lock())


@pytest.fixture
def starter(tmp_path, clean_env):
    root = tmp_path / "study"
    root.mkdir()
    proj = project(root)
    opened = request(proj, "modules-create", {"path": "modules/scale"})
    return proj, opened


@pytest.fixture
def decay(tmp_path, clean_env):
    root = shutil.copytree(EXAMPLES / "contributions/decay", tmp_path / "decay-lab")
    return project(root)


def test_create_edit_validate_and_save_manifest(starter):
    proj, opened = starter
    root = proj.root / "modules/scale"
    assert opened["path"] == "modules/scale"
    assert (root / "main.py").is_file()
    names = [(e["section"], e["name"]) for e in opened["module"]["entries"]]
    assert ("settings", "factor") in names and ("metrics", "total") in names
    factor = next(e for e in opened["module"]["entries"] if e["name"] == "factor")
    assert factor["flag"] == "--factor" and factor["rule"] == "Default 2.0"

    draft = json.loads(json.dumps(opened["manifest"]))
    draft["settings"]["factor"]["description"] = "Scale applied to each value."
    checked = request(proj, "modules-validate", {"path": "modules/scale", "manifest": draft})
    assert checked["dirty"] is True
    assert "Scale applied" not in (root / "module.json").read_text()

    broken = json.loads(json.dumps(draft))
    broken["settings"]["factor"]["type"] = "complex"
    with pytest.raises(ValueError):
        request(proj, "modules-validate", {"path": "modules/scale", "manifest": broken})
    with pytest.raises(ValueError):
        request(proj, "modules-save", {"path": "modules/scale", "manifest": broken, "sha": opened["sha"]})

    saved = request(proj, "modules-save", {"path": "modules/scale/module.json", "manifest": draft,
                                           "sha": opened["sha"]})
    assert saved["sha"] != opened["sha"]
    assert "Scale applied" in (root / "module.json").read_text()
    # A browser holding the older revision cannot overwrite the newer file.
    draft["version"] = "0.2.0"
    with pytest.raises(ValueError, match="changed on disk"):
        request(proj, "modules-save", {"path": "modules/scale", "manifest": draft, "sha": opened["sha"]})
    assert json.loads((root / "module.json").read_text())["version"] == "0.1.0"
    assert request(proj, "modules-validate", {"path": "modules/scale"})["dirty"] is False


def test_create_refuses_existing_folder(starter):
    proj, _ = starter
    with pytest.raises(ValueError, match="already exists"):
        request(proj, "modules-create", {"path": "modules/scale"})


def test_paths_stay_inside_the_project(starter, tmp_path):
    proj, _ = starter
    outside = tmp_path / "outside"
    shutil.copytree(proj.root / "modules/scale", outside)
    (proj.root / "link").symlink_to(outside, target_is_directory=True)
    for path in ("../outside", str(outside), "link", "modules/../../outside", ""):
        with pytest.raises(ValueError):
            request(proj, "modules-open", {"path": path})
    with pytest.raises(ValueError):
        request(proj, "modules-create", {"path": "../escape"})
    assert not (tmp_path / "escape").exists()
    with pytest.raises(ValueError, match="Unknown"):
        request(proj, "modules-delete", {})
    with pytest.raises(ValueError, match="Unknown"):
        request(proj, "state", {})


def test_source_check_and_save(starter):
    proj, _ = starter
    body = {"path": "modules/scale", "name": "csvio.py"}
    opened = request(proj, "modules-source", body)
    assert opened["python"] and "def read_column" in opened["text"]
    for name in ("module.json", "example.csv", "../study/x.py"):
        with pytest.raises(ValueError):
            request(proj, "modules-source", {"path": "modules/scale", "name": name})

    bad = opened["text"] + "\ndef broken(:\n"
    check = request(proj, "modules-source-check", {"name": "csvio.py", "text": bad})
    assert check["ok"] is False and check["line"] == bad.count("\n")
    with pytest.raises(ValueError, match="syntax"):
        request(proj, "modules-source-save", {**body, "text": bad, "sha": opened["sha"]})

    good = "# Reads one numeric column.\n" + opened["text"]
    assert request(proj, "modules-source-check", {"name": "csvio.py", "text": good}) == {"ok": True}
    saved = request(proj, "modules-source-save", {**body, "text": good, "sha": opened["sha"]})
    assert (proj.root / "modules/scale/csvio.py").read_text() == good
    assert saved["sha"] != opened["sha"]
    with pytest.raises(ValueError, match="changed on disk"):
        request(proj, "modules-source-save", {**body, "text": good + "#\n", "sha": opened["sha"]})


def test_pack_preview_and_archive(starter):
    proj, opened = starter
    body = {"path": "modules/scale", "manifest_sha256": opened["module"]["manifest_sha256"]}
    preview = request(proj, "modules-pack-preview", body)
    assert preview["out"] == "modules/scale-0.1.0.praxic.zip"
    assert sorted(f["path"] for f in preview["files"]) == ["csvio.py", "main.py", "module.json"]
    for out in ("../scale.praxic.zip", "modules/scale.zip", "missing/scale.praxic.zip"):
        with pytest.raises(ValueError):
            request(proj, "modules-pack", {**body, "out": out, "files": preview["files"]})
    stale = [dict(item, size=item["size"] + 1) for item in preview["files"]]
    with pytest.raises(ValueError, match="changed"):
        request(proj, "modules-pack", {**body, "out": preview["out"], "files": stale})
    receipt = request(proj, "modules-pack", {**body, "out": preview["out"], "files": preview["files"]})
    assert receipt["archive"] == preview["out"] and len(receipt["sha256"]) == 64
    with pytest.raises(ValueError, match="already exists"):
        request(proj, "modules-pack", {**body, "out": preview["out"], "files": preview["files"]})
    with pytest.raises(ValueError, match="changed on disk"):
        request(proj, "modules-pack-preview", {**body, "manifest_sha256": "0" * 64})


def test_review_run_and_save_reference_checks(decay):
    module = request(decay, "modules-open", {"path": "modules/decay"})
    body = {"path": "modules/decay", "suite": "checks/suite.json",
            "manifest_sha256": module["module"]["manifest_sha256"]}
    reviewed = request(decay, "modules-suite", body)
    preview = reviewed["preview"]
    assert preview["status"] == "valid" and len(preview["cases"]) == 2
    assert reviewed["command"].startswith("praxic conformance run ")
    for suite in ("../suite.json", "rates.json", "modules/decay/module.json"):
        with pytest.raises(ValueError):
            request(decay, "modules-suite", {**body, "suite": suite})
    with pytest.raises(ValueError, match="changed since"):
        request(decay, "modules-run-checks", {**body, "validation": "0" * 64, "timeout": 60})
    with pytest.raises(ValueError, match="time limit"):
        request(decay, "modules-run-checks", {**body, "validation": preview["validation_sha256"], "timeout": 0})

    result = request(decay, "modules-run-checks", {**body, "validation": preview["validation_sha256"],
                                                   "timeout": 120})
    assert result["status"] == "passed", result
    assert [c["status"] for c in result["cases"]] == ["passed", "passed"]
    saved = request(decay, "modules-save-report", {"report": result, "out": "checks/report.json"})
    assert json.loads((decay.root / saved["out"]).read_text())["status"] == "passed"
    with pytest.raises(ValueError, match="already exists"):
        request(decay, "modules-save-report", {"report": result, "out": "checks/report.json"})


def test_suite_for_another_module_is_refused(decay):
    request(decay, "modules-create", {"path": "other"})
    with pytest.raises(ValueError, match="different module"):
        request(decay, "modules-suite", {"path": "other", "suite": "checks/suite.json"})


def test_busy_project_refuses_writes(starter):
    proj, opened = starter
    with proj.lock:
        with pytest.raises(ValueError, match="in progress"):
            request(proj, "modules-save", {"path": "modules/scale", "manifest": opened["manifest"],
                                           "sha": opened["sha"]})
        assert request(proj, "modules-open", {"path": "modules/scale"})["sha"] == opened["sha"]
