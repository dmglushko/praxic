"""Graph templates reuse v1 declarations, validation, execution and report accounting."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import threading

import pytest

from praxic import web_composites as composites
from praxic.web_studio import Project, server
from praxic.workflow import plan_workflow, run_workflow


@pytest.fixture
def project(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "modules"
    return Project(shutil.copytree(example, tmp_path / "signal"))


@pytest.fixture
def workflow(project):
    return project.state()["workflow"]


def capture(project, workflow, **changes):
    spec = dict(workflow=workflow, names=["smooth", "score"], operation="Signal analysis", name="two-step",
                inputs={"raw": "inputs.signal"}, settings={"width": "smooth.window"},
                outputs={"estimate": "smooth.smoothed"}, metrics={"error": "score.rmse"})
    return project.request("composites-capture", {**spec, **changes})


def test_select_boundary_and_report_users(project, workflow):
    workflow["artifacts"]["also"] = "smooth.smoothed"
    info = project.request("composites-selection", {"workflow": workflow, "names": ["smooth"]})
    assert info["inputs"]["inputs.signal"]["targets"] == ["smooth.signal"]
    assert info["outputs"]["smooth.smoothed"]["consumers"] == ["score.estimate"]
    assert info["outputs"]["smooth.smoothed"]["results"] == ["smoothed", "also"]
    assert info["settings"]["smooth.window"]["value"] == {"sweep": "window"}
    assert info["sweeps"] == workflow["sweeps"]
    other = composites.selection(project, workflow, ["score"])
    assert other["inputs"]["smooth.smoothed"]["targets"] == ["score.estimate"]
    assert other["metrics"]["score.rmse"]["results"] == ["rmse"]
    assert not other["sweeps"]


def test_round_trip_in_draft_preserves_bindings_defaults_and_results(project, workflow):
    workflow["sweeps"] = {"window": [3, 5]}
    del workflow["nodes"]["smooth"]["settings"]["method"]
    original = deepcopy(workflow)
    before = project.workflow.read_bytes()
    item = capture(project, workflow)
    assert project.request("composites-list", {})["templates"] == [item]
    path = item["path"]
    assert list((project.root / "composites").rglob("*.*")) == [project.root / path]
    doc = json.loads((project.root / path).read_bytes())
    assert doc["nodes"] == original["nodes"]
    assert str(project.root) not in json.dumps(doc)
    detail = project.request("composites-detail", {"workflow": workflow, "path": path})
    assert detail["inputs"]["raw"]["sources"] == ["inputs.signal", "inputs.clean", "smooth.smoothed"]
    assert detail["fixed_inputs"]["inputs.clean"]["targets"] == ["score.reference"]
    assert detail["fixed_settings"]["smooth.method"]["value"] == "mean"
    assert detail["settings"]["width"]["ref"] == "smooth.window"
    expanded = project.request("composites-expand", dict(workflow=workflow, path=path, prefix="trial",
                               sources={"raw": "smooth.smoothed"}, settings={"width": 7}, sha256=item["sha256"]))
    assert expanded["nodes"] == {"smooth": "trial_smooth", "score": "trial_score"}
    assert expanded["outputs"] == {"estimate": "trial_smooth.smoothed"}
    assert expanded["metrics"] == {"error": "trial_score.rmse"}
    assert expanded["settings"] == {"width": "trial_smooth.window"}
    graph = expanded["workflow"]
    assert graph["nodes"].pop("trial_score")["inputs"] == {
        "estimate": "trial_smooth.smoothed", "reference": "inputs.clean"}
    assert graph["nodes"].pop("trial_smooth") == dict(module="smooth", inputs={"signal": "smooth.smoothed"},
                                                       settings={"window": 7})
    assert graph == workflow == original
    assert project.workflow.read_bytes() == before


def test_nested_capture_is_flat_and_independent_of_inner_template(project, workflow):
    item = capture(project, workflow)
    expanded = composites.expand(project, workflow, item["path"], "extra", {"raw": "smooth.smoothed"}, {})
    outer = capture(project, expanded["workflow"], name="outer", names=["smooth", "extra_smooth", "extra_score"],
                    outputs={"estimate": "extra_smooth.smoothed"}, metrics={"error": "extra_score.rmse"})
    (project.root / item["path"]).unlink()
    target = dict(praxic_workflow=1, inputs=workflow["inputs"], nodes={})
    result = composites.expand(project, target, outer["path"], "copy", {"raw": "inputs.signal"}, {"width": 3})
    nodes = result["workflow"]["nodes"]
    assert list(nodes) == ["copy_smooth", "copy_extra_smooth", "copy_extra_score"]
    assert nodes["copy_extra_smooth"]["inputs"] == {"signal": "copy_smooth.smoothed"}
    assert list(result["workflow"]["sweeps"]) == ["window", "method"]
    assert "metrics" not in result["workflow"] and "artifacts" not in result["workflow"]
    assert result["metrics"] == {"error": "copy_extra_score.rmse"}


def test_ordered_multiple_and_fanout_require_all_contracts(project, workflow):
    path = project.root / "score/module.json"
    manifest = json.loads(path.read_bytes())
    manifest["inputs"]["estimate"].update(multiple=True)
    manifest["inputs"]["reference"]["contract"] = {"unit": "s"}
    path.write_text(json.dumps(manifest))
    workflow["inputs"]["signal"]["contract"] = {"unit": "s"}
    workflow["nodes"]["score"]["inputs"] = dict(estimate=["inputs.signal", "smooth.smoothed", "inputs.signal"],
                                               reference="inputs.signal")
    path = capture(project, workflow)["path"]
    info = composites.detail(project, workflow, path)["inputs"]["raw"]
    assert info["targets"] == ["smooth.signal", "score.estimate", "score.estimate", "score.reference"]
    assert info["sources"] == ["inputs.signal"]
    with pytest.raises(ValueError, match="contract.unit"):
        composites.expand(project, workflow, path, "copy", {"raw": "inputs.clean"}, {})
    inserted = composites.expand(project, workflow, path, "copy", {"raw": "inputs.signal"}, {})
    assert inserted["workflow"]["nodes"]["copy_score"]["inputs"]["estimate"] == [
        "inputs.signal", "copy_smooth.smoothed", "inputs.signal"]


@pytest.mark.parametrize("changes", [
    {"name": "../x"}, {"operation": "/outside"}, {"names": []}, {"names": ["score", "score"]},
    {"names": ["inputs.signal"]}, {"inputs": {"bad": "smooth.smoothed"}},
    {"settings": {"x": "smooth.window", "y": "smooth.window"}}, {"outputs": {}, "metrics": {}},
    {"metrics": {"unknown": "score.missing"}}, {"outputs": {"bad.name": "smooth.smoothed"}},
])
def test_bad_capture_never_publishes(project, workflow, changes):
    with pytest.raises(ValueError):
        capture(project, workflow, **changes)
    assert not (project.root / "composites").exists()


def test_refuse_collisions_changes_and_invalid_overrides(project, workflow):
    item = capture(project, workflow)
    path = item["path"]
    with pytest.raises(ValueError, match="already exists"):
        capture(project, workflow)
    params = dict(path=path, prefix="copy", sources={"raw": "inputs.signal"}, settings={})
    original = deepcopy(workflow)
    for changes in ({"sources": {}}, {"sources": {"raw": "copy_smooth.smoothed"}},
                    {"sources": {"raw": "score.errors"}}, {"settings": {"width": 52}},
                    {"settings": {"method": "mean"}}, {"settings": {"width": {"sweep": "missing"}}},
                    {"prefix": "bad prefix"}, {"prefix": "z"*64}, {"path": "../workflow.json"}):
        with pytest.raises(ValueError):
            composites.expand(project, workflow, **{**params, **changes})
    assert workflow == original
    copy = composites.expand(project, workflow, **params)["workflow"]
    with pytest.raises(ValueError, match="already exists"):
        composites.expand(project, copy, **params)
    workflow["sweeps"]["window"].reverse()
    with pytest.raises(ValueError, match="different choices"):
        composites.expand(project, workflow, **params)
    rebound = composites.expand(project, workflow, **{**params, "settings": {"width": {"sweep": "window"}}})
    assert rebound["workflow"]["sweeps"] == workflow["sweeps"]
    file = project.root / path
    file.write_bytes(file.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="Template changed"):
        composites.expand(project, workflow, **params, sha256=item["sha256"])
    manifest = project.root / "score/module.json"
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="declaration changed"):
        composites.detail(project, workflow, path)
    assert not composites.list_templates(project)
    assert "declaration changed" in project.request("composites-list", {})["errors"][0]


def test_capture_from_unreported_draft_and_rebind_in_another_graph(project, workflow):
    del workflow["metrics"], workflow["artifacts"]
    item = capture(project, workflow, names=["score"], outputs={}, settings={},
                   inputs={"estimate": "smooth.smoothed"})
    target = dict(praxic_workflow=1, inputs=workflow["inputs"], nodes={})
    info = composites.detail(project, target, item["path"])
    assert info["inputs"]["estimate"]["sources"] == ["inputs.signal", "inputs.clean"]
    result = composites.expand(project, target, item["path"], "raw", {"estimate": "inputs.signal"}, {})
    assert result["workflow"]["nodes"] == {
        "raw_score": dict(module="score", inputs={"estimate": "inputs.signal", "reference": "inputs.clean"})}
    assert result["metrics"] == {"error": "raw_score.rmse"}
    del target["inputs"]["clean"]
    with pytest.raises(ValueError, match="inputs.clean"):
        composites.expand(project, target, item["path"], "raw", {"estimate": "inputs.signal"}, {})


def test_no_symlinks_or_absolute_module_paths(project, workflow, tmp_path):
    library = project.root / "composites"
    library.symlink_to(tmp_path)
    with pytest.raises(ValueError):
        capture(project, workflow)
    library.unlink()
    path = capture(project, workflow)["path"]
    file = project.root / path
    doc = json.loads(file.read_bytes())
    doc["nodes"]["smooth"]["module"] = str(project.root / "smooth")
    file.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="relative path"):
        composites.detail(project, workflow, path)
    file.unlink()
    file.symlink_to(project.workflow)
    with pytest.raises(ValueError, match="regular file"):
        composites.detail(project, workflow, path)


def test_normal_stage_costs_cache_and_provenance(project, workflow, tmp_path):
    item = capture(project, workflow)
    result = composites.expand(project, workflow, item["path"], "trial", {"raw": "inputs.signal"}, {"width": 7})
    graph = result["workflow"]
    graph["metrics"]["trial_error"] = result["metrics"]["error"]
    project.workflow.write_text(json.dumps(graph))
    plan = plan_workflow(project.workflow)
    assert plan["branches"] == 6 and len(plan["nodes"]) == 4
    assert plan["nodes"]["trial_smooth"]["resources"] == plan["nodes"]["smooth"]["resources"]
    options = dict(cache_dir=tmp_path / "cache", select={"window": "5", "method": "mean"}, record_impact=True)
    run_workflow(project.workflow, out=tmp_path / "first", **options)
    report = run_workflow(project.workflow, out=tmp_path / "second", require_cached=True, **options)
    assert report.cache_hits == 4
    saved = json.loads((tmp_path / "second/report.json").read_bytes())
    assert saved["workflow_evidence"]["status"] == "stable"
    traces = {s["stage"]: s for s in saved["branches"][0]["stages"]}
    assert traces.keys() == graph["nodes"].keys()
    assert traces["trial_smooth"]["settings"]["window"] == 7
    assert traces["trial_score"]["info"]["rmse"] == saved["branches"][0]["outputs"]["trial_error"]
    graph["nodes"]["trial_smooth"]["settings"]["window"] = 3
    project.workflow.write_text(json.dumps(graph))
    changed = run_workflow(project.workflow, **options)
    assert changed.cache_hits == 2 and changed.cache_misses == 2


@pytest.mark.skipif(not os.environ.get("PRAXIC_TEST_BROWSER"), reason="requires Playwright and Chromium")
def test_capture_and_insert_in_studio(project):
    from playwright.sync_api import expect, sync_playwright

    with server(project) as httpd, sync_playwright() as pw:
        thread = threading.Thread(target=httpd.serve_forever, args=(0.02,))
        thread.start()
        try:
            browser = pw.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
            page = browser.new_page()
            page.goto(f"http://{httpd.host}/#{httpd.token}")
            page.locator('#graph [data-key=smooth]').click()
            page.locator('#selectMany').click()
            page.locator('#graph [data-key=score]').click()
            page.locator('#saveGroup').click()
            dialog = page.locator('dialog.composite')
            dialog.locator('[name=operation]').fill("Signal analysis")
            dialog.locator('[name=name]').fill("Two passes")
            dialog.get_by_label("Public name for inputs.signal").fill("raw")
            dialog.get_by_text("inputs.clean", exact=True).click()
            dialog.get_by_label("Public name for smooth.window").fill("width")
            dialog.get_by_text("smooth.method", exact=True).click()
            dialog.locator(".primary").click()
            expect(dialog).to_have_count(0)
            page.locator("#insertGroup").click()
            dialog.locator('[name=input-raw]').select_option("smooth.smoothed")
            dialog.locator('[name=prefix]').fill("trial")
            dialog.get_by_label("Binding for width").select_option(":fixed")
            dialog.get_by_label("Value for width").fill("7")
            expect(dialog).not_to_contain_text("Shared sweep · window")
            report = dialog.locator('[name=metrics-rmse]')
            report.fill("rmse")
            dialog.locator(".primary").click()
            expect(dialog.get_by_role("alert")).to_contain_text("already in use")
            report.fill("trial_error")
            dialog.locator(".primary").click()
            added = page.locator('#graph [data-key=trial_score]')
            expect(added).to_have_count(1)
            page.locator("#undo").click()
            expect(added).to_have_count(0)
            page.locator("#redo").click()
            expect(added).to_have_count(1)
            page.locator("#publish").click()
            expect(page.locator("#notice")).to_contain_text("validated and saved")
            saved = json.loads(project.workflow.read_bytes())
            assert saved["metrics"]["trial_error"] == "trial_score.rmse"
            assert saved["nodes"]["trial_smooth"]["settings"]["window"] == 7
            assert saved["nodes"]["trial_smooth"]["inputs"]["signal"] == "smooth.smoothed"
            assert saved["nodes"]["trial_score"]["inputs"]["reference"] == "inputs.clean"
            browser.close()
        finally:
            httpd.shutdown()
            thread.join()
