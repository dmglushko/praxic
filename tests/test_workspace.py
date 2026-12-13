import argparse
import json
import os
from pathlib import Path

import pytest

from praxic import scan_workspace, workspace, workspace_cli
from praxic.cli import main


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


STUDY = {"format_version": 1, "title": "Observations", "entries": []}
JOB = {"id": "test", "script": "danger.py"}


def test_examples():
    result = scan_workspace(Path(__file__).parents[1] / "examples")
    assert not result["truncated"] and not result["diagnostics"]
    items = {i["path"]: i for i in result["items"]}
    assert items["modules/workflow.json"]["summary"]["nodes"] == 2
    assert items["modules/score/module.json"]["title"] == "score"
    assert items["modules/workflow-review.json"]["kind"] == "review-protocol"
    assert items["checks.json"]["summary"] == {"checks": 4}
    assert items["queue-workflows.json"]["summary"] == {"jobs": 2}
    assert items["contributions/decay/checks/suite.json"]["summary"] == {"cases": 2}
    assert items["contributions/decay/preset.json"]["summary"]["metrics"] == 3
    assert "contributions/decay/rates.json" not in items


def test_custom_documents_passive(tmp_path):
    docs = {
        "config": {"format": "praxic-config", "version": 1, "scope": "project",
                   "execution": {"cores": 4, "lazy": True}},
        "workflow": {"praxic_workflow": 1, "nodes": {"step": {"module": "missing"}}},
        "module": {"praxic_module": 1, "name": "step", "entry": "danger.py"},
        "module-lock": {"praxic_module_lock": 1, "modules": [{}]},
        "study": STUDY,
        "queue-plan": {"version": 1, "jobs": [JOB]},
        "queue-status": {"version": 1, "jobs": [{**JOB, "state": "running"}], "events": [],
                         "fingerprint": "a" * 64, "state": "running"},
        "run": {"saved_run": True, "format_version": 2, "branch_count": 1000,
                "branches": [{"error": "SECRET"}, {"error": None}]},
        "citation": {"praxic_citation": 1, "output": ["SECRET"], "choices": {}},
        "impact-snapshot": {"praxic_impact_snapshot": 1, "nodes": {"a": {}}},
        "table-provenance": {"format": "praxic-table-provenance", "version": 1,
                             "table": {"columns": ["SECRET"]}, "rows": [{}]},
        "figure-provenance": {"format": "praxic-figure-provenance", "version": 1,
                              "figure": {"series": [{}], "title": "Trial"}, "points": [{}, {}]},
        "verification-evidence": {"format": "praxic-verification-evidence", "version": 1, "checks": []},
        "verification-protocol": {"format": "praxic-verification-protocol", "version": 1, "checks": [{}]},
        "review-protocol": {"format": "praxic-review-protocol", "version": 1, "cases": [{}]},
        "preset": {"format": "praxic-preset", "version": 1, "title": "Test", "metrics": {}},
        "conformance": {"praxic_conformance": 1, "module": "missing", "cases": [{}]},
    }
    for n, data in enumerate(docs.values()):
        write(tmp_path / "nested" / f"custom-{n}.JSON", data)
    (tmp_path / "nested/danger.py").write_text("raise AssertionError('unexpected execution')")
    before = sorted(tmp_path.rglob("*"))
    result = scan_workspace(tmp_path)
    assert sorted(tmp_path.rglob("*")) == before
    assert result == scan_workspace(tmp_path)
    assert "SECRET" not in json.dumps(result, allow_nan=False)
    assert result["scanned"] == len(docs) and not result["diagnostics"]
    items = {i["kind"]: i for i in result["items"]}
    assert set(items) == set(docs) == set(workspace.KINDS)
    assert items["run"]["summary"] == {"branches": 2, "errors": 1}
    assert items["config"]["summary"] == {"settings": 2}
    assert items["study"]["title"] == "Observations"
    assert items["figure-provenance"]["title"] == "Trial"
    assert items["figure-provenance"]["summary"] == {"points": 2, "series": 1}
    assert [i["path"] for i in result["items"]] == sorted(f"nested/custom-{n}.JSON" for n in range(len(docs)))


def test_skip_files_and_directories(tmp_path):
    root = tmp_path / "root"
    source = write(tmp_path / "outside/file.json", STUDY)
    for folder in (".git", "venv", "build", "dist", "cache", "objects",
                   "__pycache__", "node_modules", "vendor", ".hidden"):
        write(root / folder / "test.json", STUDY)
    write(root / "custom/.lock_mode", {})
    write(root / "custom/requests/test.json", STUDY)
    write(root / ".hidden.json", STUDY)
    (root / "link.json").symlink_to(source)
    (root / "dir").symlink_to(source.parent)
    (root / "hard.json").hardlink_to(source)
    os.mkfifo(root / "pipe.json")
    result = scan_workspace(root)
    assert result["scanned"] == 0
    skipped = {item["path"] for item in result["skipped"]}
    assert {"build", "dist", "cache", "objects", "dir", "hard.json", "link.json", "pipe.json"} <= skipped
    assert result["skipped_count"] == len(skipped)
    with pytest.raises(ValueError, match="directory"):
        scan_workspace(source)
    with pytest.raises(ValueError, match="does not exist"):
        scan_workspace(root / "missing")


def test_explicit_alias_resolves_but_nested_links_are_never_followed(tmp_path):
    study = write(tmp_path / "lab/data/study.json", STUDY)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / "lab")
    (tmp_path / "lab/loop").symlink_to(tmp_path)
    assert scan_workspace(alias) == scan_workspace(tmp_path / "lab")
    assert scan_workspace(alias / "data")["items"][0]["path"] == study.name
    assert scan_workspace(alias)["skipped"] == [{"path": "loop", "reason": "Symbolic link"}]


def test_common_lab_names_and_queue_attempt_titles(tmp_path):
    for name in ("env", "artifacts", "target"):
        write(tmp_path / name / "notes.json", STUDY)
    write(tmp_path / "environment/pyvenv.cfg", {})
    write(tmp_path / "environment/notes.json", STUDY)
    report = {"saved_run": True, "format_version": 2, "branches": [{"error": None}]}
    write(tmp_path / "trial/jobs/evaluate/2/run/report.json", report)
    result = scan_workspace(tmp_path)
    assert [item["title"] for item in result["items"]] == ["Observations"] * 3 + ["evaluate · attempt 2"]


def test_unrelated_data_names_have_their_own_bound(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    folder.mkdir()
    for i in range(10):
        (folder / f"{i}.tif").touch()
    write(tmp_path / "projects/notes.json", STUDY)
    monkeypatch.setattr(workspace, "_TOTAL_ENTRIES", 4)
    result = scan_workspace(tmp_path, max_files=4)
    assert len(result["items"]) == 1 and not result["truncated"]
    monkeypatch.setattr(workspace, "_DIRECTORY_NAMES", 6)
    result = scan_workspace(tmp_path, max_files=4)
    assert result["truncated"] and len(result["items"]) == 1
    assert result["diagnostics"][0]["code"] == "directory_names"
    monkeypatch.setattr(workspace, "_TOTAL_NAMES", 4)
    assert scan_workspace(tmp_path, max_files=4)["diagnostics"][0]["code"] == "total_names"


def test_unknown_or_malformed(tmp_path):
    for name, value in {
        "workflow": {}, "study": {**STUDY, "entries": [{"kind": "other"}]},
        "report": {"branches": []}, "queue": {"version": 1, "jobs": [{"id": "a"}]},
        "status": {"version": 1, "jobs": [JOB], "state": "ok"},
        "praxic": {"format": "praxic-config", "scope": "machine", "version": 1},
        "other": {"format": []}, "array": [],
    }.items():
        write(tmp_path / f"{name}.json", value)
    write(tmp_path / "bad.json", {"praxic_workflow": True, "nodes": {}})
    write(tmp_path / "mixed.json", {"praxic_workflow": 1, "praxic_module": 1})
    write(tmp_path / "wrong.json", {"saved_run": True, "format_version": 2, "branches": [1]})
    for n, raw in enumerate((b"SECRET{", b"\xff", b'{"x":0,"x":1}', b"NaN", b"1e500", b"[" * 5000)):
        (tmp_path / f"{n}.json").write_bytes(raw)
    result = scan_workspace(tmp_path)
    assert result["items"] == []
    assert len(result["diagnostics"]) == 9
    assert "SECRET" not in json.dumps(result)


def test_text_and_cli(tmp_path, capsys):
    write(tmp_path / "notes.json", {**STUDY, "title": "bad\x1b[2J\nSECRET"})
    write(tmp_path / "long.json", {**STUDY, "title": "x" * 2000})
    write(tmp_path / "bad\nname.json", STUDY)
    write(tmp_path / "plan.json", {"version": 1, "jobs": [JOB]})
    parser = argparse.ArgumentParser()
    workspace_cli.register(parser.add_subparsers())
    args = ["workspace", "list", str(tmp_path), "--kind", "study"]
    assert workspace_cli.dispatch(parser.parse_args(args + ["--json"])) == 0
    result = json.loads(capsys.readouterr().out)
    assert [i["title"] for i in result["items"]] == ["x" * 96, "notes"]
    assert result["diagnostics"][0]["code"] == "unsafe_name"
    assert workspace_cli.dispatch(parser.parse_args(args)) == 0
    out = capsys.readouterr().out
    assert "notes.json" in out and "unsafe_name" in out
    assert "SECRET" not in out and "plan.json" not in out


def test_depth_files_and_bytes(tmp_path, monkeypatch):
    write(tmp_path / "a.json", {})
    write(tmp_path / "b.json", STUDY)
    write(tmp_path / "sub/c.json", STUDY)
    result = scan_workspace(tmp_path, max_depth=0, max_files=2)
    assert result["truncated"] and result["diagnostics"][0]["code"] == "max_depth"
    result = scan_workspace(tmp_path, max_files=1)
    assert result["truncated"] and not result["items"]
    assert result["diagnostics"][0]["code"] == "max_files"
    monkeypatch.setattr(workspace, "_TOTAL_BYTES", 3)
    result = scan_workspace(tmp_path)
    assert result["truncated"] and result["diagnostics"][0]["code"] == "total_bytes"


def test_oversize_and_wide(tmp_path, monkeypatch):
    with (tmp_path / "report.json").open("wb") as stream:
        stream.truncate(1 << 30)
    write(tmp_path / "valid.json", STUDY)
    result = scan_workspace(tmp_path)
    assert result["truncated"] and result["diagnostics"][0]["code"] == "file_bytes"
    assert result["items"][0]["kind"] == "study"
    for n in range(5):
        (tmp_path / str(n)).mkdir()
    monkeypatch.setattr(workspace, "_DIRECTORY_ENTRIES", 4)
    result = scan_workspace(tmp_path)
    assert result["truncated"] and result["scanned"] == 0
    assert result["diagnostics"][0]["code"] == "directory_entries"
    monkeypatch.setattr(workspace, "_TOTAL_ENTRIES", 2)
    assert scan_workspace(tmp_path, max_files=2)["diagnostics"][0]["code"] == "total_entries"


@pytest.mark.parametrize("opts", [{"max_files": True}, {"max_files": 0}, {"max_depth": -1}, {"max_depth": 33}])
def test_bad_limit(tmp_path, opts):
    with pytest.raises(ValueError):
        scan_workspace(tmp_path, **opts)


def test_replaced_file_cannot_redirect_open(tmp_path, monkeypatch):
    root = tmp_path / "root"
    source = write(tmp_path / "outside.json", STUDY)
    target = write(root / "notes.json", {})
    original = os.open

    def replace(name, flags, **kwargs):
        if name == "notes.json":
            target.unlink()
            target.symlink_to(source)
        return original(name, flags, **kwargs)

    monkeypatch.setattr(os, "open", replace)
    result = scan_workspace(root)
    assert result["items"] == []
    assert result["diagnostics"][0]["code"] == "unreadable"


def test_warning_budget(tmp_path):
    for n in range(260):
        (tmp_path / f"{n}.json").touch()
    result = scan_workspace(tmp_path)
    assert result["truncated"] and len(result["diagnostics"]) == 256
    assert result["diagnostics_omitted"] == 4


def test_registered_cli_limits(tmp_path, capsys):
    write(tmp_path / "study.json", STUDY)
    write(tmp_path / "sub/notes.json", STUDY)
    args = ["workspace", "list", str(tmp_path), "--kind", "study", "--json"]
    assert main(args + ["--max-files", "3", "--max-depth", "0"]) == 0
    assert json.loads(capsys.readouterr().out) == scan_workspace(tmp_path, max_depth=0, max_files=3)
    assert main(args + ["--max-files", "0"]) == 2
    assert "max_files" in json.loads(capsys.readouterr().out)["error"]


@pytest.mark.parametrize("change", ["new_bytes", "linked", "symlink", "ancestor", "oversize", "fifo"])
def test_open_requires_scanned_file(tmp_path, change):
    path = write(tmp_path / "work" / "doc.json", STUDY)
    item, = scan_workspace(tmp_path)["items"]
    assert workspace.read_item(tmp_path, item) == path.read_bytes()
    if change == "new_bytes":
        # Identical summary and size, different bytes.
        write(path, {**STUDY, "title": "ObservatiOns"})
    elif change == "linked":
        (tmp_path / "alias").hardlink_to(path)
    elif change == "symlink":
        path.symlink_to(path.rename(tmp_path / "moved"))
    elif change == "ancestor":
        path.parent.symlink_to(path.parent.rename(tmp_path / "moved"), target_is_directory=True)
    elif change == "oversize":
        with path.open("wb") as stream:
            stream.truncate(1 << 30)
    else:
        path.unlink()
        os.mkfifo(path)
    with pytest.raises((ValueError, OSError)):
        workspace.read_item(tmp_path, item)


@pytest.mark.parametrize("relative", ["/abs/doc.json", "../notes.json", "sub/../notes.json", "./notes.json"])
def test_reopen_only_accepts_confined_paths(tmp_path, relative):
    write(tmp_path / "notes.json", STUDY)
    item, = scan_workspace(tmp_path)["items"]
    with pytest.raises(ValueError):
        workspace.read_item(tmp_path, {**item, "path": relative})
