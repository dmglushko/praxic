"""Browser settings actions on disposable project and machine files."""

import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from praxic.config import read_config
from praxic.web_settings import request


@pytest.fixture
def project(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    root = tmp_path / "study"
    root.mkdir()
    return SimpleNamespace(root=root, python=Path("/nonexistent/python"), lock=threading.Lock())


def call(project, action, **body):
    return request(project, action, body)


def test_state_and_view_resolve_draft_without_writing(project, tmp_path):
    state = call(project, "settings-state")
    assert state["paths"]["project"] == str(project.root / "praxic.json")
    assert state["paths"]["machine"] == str(tmp_path / "xdg" / "praxic" / "config.json")
    assert state["exists"] == {"project": False, "machine": False}
    assert state["values"] == {"project": {}, "machine": {}}
    assert state["relative"] == {"project": "praxic.json", "machine": None}
    assert state["fields"]["execution.lazy"]["choices"] == [["true", "On"], ["false", "Off"]]
    assert {page["id"] for page in state["pages"]} >= {"setup", "effective", "diagnostics", "review"}

    view = call(project, "settings-view", scope="project",
                values={"profile": "research", "execution.cores": "8", "execution.repeats": "zero"})
    assert view["errors"] == {"execution.repeats": view["fields"]["execution.repeats"]["error"]}
    assert view["fields"]["execution.cores"] | {"error": None} == view["fields"]["execution.cores"]
    assert view["fields"]["execution.cores"]["effective"] == "8"
    assert view["fields"]["execution.cores"]["source"] == "project"
    assert view["fields"]["execution.cores"]["inherited"] == "Script default"
    assert view["fields"]["cache.verify_hashes"]["source"] == "profile:research"
    rows = {row["key"]: row for row in view["effective"]}
    assert rows["execution.cores"]["local"] and not rows["cache.mode"]["local"]
    assert not (project.root / "praxic.json").exists()

    with pytest.raises(ValueError, match="machine configuration"):
        call(project, "settings-view", scope="project", values={"machine.max_cores": "2"})
    with pytest.raises(ValueError, match="Unknown"):
        call(project, "settings-view", scope="project", values={"nope": "1"})
    with pytest.raises(ValueError, match="Unknown settings action"):
        call(project, "settings-delete")


def test_save_is_scoped_revisioned_and_machine_limits_apply(project, tmp_path):
    saved = call(project, "settings-save", scope="project", expected=None,
                 values={"execution.cores": "8", "preset": "signal-processing"})
    data, revision = read_config(project.root / "praxic.json", scope="project")
    assert data["execution"] == {"cores": 8} and saved["state"]["revisions"]["project"] == revision
    assert saved["state"]["values"]["project"] == {"execution.cores": "8", "preset": "signal-processing"}

    with pytest.raises(ValueError, match="changed on disk"):
        call(project, "settings-save", scope="project", expected=None, values={})
    with pytest.raises(ValueError, match="highlighted"):
        call(project, "settings-save", scope="project", expected=revision, values={"execution.cores": "-1"})

    call(project, "settings-save", scope="machine", expected=None,
         values={"machine.max_cores": "4", "machine.gpu_ids": "0, 1"})
    machine, _ = read_config(tmp_path / "xdg" / "praxic" / "config.json", scope="machine")
    assert machine["machine"] == {"max_cores": 4, "gpu_ids": ["0", "1"]}

    view = call(project, "settings-view", scope="project", values={"execution.cores": "8"})
    cores = view["fields"]["execution.cores"]
    assert cores["effective"] == "4" and cores["source"] == "machine.max_cores"
    assert cores["hint"] == "Limited to 4 by Local CPU ceiling."
    assert {r["key"]: r for r in view["effective"]}["execution.cores"]["requested"] == "8"


def test_export_writes_portable_file_inside_project(project):
    call(project, "settings-save", scope="machine", expected=None,
         values={"machine.max_cores": "2", "execution.repeats": "5"})
    result = call(project, "settings-export", scope="project", path="./shared.json",
                  values={"execution.cores": "8"})
    assert result["path"] == "shared.json"
    data = json.loads((project.root / "shared.json").read_text())
    assert data["execution"] == {"cores": 8, "repeats": 5} and "machine" not in data
    for path, message in (("shared.json", "already exists"), ("../outside.json", "inside the project"),
                          ("praxic.json", "active configuration"), ("missing/x.json", "Folder not found")):
        with pytest.raises(ValueError, match=message):
            call(project, "settings-export", scope="project", path=path, values={})


def test_import_previews_and_saves_only_unchanged_revisions(project):
    call(project, "settings-save", scope="machine", expected=None, values={"machine.max_cores": "4"})
    current = call(project, "settings-save", scope="project", expected=None,
                   values={"execution.cores": "2"})["state"]
    (project.root / "shared.json").write_text(json.dumps(
        {"format": "praxic-config", "version": 1, "scope": "project", "execution": {"cores": 8, "repeats": 3}}))

    with pytest.raises(ValueError, match="different file"):
        call(project, "settings-import", path="praxic.json", revisions=current["revisions"])
    with pytest.raises(ValueError, match="changed"):
        call(project, "settings-import", path="shared.json", revisions={"project": None, "machine": None})

    preview = call(project, "settings-import", path="shared.json", revisions=current["revisions"])
    assert preview["values"] == {"execution.cores": "8", "execution.repeats": "3"}
    rows = {row["key"]: row for row in preview["rows"]}
    assert rows["execution.cores"]["limited"] and rows["execution.cores"]["after"] == "4"
    assert rows["execution.cores"]["declared"] == ["2", "8"]
    assert rows["execution.repeats"]["declared"] == ["Inherit", "3"]
    assert preview["declared"] == 2 and preview["changed"] == 2

    # A concurrent change to either file invalidates the imported draft.
    call(project, "settings-save", scope="machine", expected=current["revisions"]["machine"],
         values={"machine.max_cores": "6"})
    with pytest.raises(ValueError, match="Machine settings changed"):
        call(project, "settings-save", scope="project", expected=current["revisions"]["project"],
             values=preview["values"], imported=preview["revisions"])

    state = call(project, "settings-state")
    preview = call(project, "settings-import", path="shared.json", revisions=state["revisions"])
    call(project, "settings-save", scope="project", expected=state["revisions"]["project"],
         values=preview["values"], imported=preview["revisions"])
    assert read_config(project.root / "praxic.json", scope="project")[0]["execution"] == {"cores": 8, "repeats": 3}


def test_starters_and_review_stay_inside_project(project):
    created = call(project, "settings-create", kind="project", name="demo",
                   preset="signal-processing", profile="research")
    assert created["path"] == "demo" and "workflow.json" in created["files"]
    config, _ = read_config(project.root / "demo" / "praxic.json", scope="project")
    assert config["preset"] == "signal-processing" and config["profile"] == "research"

    sample = call(project, "settings-create", kind="sample", name="example", preset="generic", profile="quick")
    assert (project.root / "example" / "observations.csv").is_file()
    review = call(project, "settings-review", **sample["review"])
    assert review["path"] == "example/review.html" and (project.root / "example/review.html").is_file()
    assert review["cases"] >= 1

    for body, message in (
        ({"kind": "sample", "name": "example", "preset": "generic"}, "already exists"),
        ({"kind": "sample", "name": "../escape", "preset": "generic"}, "inside the project"),
        ({"kind": "project", "name": "x", "preset": "generic", "profile": "nope"}, "profile"),
        ({"kind": "sample", "name": "y", "preset": "nope"}, "preset"),
    ):
        with pytest.raises(ValueError, match=message):
            call(project, "settings-create", **body)
    (project.root / "link").symlink_to(project.root / "example" / "observations.csv")
    with pytest.raises(ValueError, match="not found"):
        call(project, "settings-review", source="link", protocol="example/review.json", out="again.html")
    with pytest.raises(ValueError, match="html"):
        call(project, "settings-review", **{**sample["review"], "out": "example/review.txt"})


def test_diagnostics_fall_back_when_project_python_is_missing(project):
    result = call(project, "settings-diagnostics")
    assert result["runtime"] == "Studio" and "could not run" in result["note"]
    assert {"cpu", "memory", "gpus", "packages", "tools"} <= set(result["report"])


def test_environment_selection_must_stay_inside_project(project, monkeypatch, tmp_path):
    monkeypatch.setenv("PRAXIC_CONFIG", str(tmp_path / "elsewhere.json"))
    with pytest.raises(ValueError, match="outside this project"):
        call(project, "settings-state")
    monkeypatch.setenv("PRAXIC_CONFIG", "conf/settings.json")
    (project.root / "conf").mkdir()
    assert call(project, "settings-state")["relative"]["project"] == "conf/settings.json"
    monkeypatch.setenv("PRAXIC_CORES", "3")
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    state = call(project, "settings-state")
    assert any("PRAXIC_NO_CONFIG" in note for note in state["notes"])
    view = call(project, "settings-view", scope="project", values={"execution.cores": "8"})
    assert view["fields"]["execution.cores"]["source"] == "environment"


def test_lock_blocks_concurrent_writes(project):
    project.lock.acquire()
    try:
        with pytest.raises(ValueError, match="in progress"):
            call(project, "settings-save", scope="project", expected=None, values={})
        assert call(project, "settings-state")["exists"]["project"] is False
    finally:
        project.lock.release()


def test_script_avoids_inline_styles_blocked_by_csp():
    script = (Path(__file__).resolve().parents[1] / "src/praxic/web/settings.js").read_text()
    assert "async function settingsView()" in script
    assert 'style="' not in script and "<style" not in script
