"""Exercise the browser contract on a real loopback socket with a disposable project."""

import json
import os
import shutil
import threading
from http.client import HTTPConnection
from pathlib import Path

import pytest

from praxic.web_studio import Project, server


@pytest.fixture
def studio(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    root = shutil.copytree(Path(__file__).resolve().parents[1] / "examples/modules", tmp_path / "study")
    with server(Project(root)) as httpd:
        assert httpd.server_address[0] == "127.0.0.1"
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,))
        thread.start()

        def request(action, body=None, *, status=200, headers=None):
            auth = {"Origin": "http://" + httpd.host, "X-Praxic": httpd.token,
                    "Content-Type": "application/json"}
            auth.update(headers or {})
            conn = HTTPConnection(httpd.host, timeout=30)
            try:
                conn.request("POST", "/api/" + action, json.dumps(body or {}), auth)
                response = conn.getresponse()
                data = json.load(response)
                assert response.status == status, data
                return data
            finally:
                conn.close()

        try:
            yield root, httpd, request
        finally:
            httpd.shutdown()
            thread.join()


def test_session_and_static_files(studio):
    root, httpd, request = studio
    for headers in ({"Host": "other.invalid"}, {"Origin": "http://other.invalid"}, {"X-Praxic": ""}):
        request("state", status=403, headers=headers)
    assert request("state")["project"] == root.name
    for path, code in (("/", 200), ("/app.js", 200), ("/style.css", 200), ("/workflow.json", 404)):
        conn = HTTPConnection(httpd.host, timeout=5)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            assert response.status == code
            assert httpd.token.encode() not in response.read()
        finally:
            conn.close()


def test_review_without_workflow_only_reads_discovered_reports(studio):
    root, _, request = studio
    (root / "workflow.json").unlink()
    report = root / "results" / "baseline"
    report.mkdir(parents=True)
    (report / "report.csv").write_text("branch,res.error\n0,0.125\n")
    (root / "outside").symlink_to(report, target_is_directory=True)
    assert request("state")["reports"] == ["results/baseline"]
    assert request("report", {"name": "results/baseline"})["rows"] == [{"branch": "0", "res.error": "0.125"}]
    for name in ("outside", "../baseline", "results/../results/baseline"):
        request("report", {"name": name}, status=400)


def test_save_rejects_stale_editor_and_run(studio):
    root, _, request = studio
    original = request("state")
    workflow = original["workflow"]
    workflow["sweeps"]["window"] = [1, 3]
    saved = request("save", {"revision": original["revision"], "workflow": workflow})
    assert saved["revision"] != original["revision"]
    workflow["sweeps"]["window"] = [1]
    for action in ("save", "run"):
        request(action, {"revision": original["revision"], "workflow": workflow}, status=400)
    assert json.loads((root / "workflow.json").read_text())["sweeps"]["window"] == [1, 3]
    assert request("state")["reports"] == []


def test_plan_run_and_inspect_report(studio):
    root, _, request = studio
    body = {"revision": request("state")["revision"]}
    assert request("plan", body)["branches"] == 6
    assert request("state")["reports"] == []
    run = request("run", body)
    assert run["branches"] == 6
    assert (root / run["out"] / "report.json").is_file()
    assert run["out"] in request("state")["reports"]
    rows = request("report", {"name": run["out"]})["rows"]
    assert len(rows) == 6
    assert all(float(row["res.rmse"]) >= 0 for row in rows)


def test_render_prepares_six_tasks_without_submission(studio, monkeypatch):
    root, _, request = studio
    stub = root / "sbatch"
    stub.write_text("#!/bin/sh\ntouch submitted\nexit 99\n")
    stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(root) + os.pathsep + os.environ["PATH"])
    rendered = request("render", {"revision": request("state")["revision"], "cpus": "1", "gpus": "0",
                                   "mem": "2G", "time": "00:20:00", "max-concurrent": "2",
                                   "max-new-stage-executions": "2"})
    script = root / rendered["script"]
    assert rendered["tasks"] == 6
    assert "#SBATCH --array=0-5%2" in script.read_text()
    assert (script.parent / "manifest.json").is_file()
    assert not (root / "submitted").exists()


def test_saved_review_loads_together_and_refuses_publication_or_symlink(studio):
    root, _, request = studio
    folder = root / "results" / "baseline"
    folder.mkdir(parents=True)
    (folder / "branches.csv").write_text("branch,status\n1,ok\n")
    (folder / "cycles.csv").write_text("branch,cycle\n1,3\n")
    checks = folder / "checks.json"
    checks.write_text('{"checks":[{"status":"warn"}]}')
    body = {"name": "results/baseline"}
    data = request("report", body)
    assert data["rows"][0]["branch"] == data["cycles"][0]["branch"] == "1"
    assert data["checks"]["checks"][0]["status"] == "warn"
    marker = folder / ".review-publishing"
    marker.mkdir()
    request("report", body, status=400)
    marker.rmdir()
    checks.unlink()
    checks.symlink_to(root / "workflow.json")
    request("report", body, status=400)


@pytest.mark.skipif(not os.environ.get("PRAXIC_TEST_BROWSER"), reason="requires Playwright and Chromium")
def test_browser_workflow_and_review(studio):
    from playwright.sync_api import expect, sync_playwright

    root, httpd, _ = studio
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        try:
            page = browser.new_page()
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(f"http://{httpd.host}/#{httpd.token}")
            expect(page.locator("#graph path")).to_have_count(3)
            page.select_option("#port0", "inputs.clean")
            page.fill("#field0", "[1, 3]")
            page.click("#save")
            expect(page.locator("#notice")).to_contain_text("validated and saved")
            workflow = json.loads((root / "workflow.json").read_text())
            assert workflow["nodes"]["smooth"]["inputs"]["signal"] == "inputs.clean"
            page.click("#plan")
            expect(page.locator("#details")).to_contain_text('"branches": 4')
            page.click("dialog button")
            page.click("#run")
            expect(page.locator("#summary")).to_contain_text("4 of 4 branches", timeout=30000)
            page.fill("#search", "median")
            expect(page.locator("#summary")).to_contain_text("2 of 4 branches")
            page.locator("tbody tr").last.click()
            expect(page.locator("#inspector")).to_contain_text("median")
            page.click("#cluster")
            page.click("#render")
            expect(page.locator("#details")).to_contain_text('"tasks": 4')
        finally:
            browser.close()


@pytest.mark.skipif(not os.environ.get("PRAXIC_TEST_BROWSER"), reason="requires Playwright and Chromium")
def test_browser_settings_and_navigation(studio):
    from playwright.sync_api import expect, sync_playwright

    root, httpd, _ = studio
    httpd.project.options["view"] = "settings"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(f"http://{httpd.host}/#{httpd.token}")
            page.click('[data-page="execution"]')
            page.fill('[data-key="execution.cores"]', "2")
            page.click("#sxSave")
            expect(page.locator("#sxSave")).to_be_disabled()
            assert json.loads((root / "praxic.json").read_text())["execution"]["cores"] == 2
            page.click("#sxMachine")
            expect(page.locator("#sxMachine")).to_have_attribute("aria-pressed", "true")
            for tab, selector in (("workspace", "#wsList"), ("modules", "#mOpen"),
                                  ("queue", "#q-add"), ("study", "main h1"),
                                  ("experiment", "#graph"), ("settings", "#sxSave")):
                page.click("#" + tab)
                expect(page.locator(selector).first).to_be_visible()
            assert not errors
        finally:
            browser.close()
