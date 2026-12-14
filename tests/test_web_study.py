"""Study contracts shared by the browser and the CLI."""
import json
import os
from pathlib import Path
import shutil
import threading

import pytest

from praxic import Cache, cite_result, run_workflow
from praxic.web_studio import Project


@pytest.fixture
def study(tmp_path):
    project = Project(tmp_path, view="study")

    def send(action, **data):
        return project.request("study-" + action, data)

    return send


def test_append_and_check_linked_evidence(study, tmp_path):
    assert study("open")["book"] is None
    state = study("create", title="Measurements")
    question = study("append", digest=state["digest"], id="q", kind="question", text="What changed?")
    (tmp_path / "input.txt").write_text("1")
    file = study("attach", file="input.txt", kind="dataset")
    observation = dict(id="o", kind="observation", text="One", supports=["q"], files=[file])
    with pytest.raises(ValueError, match="changed"):
        study("append", digest=state["digest"], **observation)
    updated = study("append", digest=question["digest"], **observation)
    assert updated["book"]["entries"][0]["incoming"]["supports"] == ["o"]
    result = study("append", digest=updated["digest"], id="c", kind="claim", text="Single", depends_on=["o"])
    (tmp_path / "input.txt").write_text("2")
    with pytest.raises(ValueError, match="attached file changed"):
        study("append", digest=result["digest"], **{**observation, "id": "second"})
    assert study("open") == result
    checked = study("check", digest=result["digest"])
    assert [entry["status"] for entry in checked["entries"]] == ["current", "stale", "stale"]
    assert checked["entries"][2]["stale_dependencies"] == ["o"]


def test_reviewed_pack_restore_and_merge(study, tmp_path):
    (tmp_path / "x").write_text("x")
    state = study("create", title="Study")
    file = study("attach", file="x", kind="code")
    state = study("append", digest=state["digest"], id="x", kind="question", text="Why?", files=[file])
    data = {"digest": state["digest"]}
    preview = study("pack", **data)
    assert not preview["summary"]["files"][0]["included"]
    with pytest.raises(ValueError, match="Preview"):
        study("pack", **data, destination="out.pack", include=["x"], preview=preview["preview"])
    preview = study("pack", **data, include=["x"])
    study("pack", **data, destination="out.pack", include=["x"], preview=preview["preview"])
    restore = study("restore", source="out.pack")
    with pytest.raises(ValueError, match="Preview"):
        study("restore", source="out.pack", destination="bad", preview="wrong")
    assert not (tmp_path / "bad").exists()
    restored = study("restore", source="out.pack", destination="in", preview=restore["preview"])
    assert restored["path"] == "in/study.json"
    assert (tmp_path / "in/x").read_text() == "x"
    merge = {**data, "source": restored["path"]}
    initial = study("merge", **merge)
    study("append", path=restored["path"], digest=restored["digest"], id="other", kind="claim", text="Anywhere.")
    with pytest.raises(ValueError, match="Preview"):
        study("merge", **merge, destination="merged.json", preview=initial["preview"])
    preview = study("merge", **merge)
    merged = study("merge", **merge, destination="merged.json", preview=preview["preview"])
    assert len(merged["book"]["entries"]) == 2


def test_no_escape(study, tmp_path):
    (tmp_path / "alias").symlink_to(tmp_path.parent)
    for name in ("../file", "/file", "alias/file", "."):
        with pytest.raises(ValueError, match="project"):
            study("create", title="Unsafe", path=name)
    study("create", title="Study")
    with pytest.raises(OSError):
        study("attach", file="alias/file", kind="other")


def test_verify_saved_citation(study, tmp_path):
    folder = shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "signal")
    run_workflow(folder, cache=Cache(tmp_path / "cache"), out=tmp_path / "run")
    citation = cite_result(tmp_path / "run", branch=0, output="rmse")
    (tmp_path / "cite.json").write_text(json.dumps(citation))
    assert study("citation", report="run/report.json", citation="cite.json")["status"] == "verified"


@pytest.mark.skipif(not os.environ.get("PRAXIC_TEST_BROWSER"), reason="requires Playwright and Chromium")
def test_browser_study_sharing(tmp_path):
    from playwright.sync_api import expect, sync_playwright
    from praxic.web_studio import server

    (tmp_path / "data.csv").write_text("x\n1\n")
    with server(Project(tmp_path, view="study")) as httpd, sync_playwright() as pw:
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,))
        thread.start()
        try:
            browser = pw.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
            page = browser.new_page()
            page.goto(f"http://{httpd.host}/#{httpd.token}")
            page.fill("#newStudyTitle", "Observations")
            page.click("#createStudy")
            page.click("#addNote")
            page.fill("#noteId", "sample")
            page.select_option("#noteKind", "observation")
            page.fill("#studyText", "First sample")
            page.select_option("#attachmentKind", "dataset")
            page.fill("#attachmentPath", "data.csv")
            page.click("#attachFile")
            expect(page.locator("#noteFiles")).to_contain_text("data.csv")
            page.click("#publishNote")
            page.click("#checkStudy")
            expect(page.locator("#notice")).to_contain_text("Evidence is current.")
            page.click("#packStudy")
            page.check("#packFiles input")
            expect(page.locator("#commitShare")).to_be_disabled()
            page.click("#previewShare")
            page.click("#commitShare")
            expect(page.locator("#notice")).to_contain_text("Archive saved to notes.pack")
            page.click("#restoreStudy")
            page.click("#previewShare")
            page.click("#commitShare")
            expect(page.locator("#studyPath")).to_have_value("restored/study.json")
            assert (tmp_path / "restored/data.csv").read_bytes() == (tmp_path / "data.csv").read_bytes()
            browser.close()
        finally:
            httpd.shutdown()
            thread.join()
