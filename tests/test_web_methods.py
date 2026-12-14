"""Researcher tasks through the real loopback project and its browser assets."""

from copy import deepcopy
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading

import pytest

from praxic.impact import compare_workflow, snapshot_workflow
from praxic.web_studio import Project, server
from praxic.workflow import load_workflow, run_workflow


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
browser = pytest.mark.skipif(not os.environ.get("PRAXIC_TEST_BROWSER"), reason="requires Playwright and Chromium")


@pytest.fixture
def signal(tmp_path):
    return Project(shutil.copytree(EXAMPLES / "modules", tmp_path / "signal"))


def filters(project):
    w = project.state()["workflow"]
    # A single pass versus the whole two-pass workflow on the same input.
    w["nodes"]["first"] = {"module": "smooth", "inputs": {"signal": "inputs.signal"},
                            "settings": {"window": 3, "method": "median"}}
    w["nodes"]["second"] = {"module": "smooth", "inputs": {"signal": "first.smoothed"},
                             "settings": {"window": 3, "method": "mean"}}
    return dict(workflow=w, operation="Filter", checker="score", port="estimate", metric="rmse",
                references={"reference": "inputs.clean"}, settings={}, threshold=0.25, relation="<=",
                paths=[dict(stages=["smooth"], result="smooth.smoothed"),
                       dict(stages=["first", "second"], result="second.smoothed")], retain=True)


def test_paired_paths_retain_costs_and_evidence(signal):
    body = filters(signal)
    state = signal.state()
    w = signal.request("methods-compare", body)["workflow"]
    assert signal.state() == state
    assert w["artifacts"] == {**state["workflow"]["artifacts"], "result_b": "second.smoothed"}
    assert w["labels"] == state["workflow"]["labels"]
    w["sweeps"] = dict(reversed(w["sweeps"].items()))
    edit = signal.request("flow-edit", {"workflow": w})
    assert list(edit["workflow"]["sweeps"]) == ["method", "window"]
    saved = signal.request("save", {**edit, "revision": state["revision"]})
    launch = dict(revision=saved["revision"], out="first")
    plan = signal.request("plan", launch.copy())
    assert plan["comparison"] == w["comparison"]
    assert signal.request("run", dict(launch, **{"expect-snapshot": plan["snapshot_id"]}))["branches"] == 6
    report = signal.request("report", {"name": "first"})
    query = dict(name="first", sha256=report["sha256"], branch=0)
    card = signal.request("methods-scorecard", query)
    assert card["scores"][1]["stages"] == ["first", "second"]
    assert card["stages"].keys() == w["nodes"].keys()
    assert card["scores"][0]["value"] == float(report["rows"][0]["res.rmse"])
    assert card["scores"][0]["passed"]
    assert card["pair"]["inputs"] == ["inputs.signal"]
    original = snapshot_workflow(signal.workflow)
    w["comparison"]["threshold"] = 0
    signal.request("save", dict(workflow=w, revision=saved["revision"]))
    changes = compare_workflow(signal.workflow, original)
    assert changes["changes"]["comparison"] and changes["affected"]["nodes"] == []
    rerun = run_workflow(signal.workflow, cache_dir=signal.root / ".praxic_cache", require_cached=True)
    assert rerun.cache_misses == 0
    assert signal.request("methods-scorecard", query) == card
    snapshot = signal.root / "first/workflow-snapshot.json"
    snapshot.write_text(json.dumps(snapshot_workflow(signal.workflow)))
    with pytest.raises(ValueError, match="matching comparison"):
        signal.request("methods-scorecard", query)
    with pytest.raises(ValueError, match="changed"):
        signal.request("methods-scorecard", dict(query, sha256="stale"))


def test_comparison_rejects_scope_changes(signal):
    body = filters(signal)
    bad = deepcopy(body)
    bad["paths"][1]["stages"] = ["second"]
    with pytest.raises(ValueError, match="same logical inputs"):
        signal.request("methods-compare", bad)
    bad = deepcopy(body)
    bad["paths"][0]["stages"].append("score")
    with pytest.raises(ValueError, match="must contribute"):
        signal.request("methods-compare", bad)
    with pytest.raises(ValueError, match="independent"):
        signal.request("methods-compare", dict(body, references={"reference": "first.smoothed"}))
    for value in (float("inf"), True, "1e-3", None):
        with pytest.raises(ValueError, match="threshold"):
            signal.request("methods-compare", dict(body, threshold=value))
    w = signal.request("methods-compare", body)["workflow"]
    w["nodes"]["check_b"]["inputs"]["reference"] = "inputs.signal"
    signal.workflow.write_text(json.dumps(w))
    with pytest.raises(ValueError, match="must match"):
        load_workflow(signal.workflow)
    assert not signal.reports()


def test_scorecard_matches_free_text_metrics_and_marks_partial_runs(signal):
    body = filters(signal)
    # Free text keys are hashed in the portable snapshot, but kept in the report.
    for name in ("module.json", "score.py"):
        path = signal.root / "score" / name
        path.write_text(path.read_text().replace('"rmse"', '"RMS error"'))
    body["metric"] = "RMS error"
    body["workflow"]["metrics"]["rmse"] = "score.RMS error"
    w = signal.request("methods-compare", body)["workflow"]
    signal.workflow.write_text(json.dumps(w))
    run_workflow(signal.workflow, out=signal.root / "one", select={"window": "5", "method": "mean"},
                 cache_dir=signal.root / "cache", record_impact=True)
    report = signal.request("report", {"name": "one"})
    query = dict(name="one", sha256=report["sha256"], branch=int(report["rows"][0]["branch"]))
    card = signal.request("methods-scorecard", query)
    assert card["partial"] and card["pair"]["metric"] == "RMS error"
    assert card["scores"][1]["value"] == float(report["rows"][0]["res.score_b"])
    with pytest.raises(ValueError, match="missing"):
        signal.request("methods-scorecard", dict(query, branch=99))


def test_replacement_maps_consumers_and_rejects_lost_results_or_axes(signal):
    body = filters(signal)
    w = body["workflow"]
    old, new = body["paths"]
    request = dict(old=old, new=new, workflow=w)
    with pytest.raises(ValueError, match="unused sweeps"):
        signal.request("methods-replace", request)
    w.pop("sweeps")
    w["nodes"]["smooth"].pop("settings")
    replaced = signal.request("methods-replace", request)["workflow"]
    assert replaced["nodes"]["score"]["inputs"]["estimate"] == "second.smoothed"
    assert replaced["artifacts"]["smoothed"] == "second.smoothed"
    assert "smooth" not in replaced["nodes"] and "smooth" in w["nodes"]
    w["artifacts"]["first_pass"] = "first.smoothed"
    with pytest.raises(ValueError, match="other public outputs"):
        signal.request("methods-replace", dict(request, old=new, new=old))
    other = shutil.copytree(signal.root / "smooth", signal.root / "converted")
    manifest = json.loads((other / "module.json").read_bytes())
    manifest["outputs"]["smoothed"]["contract"] = {"unit": "m"}
    (other / "module.json").write_text(json.dumps(manifest))
    w["nodes"]["second"]["module"] = "converted"
    with pytest.raises(ValueError, match="conversion"):
        signal.request("methods-compare", body)
    with pytest.raises(ValueError, match="conversion"):
        signal.request("methods-replace", request)


def test_plan_pins_sources_and_editor_pins_exact_bytes(signal):
    state = signal.state()
    args = {"revision": state["revision"]}
    snapshot = signal.request("plan", args)["snapshot_id"]
    file = signal.root / "smooth/series.py"
    file.write_bytes(file.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="snapshot changed"):
        signal.request("run", dict(args, **{"expect-snapshot": snapshot}))
    raw = signal.workflow.read_bytes() + b"\n"
    signal.workflow.write_bytes(raw)
    with pytest.raises(ValueError, match="changed"):
        signal.request("save", {**args, "workflow": state["workflow"]})
    assert signal.workflow.read_bytes() == raw and not signal.reports()


@pytest.fixture
def open_studio():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        engine = pw.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        sessions, errors = [], []

        def start(project):
            httpd = server(project)
            thread = threading.Thread(target=httpd.serve_forever, args=(0.02,))
            thread.start()
            sessions.append((httpd, thread))
            page = engine.new_page(viewport={"width": 1366, "height": 850})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("dialog", lambda dialog: dialog.accept())
            page.goto(f"http://{httpd.host}/#{httpd.token}")
            return page

        try:
            yield start
            assert not errors
        finally:
            engine.close()
            for httpd, thread in sessions:
                httpd.shutdown()
                thread.join()
                httpd.server_close()


def _import(page, file, *, metric=False, example=None):
    from playwright.sync_api import expect

    page.click("#importMethod")
    form = page.locator("#methodImport")
    form.locator('[data-action=python]').click()
    form.locator('[name=source]').fill(file)
    if example:
        form.locator('[name=example]').fill(example)
    form.locator(".primary").click()
    if metric:
        form.locator('[name="result.mode"]').select_option("metric")
    else:
        form.locator('[name=operation]').fill("solve")
    form.locator('[name="result.name"]').fill("residual" if metric else "solution")
    form.locator(".primary").click()
    expect(form).to_contain_text("Invocation")
    form.locator(".primary").click()
    expect(form).to_contain_text("Nothing has run")
    form.locator("[data-action=finish]" if metric else ".primary").click()
    expect(form).to_have_count(0)


def _run(page, expected):
    from playwright.sync_api import expect

    page.click("#run")
    card = page.locator("#scorecard")
    expect(card.locator(".accepted, .outside")).to_have_text(expected, timeout=30000)
    card.locator("summary").click()
    return card


@browser
@pytest.mark.skipif(not shutil.which("g++") or not Path("/usr/include/nlohmann/json.hpp").exists(),
                    reason="standalone C++ example needs g++ and nlohmann/json")
def test_import_and_compare_unmodified_solvers(tmp_path, open_studio):
    from playwright.sync_api import expect

    root = shutil.copytree(EXAMPLES / "imports", tmp_path / "systems")
    subprocess.run(["g++", "-std=c++17", "jacobi.cpp", "-o", "jacobi"], cwd=root, check=True, timeout=90)
    command = "./jacobi --system system.json --solution x.json --tol 1e-6"
    subprocess.run(command.split(), cwd=root, check=True, timeout=10)
    original = {f.name: f.read_bytes() for f in root.iterdir() if f.is_file()}
    project = Project(root)
    page = open_studio(project)
    page.click("#importFirst")
    form = page.locator("#methodImport")
    form.locator("[name=command]").fill(command)
    form.locator(".primary").click()
    form.locator("[name=operation]").fill("solve")
    expect(form.locator('[name="rows.3.role"]')).to_have_value("output")
    form.locator(".primary").click()
    expect(form).to_contain_text("Invocation")
    form.locator(".primary").click()
    expect(form).to_contain_text("Nothing has run")
    form.locator(".primary").click()
    _import(page, "relax.py", example="relax(system, tol=1e-6)")
    _import(page, "residual.py", metric=True)
    page.click("[data-key=jacobi]")
    page.click("#comparePaths")
    expect(page.locator("#resultPort")).to_have_value("solution")
    expect(page.locator("[name=ref-system]")).to_have_value("inputs.system")
    page.fill("[name=threshold]", "0.000001")
    page.click(".method-panel .primary")
    expect(page.locator("#editRule")).to_be_visible()
    assert not project.workflow.exists() and not project.reports()
    page.click("#publish")
    expect(page.locator("#notice")).to_contain_text("validated and saved")
    assert len(load_workflow(project.workflow).inputs) == 1
    assert not project.reports()
    _run(page, ["Pass", "Fail"])
    first = next(iter(project.reports()))
    scores = project.request("report", {"name": first})["rows"][0]
    assert 0 < float(scores["res.score_a"]) <= 1e-6 < float(scores["res.score_b"]) < 1e-3
    for order, outcome in (("reverse", "Fail"), ("forward", "Pass")):
        page.click("#experiment")
        page.click("[data-key=relax]")
        page.fill("#field0", "1e-10")
        page.fill("#field1", order)
        page.click("#save")
        expect(page.locator("#notice")).to_contain_text("validated and saved")
        card = _run(page, ["Pass", outcome])
        expect(card.locator("details tbody tr td:nth-child(3)")).to_have_text(["HIT", "HIT", "MISS", "MISS"])
        row = project.request("report", {"name": next(iter(project.reports()))})["rows"][0]
        if order == "reverse":
            assert float(row["res.score_b"]) > 1
        else:
            assert float(row["res.score_b"]) < 1e-6
    page.select_option("#reports", first)
    expect(page.locator("#scorecard .outside")).to_have_count(1)
    assert "x.json" in original
    assert all((root / k).read_bytes() == v for k, v in original.items())
    if Path("/usr/include/eigen3/Eigen/Dense").exists():
        page.click("#experiment")
        page.click("#importMethod")
        page.click("[data-action=library]")
        page.fill("[name=header]", "eigen_solve.hpp")
        page.click(".library-import .primary")
        page.check("[name=trust]")
        page.click(".library-import .primary")
        page.locator(".library-import [name=system]").wait_for(timeout=65000)
        page.click(".library-import .primary")
        expect(page.locator("[data-key=eigen_solve]")).to_be_visible()
        page.click("[data-key=relax]")
        page.click("#replacePath")
        expect(page.locator("[value=eigen_solve]")).to_be_checked()
        page.click(".method-panel .primary")
        expect(page.locator("[data-key=relax]")).to_have_count(0)
        page.click("#publish")
        expect(page.locator("#notice")).to_contain_text("validated and saved")
        card = _run(page, ["Pass", "Pass"])
        expect(card.locator("details tbody tr td:nth-child(3)")).to_have_text(["HIT", "HIT", "MISS", "MISS"])
        assert load_workflow(project.workflow).nodes["check_b"]["inputs"]["solution"] == "eigen_solve.solution"
        assert all((root / k).read_bytes() == v for k, v in original.items())


@browser
def test_import_opaque_command_sequence_and_vary_nested_config(tmp_path, open_studio):
    from playwright.sync_api import expect

    project = Project(tmp_path)
    (tmp_path / "notes.txt").write_text("a small set of words")
    template = tmp_path / "style.json"
    template.write_text('{"filter":{"minimum":2}}')
    (tmp_path / "words.py").write_text("""import json, os, sys
from pathlib import Path
words = Path(sys.argv[2]).read_text().split()
minimum = json.loads(Path(sys.argv[4]).read_text())["filter"]["minimum"]
Path(os.environ["GROUP"]).write_text(" ".join(w for w in words if len(w) >= minimum))
""")
    (tmp_path / "count.py").write_text("""import os
from pathlib import Path
print(len(Path(os.environ["GROUP"]).read_text().split()))
""")
    page = open_studio(project)
    page.click("#importFirst")
    form = page.locator("#methodImport")
    form.locator("[name=command]").fill(
        "python words.py --input notes.txt --config style.json\npython count.py")
    form.locator("summary").click()
    form.locator("[name=env]").fill("GROUP=filtered")
    form.locator(".primary").click()
    expect(form).to_contain_text("Config · /filter/minimum")
    form.locator('[name="rows.4.name"]').fill("minimum")
    form.locator('[name="result.mode"]').select_option("metric")
    form.locator('[name="result.name"]').fill("count")
    form.locator(".primary").click()
    expect(form).to_contain_text("one cache entry")
    form.locator(".primary").click()
    form.locator(".primary").click()
    expect(page.locator("#graph .node")).to_have_count(2)
    page.click("#vary0")
    page.fill("[name=values]", "2\n2")
    page.click(".method-panel .primary")
    expect(page.locator(".method-panel [role=alert]")).to_be_visible()
    page.fill("[name=values]", "2\n4")
    page.click(".method-panel .primary")
    expect(page.locator(".method-panel")).to_have_count(0)
    page.click("#publish")
    expect(page.locator("#notice")).to_contain_text("validated and saved")
    page.click("#run")
    expect(page.locator("#summary")).to_contain_text("2 of 2 branches", timeout=30000)
    rows = project.request("report", {"name": next(iter(project.reports()))})["rows"]
    assert [float(row["res.count"]) for row in rows] == [4, 2]
    assert template.read_text() == '{"filter":{"minimum":2}}'
    assert not (tmp_path / "filtered").exists()


@browser
def test_signal_variation_and_selected_path(signal, open_studio):
    from playwright.sync_api import expect

    page = open_studio(signal)
    page.set_viewport_size({"width": 390, "height": 850})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1280, "height": 900})
    # Duplicate twice to form a connected two-stage candidate.
    for name in ("smooth_2", "smooth_2_2"):
        page.click("#duplicate")
        expect(page.locator(f"[data-key={name}]")).to_be_visible()
    page.select_option("#port0", "smooth_2.smoothed")
    page.click("#applyStage")
    expect(page.locator("#graph path")).to_have_count(5)
    page.click("#vary0")
    page.select_option("#varyMode", ":fixed")
    page.fill("#singleValue", "3")
    page.click(".method-panel .primary")
    expect(page.locator("#field0")).to_have_value("3")
    page.click("#selectMany")
    page.click("[data-key=smooth_2]")
    page.click("#comparePaths")
    page.fill("[name=operation]", "Filter signal")
    page.select_option("#resultPort", "estimate")
    page.select_option("[name=ref-reference]", "inputs.clean")
    page.fill("[name=threshold]", "0.25")
    page.click(".method-panel .primary")
    expect(page.locator("#editRule")).to_be_visible()
    page.click("#publish")
    expect(page.locator("#notice")).to_contain_text("validated and saved")
    w = load_workflow(signal.workflow)
    assert set(w.comparison["paths"][0]["stages"]) == {"smooth_2", "smooth_2_2"}
    assert w.branches == 6
    page.click("#run")
    expect(page.locator("#scorecard")).to_contain_text("smooth_2_2.smoothed", timeout=30000)
    expect(page.locator("#summary")).to_contain_text("6 of 6 branches")
    page.set_viewport_size({"width": 390, "height": 850})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # A stale CSV next to a different report must not display a passing decision.
    table = next(iter(signal.reports().values()))
    with table.open() as stream:
        rows = list(csv.DictReader(stream))
    rows[0]["res.score_a"] = "999"
    with table.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    page.click("#review")
    expect(page.locator("#scorecard")).to_contain_text("table and checker disagree")
    expect(page.locator("#scorecard .accepted")).to_have_count(0)
