"""Passive operator setup and compatibility with the actual jobs service."""

import hashlib
import json
from pathlib import Path

import pytest

from praxic import cli, job_server
from praxic.approvals import check_approval, prepare_approval
from praxic.starters import create_project


@pytest.fixture
def starter(tmp_path):
    project = tmp_path / "starter"
    create_project(project)
    (project / "experiment/unlisted.py").write_text("raise RuntimeError")
    (project / "notes.txt").write_text("private")
    return project


def prepare(source, **options):
    return prepare_approval(source, out=source.parent / "approved", name="demo",
                            include_inputs=True, **options)


def test_starter_is_passive_and_exact(starter, tmp_path):
    marker = tmp_path / "executed"
    with (starter / "experiment/experiment.py").open("a") as stream:
        stream.write(f"\nopen({str(marker)!r}, 'w').close()\n")
    result = prepare(starter)
    assert result["inputs"] == ["data.json"]
    manifest = Path(result["manifest"])
    assert manifest == tmp_path / "approved/jobs.json"
    assert manifest.parent.stat().st_mode & 0o077 == 0
    expected = {"workflow.json", "data.json", "experiment/module.json", "experiment/experiment.py"}
    graph = manifest.parent / "graph"
    assert {str(p.relative_to(graph)) for p in graph.rglob("*") if p.is_file()} == expected
    spec = json.loads(manifest.read_text())["jobs"]["demo"]
    assert {spec["workflow"]: spec["sha256"], **spec["files"]} == {
        f"graph/{name}": hashlib.sha256((starter / name).read_bytes()).hexdigest() for name in expected}
    assert check_approval(manifest)["jobs"] == result["jobs"]
    assert set(manifest.parent.iterdir()) == {manifest, graph}
    state = tmp_path / "state"
    state.mkdir()
    with job_server.open_jobs(manifest, state) as jobs:
        assert jobs.discover()["jobs"] == [
            dict(job="demo", kind="workflow", cores=1, timeout=60, max_new_stage_executions=0,
                 plans_left=1, runs_left=0)]
        assert jobs.request("plan_job", "demo", "one")["status"] == "planned"
        assert jobs.request("execute_job", "demo", "two")["status"] == "limit_reached"
    assert not marker.exists()


def test_cli_real_helpers_and_bounds(tmp_path, capsys):
    workflow = Path(__file__).resolve().parents[1] / "examples/modules/workflow.json"
    out = tmp_path / "demo"
    code = cli.main(["approval", "prepare", str(workflow), "--out", str(out), "--name", "signal",
                              "--include-inputs", "--cores", "2", "--timeout", "4.5", "--max-plans", "3",
                              "--max-runs", "1", "--max-new-stage-executions", "9"])
    assert code == 0
    assert "raw input" in capsys.readouterr().out
    assert (out / "graph/smooth/series.py").is_file()
    code = cli.main(["approval", "check", str(out / "jobs.json"), "--json"])
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert "sandbox" in result["trust"]
    assert result["jobs"] == [dict(job="signal", kind="workflow", file_count=8, cores=2, timeout=4.5,
                                   max_plans=3, max_runs=1, max_new_stage_executions=9)]


@pytest.mark.parametrize("bad", ["../outside", "/etc/passwd", "dir/../data.json", "./data.json", ".env",
                                 "secrets.txt", "credentials.json", "praxic.json", "private.key",
                                 "a\\b", "C:/file", "workflow.json", "experiment/experiment.py", None, []])
def test_untrusted_input_paths(starter, tmp_path, bad):
    workflow = starter / "workflow.json"
    doc = json.loads(workflow.read_text())
    doc["inputs"]["data"]["path"] = bad
    workflow.write_text(json.dumps(doc))
    (tmp_path / "outside").write_text("private")
    for path in (".env", "secrets.txt", "credentials.json", "private.key"):
        (starter / path).write_text("private")
    with pytest.raises(ValueError):
        prepare(starter)
    assert not (tmp_path / "approved").exists()


@pytest.mark.parametrize("member", ["workflow.json", "experiment", "data.json", "experiment/module.json",
                                    "experiment/experiment.py"])
def test_source_links(starter, member):
    path = starter / member
    real = path.rename(path.with_name("real"))
    path.symlink_to(real)
    with pytest.raises(ValueError):
        prepare(starter)


def test_input_consent_and_no_overwrite(starter, tmp_path):
    out = tmp_path / "approved"
    with pytest.raises(ValueError, match="include-inputs"):
        prepare_approval(starter, out=out, name="demo")
    assert not out.exists()
    out.symlink_to(tmp_path / "absent")
    with pytest.raises(FileExistsError):
        prepare(starter)
    out.unlink()
    out.mkdir()
    with pytest.raises(FileExistsError):
        prepare(starter)
    assert not list(out.iterdir())
    link = tmp_path / "link"
    link.symlink_to(out)
    with pytest.raises(ValueError):
        prepare_approval(starter, out=link / "new", name="demo", include_inputs=True)


@pytest.mark.parametrize("options", [dict(cores=True), dict(cores=0), dict(timeout=float("inf")), dict(timeout=0),
                                     dict(max_new_stage_executions=-1), dict(max_plans=2**31), dict(max_runs=1.5)])
def test_bad_limits_leave_no_copy(starter, tmp_path, options):
    with pytest.raises(ValueError):
        prepare(starter, **options)
    assert not (tmp_path / "approved").exists()


@pytest.mark.parametrize("change", ["missing", "extra", "modified", "link", "duplicate", "version", "field"])
def test_check_rejects_drift(starter, change):
    manifest = Path(prepare(starter)["manifest"])
    graph = manifest.parent / "graph"
    if change == "missing":
        (graph / "data.json").unlink()
    elif change == "extra":
        (graph / "shadow.py").touch()
    elif change == "modified":
        (graph / "experiment/experiment.py").write_text("pass")
    elif change == "link":
        (graph / "data.json").unlink()
        (graph / "data.json").symlink_to(starter / "data.json")
    elif change == "duplicate":
        manifest.write_text('{"version":1,' + manifest.read_text()[1:])
    else:
        doc = json.loads(manifest.read_text())
        if change == "version":
            doc["version"] = True
        else:
            doc["jobs"]["demo"]["unknown"] = True
        manifest.write_text(json.dumps(doc))
    with pytest.raises((ValueError, OSError)):
        check_approval(manifest)


def test_check_existing_script_without_import(tmp_path):
    script = tmp_path / "example.py"
    script.write_text("raise RuntimeError")
    spec = dict(script=script.name, sha256=hashlib.sha256(script.read_bytes()).hexdigest(), files={},
                cores=1, timeout=1, max_new_stage_executions=1, max_plans=1, max_runs=1)
    manifest = tmp_path / "jobs.json"
    manifest.write_text(json.dumps(dict(version=1, jobs=dict(example=spec))))
    assert check_approval(manifest)["jobs"][0]["kind"] == "script"
    script.write_text("pass")
    with pytest.raises(ValueError, match="digest"):
        check_approval(manifest)


def test_missing_source_data(starter, tmp_path):
    (starter / "data.json").unlink()
    with pytest.raises(FileNotFoundError):
        prepare(starter)
    assert not (tmp_path / "approved").exists()


def test_job_name_is_not_a_path(starter, tmp_path):
    out = tmp_path / "approved"
    with pytest.raises(ValueError, match="job"):
        prepare_approval(starter, name="../other", out=out, include_inputs=True)
    assert not out.exists()


def test_executable_entry_keeps_execute_permission(starter):
    module = starter / "experiment/module.json"
    doc = json.loads(module.read_text())
    doc.update(runtime="executable", entry="tool")
    module.write_text(json.dumps(doc))
    tool = module.parent / "tool"
    tool.write_text("#!/bin/sh\nexit 1\n")
    tool.chmod(0o700)
    out = Path(prepare(starter)["manifest"]).parent
    assert (out / "graph/experiment/tool").stat().st_mode & 0o100
    assert not (out / "graph/experiment/experiment.py").exists()


def test_other_writer_keeps_its_directory(starter, tmp_path, monkeypatch):
    from praxic import approvals

    destination = tmp_path / "approval"
    publish = approvals._publish

    def occupied(staged, output):
        output.mkdir()
        (output / "notes").write_text("other work")
        publish(staged, output)

    monkeypatch.setattr(approvals, "_publish", occupied)
    with pytest.raises(FileExistsError):
        prepare_approval(starter, out=destination, name="demo", include_inputs=True)
    assert (destination / "notes").read_text() == "other work"
    assert not (destination / "jobs.json").exists()


def test_preview_is_passive_and_pins_exact_inputs(starter, tmp_path, capsys):
    from praxic import preview_approval

    assert cli.main(["approval", "preview", str(starter), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == preview_approval(starter)
    assert report["inputs"] == ["data.json"]
    assert {f["role"] for f in report["files"]} == {"input", "manifest", "code", "workflow"}
    assert not (starter / ".praxic_cache").exists()
    target = tmp_path / "approved"
    args = ["approval", "prepare", str(starter), "--out", str(target), "--name", "study", "--include-inputs",
            "--expect-inventory", report["inventory_sha256"], "--json"]
    data = starter / "data.json"
    old = data.read_bytes()
    data.write_bytes(old + b"\n")
    assert cli.main(args) == 2
    assert "inventory changed" in json.loads(capsys.readouterr().out)["error"]
    assert not target.exists()
    data.write_bytes(old)
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["inventory_sha256"] == report["inventory_sha256"]
