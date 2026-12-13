"""Use the real dark workspace and its normal editor and queue routes."""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QEvent, QThreadPool, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPlainTextEdit, QPushButton

from praxic import (
    Cache, cite_result, cli, create_project, create_study, export_figure, export_table, run_workflow, studio,
)
from praxic._module_window import ModuleWindow
from praxic._queue_window import QueueWindow
from praxic._studio import StudioWindow, apply_style
from praxic._study_window import StudyWindow
from praxic._workflow_results import ResultsForm
from praxic._workflow_window import WorkflowWindow
from praxic._workspace_evidence import EvidenceForm
from praxic._workspace_window import WorkspaceWindow, _GROUP
from praxic.workspace import KINDS


@pytest.fixture(scope="module")
def app():
    obj = QApplication.instance() or QApplication(["praxic-studio"])
    apply_style(obj)
    return obj


@pytest.fixture
def root(tmp_path, app, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "lab"
    root.mkdir()
    create_project(root / "demand", preset="time-series")
    create_study(root / "notes.json", "Forecast validation")
    plan = {"version": 1, "jobs": [{"id": "test", "workflow": "demand"}]}
    (root / "queue.json").write_text(json.dumps(plan))
    yield root
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    for window in app.topLevelWidgets():
        if isinstance(window, (StudioWindow, WorkspaceWindow, WorkflowWindow, QueueWindow, ModuleWindow, StudyWindow)):
            window.close()
            window.deleteLater()
    assert QThreadPool.globalInstance().waitForDone(5000)
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.fixture
def browser(root, app):
    window = WorkspaceWindow(root)
    window.show()
    app.processEvents()
    return window


def select(browser, kind):
    browser.reveal(next(d for d in browser.index["items"] if d["kind"] == kind))
    QApplication.processEvents()
    assert browser.current()["kind"] == kind


def dialog(action, inspect):
    failures = []

    def interact():
        modal = QApplication.activeModalWidget()
        if type(modal).__name__ == "_Wait":
            QTimer.singleShot(30, interact)
            return
        try:
            inspect(modal)
        except Exception as exc:
            failures.append(exc)
        finally:
            if modal:
                modal.accept()

    QTimer.singleShot(0, interact)
    action()
    if failures:
        raise failures[0]


def test_browsing_is_passive_and_filterable(root, app):
    marker = root / "executed"
    (root / "demand/experiment/experiment.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    files = sorted(root.rglob("*"))
    browser = WorkspaceWindow(root)
    browser.resize(902, 550)
    browser.show()
    app.processEvents()
    assert set(_GROUP) == set(KINDS)
    assert browser.grab().toImage().pixelColor(1, 1).lightness() < 45
    assert browser.current()["kind"] == "workflow"
    for i in range(len(browser.filters.buttons())):
        browser.filters.button(i).click()
        app.processEvents()
        assert browser.group == i
        assert browser.inspector.horizontalScrollBar().maximum() == 0
    browser.filters.button(0).click()
    QTest.keyClicks(browser.search, "validation")
    assert [doc["path"] for doc in browser.model.rows] == ["notes.json"]
    QTest.keyClicks(browser.search, "unknown")
    assert browser.current() is None and browser.empty.isVisible() and browser.open_button.isHidden()
    browser.search.clear()
    select(browser, "workflow")
    editor = browser.open_selected()
    assert isinstance(editor, WorkflowWindow) and editor.draft.validate().branches == 4
    assert sorted(root.rglob("*")) == files
    assert not marker.exists()


@pytest.mark.parametrize("kind,editor", [
    ("workflow", WorkflowWindow), ("module", ModuleWindow), ("study", StudyWindow),
    ("queue-plan", QueueWindow), ("config", StudioWindow),
])
def test_open_existing(browser, root, kind, editor):
    select(browser, kind)
    other = browser.open_selected()
    assert isinstance(other, editor), browser.notice.text()
    assert other.isVisible()
    if kind == "config":
        assert other.paths["project"] == root / "demand/praxic.json"
        assert other.draft["preset"] == "time-series"
    browser.close()
    assert other.isVisible()


def test_create_unsaved_queue_from_workflow(browser, root, monkeypatch):
    target = root / "demand/batch.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    other = browser.queue_workflow()
    assert isinstance(other, QueueWindow) and other.draft.dirty and other.process is None
    assert other.draft.data["jobs"] == [{"id": "demand", "workflow": "workflow.json"}]
    assert not target.exists() and not (target.parent / ".praxic_cache").exists()
    assert other.save()
    assert other.draft.validate()["jobs"][0]["id"] == "demand"
    assert browser.queue_workflow() is None
    assert "already exists" in browser.notice.text()
    browser.reload.click()
    assert "demand/batch.json" in {doc["path"] for doc in browser.index["items"]}


def test_opening_an_alias_keeps_the_chosen_physical_root(root):
    alias = root.parent / "lablink"
    alias.symlink_to(root)
    browser = WorkspaceWindow(alias)
    browser.show()
    assert browser.root == root
    alias.unlink()
    alias.symlink_to(root / "demand")
    browser.refresh()
    assert browser.root == root and browser.current()["path"] == "demand/workflow.json"
    assert isinstance(browser.open_selected(), WorkflowWindow)


def test_running_queue_updates_can_be_monitored_but_a_replaced_plan_cannot(root):
    from praxic import QueueDraft

    status = QueueDraft.open(root / "queue.json").validate()
    status.update(state="running", events=[])
    status["jobs"][0].update(state="pending", attempts=0, reason="waiting")
    folder = root / "queues" / "trial"
    folder.mkdir(parents=True)
    file = folder / "status.json"
    file.write_text(json.dumps(status))
    browser = WorkspaceWindow(root)
    browser.show()
    select(browser, "queue-status")
    status.update(state="paused")
    file.write_text(json.dumps(status))
    monitor = browser.open_selected()
    assert isinstance(monitor, QueueWindow) and monitor.state.text() == "Paused"
    monitor.close()
    status["fingerprint"] = "0" * 64
    file.write_text(json.dumps(status))
    assert browser.open_selected() is None and "changed" in browser.notice.text()
    file.symlink_to(file.rename(root / "elsewhere"))
    assert browser.open_selected() is None and browser.notice.property("severity") == "error"


def test_changed_document_requires_refresh(browser, root, monkeypatch):
    target = root / "demand/workflow.json"
    target.write_bytes(target.read_bytes() + b"\n")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(root / "new.json"), ""))
    for action in (browser.open_selected, browser.show_json, browser.queue_workflow):
        assert action() is None
        assert "changed" in browser.notice.text()
    browser.reload.click()
    assert browser.current()["kind"] == "workflow"
    assert isinstance(browser.open_selected(), WorkflowWindow)
    target.symlink_to(target.rename(root / "outside.json"))
    assert browser.open_selected() is None
    assert browser.notice.property("severity") == "error"


def test_reveal_exact_report_and_inert_json(root, app):
    out = root / "demand/run"
    run_workflow(root / "demand", out=out, cache=Cache(root.parent / "cache"))
    citation = cite_result(out, branch=1, output="mae")
    (root / "point.json").write_text(json.dumps(citation))
    browser = WorkspaceWindow(root)
    browser.show()
    select(browser, "citation")

    def read(modal):
        raw = modal.findChild(QPlainTextEdit)
        assert raw.isReadOnly() and json.loads(raw.toPlainText()) == citation

    dialog(browser.raw_button.click, read)

    def check(modal):
        assert isinstance(modal, EvidenceForm) and modal.result["status"] == "verified"
        assert modal.branch == 1 and modal.output == "mae"

    dialog(browser.open_selected, check)
    link, = [b for b in browser.inspector.widget().findChildren(QPushButton) if "source run" in b.text()]
    link.click()
    assert browser.current()["path"] == "demand/run/report.json"

    def view(modal):
        assert isinstance(modal, ResultsForm)
        assert modal.summary["status"] == "complete"
        assert modal.rerun.isHidden()

    dialog(browser.open_selected, view)
    (out / "report.json").write_bytes((out / "report.json").read_bytes() + b"\n")
    browser.refresh()
    select(browser, "citation")
    assert not browser.inspector.widget().findChildren(QPushButton)


@pytest.fixture
def plotted(root):
    out = root / "demand/run"
    run_workflow(root / "demand", out=out, cache=Cache(root.parent / "cache"))
    table, figure = root / "values", root / "plot"
    assert export_table(out, table, columns={"count": "terms", "error": "mae"})["status"] == "exported"
    assert export_figure(out, table, figure, x="count", y="error")["status"] == "exported"
    return out, table, figure


def test_checked_table_and_figure_open_the_actual_output_branch(root, plotted):
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
    browser = WorkspaceWindow(root)
    browser.show()
    select(browser, "table-provenance")
    assert browser.open_button.text() == "Check table…"

    def result(form):
        assert isinstance(form, ResultsForm)
        index = form.table.currentIndex()
        assert form.table.model().names[index.column()] == "mae"
        assert form.table.model().rows[index.row()][0] == 2

    def table(form):
        assert isinstance(form, EvidenceForm) and form.result["status"] == "verified"
        form.table.setCurrentIndex(form.table.model().index(2, 2))
        assert form.branch == 2 and form.output == "mae"
        assert "error =" in form.point.text()
        dialog(form.open_branch.click, result)

    dialog(browser.open_selected, table)
    select(browser, "figure-provenance")

    def figure(form):
        assert form.result["status"] == "verified"
        QTest.keyClick(form.canvas, Qt.Key.Key_Home)
        for _ in range(2):
            QTest.keyClick(form.canvas, Qt.Key.Key_Right)
        assert form.canvas.current_branch == form.branch == 2
        dialog(lambda: QTest.keyClick(form.canvas, Qt.Key.Key_Return), result)

    dialog(browser.open_selected, figure)
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*")} == before


def test_changed_companions_are_never_rendered(root, plotted, monkeypatch):
    from praxic._figure_view import FigureView

    monkeypatch.setattr(FigureView, "set_figure", lambda *a: pytest.fail("unverified image reached Qt"))
    _, table, figure = plotted
    browser = WorkspaceWindow(root)
    browser.show()
    select(browser, "figure-provenance")
    svg = figure / "figure.svg"
    original = svg.read_bytes()
    svg.write_text("<svg/>")

    def mismatch(modal):
        assert modal.result["status"] == "mismatch"
        assert not hasattr(modal, "canvas") and not hasattr(modal, "open_branch")

    dialog(browser.open_selected, mismatch)
    svg.write_bytes(original)
    csv = table / "table.csv"
    csv.write_bytes(csv.read_bytes() + b"\n")
    dialog(browser.open_selected, mismatch)
    select(browser, "table-provenance")
    dialog(browser.open_selected, mismatch)
    csv.symlink_to(csv.rename(root / "outside.csv"))
    assert browser.open_selected() is None and browser.notice.property("severity") == "error"


def test_recheck_before_opening_a_verified_branch(root, plotted):
    out, _, _ = plotted
    browser = WorkspaceWindow(root)
    browser.show()
    select(browser, "table-provenance")

    def replace(form):
        report = out / "report.json"
        report.write_bytes(report.read_bytes() + b"\n")
        form.open_branch.click()
        assert "changed" in form.problem.text() and form.problem.isVisible()

    dialog(browser.open_selected, replace)


def test_limits_errors_and_changing_root(browser, root, monkeypatch):
    (root / "bad.json").write_text("PRIVATE")
    with (root / "huge.json").open("wb") as stream:
        stream.truncate(3 << 20)
    browser.refresh()
    assert browser.index["truncated"] and browser.notice.property("severity") == "warn"

    def details(modal):
        lines = modal.findChild(QPlainTextEdit).toPlainText()
        assert "huge.json" in lines and "bad.json" in lines and "PRIVATE" not in lines

    dialog(browser.details.click, details)
    browser.refresh(root=root / "missing")
    assert browser.root == root and browser.notice.property("severity") == "error"
    browser.search.setText("missing")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(root / "demand"))
    browser.browse()
    assert browser.root == root / "demand" and not browser.search.text()
    assert browser.current()["path"] == "workflow.json"


def test_entry_points(browser, app, root, monkeypatch):
    monkeypatch.setattr(studio, "open_studio", lambda **options: options)
    assert cli.main(["configure", "--workspace", str(root)]) == {"workspace": str(root)}
    assert studio.main(["--workspace", str(root)])["workspace"] == str(root)
    settings = StudioWindow()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **kw: str(root))
    assert isinstance(settings.open_workspace(), WorkspaceWindow)
    menu = settings.workflows_button.menu()
    assert "Browse workspace…" in [item.text() for item in menu.actions()]


def _tracked_run(root):
    from praxic import add_study_entry

    project = root / "demand"
    run_workflow(project, out=project / "run", record_impact=True, cache=Cache(root.parent / "cache"))
    add_study_entry(root / "notes.json", "forecast", "observation", "Recorded",
                    files=[("run", "demand/run/report.json")])
    add_study_entry(root / "notes.json", "prediction", "claim", "Prediction", depends_on=["forecast"])
    (project / "experiment/experiment.py").write_text("raise AssertionError('must never execute')")
    return project / "run/workflow-snapshot.json"


@pytest.mark.parametrize("kind", ["workflow", "run", "impact-snapshot"])
def test_open_affected_claim_without_running_code(root, kind):
    from praxic._workspace_changes import WorkspaceChangesForm

    _tracked_run(root)
    browser = WorkspaceWindow(root)
    browser.show()
    select(browser, kind)
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}

    def inspect(form):
        assert isinstance(form, WorkspaceChangesForm) and form.report is None
        assert form.snapshot.currentData() == "demand/run/workflow-snapshot.json"
        form.submit.click()
        rows = form.report["workspace"]["review"]
        assert [r["kind"] for r in rows] == ["run", "observation", "claim"]
        form.review.selectRow(2)
        form.submit.click()

    button = browser.open_button if kind == "impact-snapshot" else browser.changes_button
    assert button.isVisible()
    dialog(button.click, inspect)
    study, = [w for w in QApplication.topLevelWidgets() if isinstance(w, StudyWindow) and w.isVisible()]
    assert study.current == "prediction"
    assert browser.current()["path"] == "notes.json"
    assert before == {p: p.stat().st_mtime_ns for p in root.rglob("*")}


def test_ambiguous_snapshot_and_changed_inputs_require_a_fresh_choice(root):
    from praxic._workspace_changes import WorkspaceChangesForm

    snapshot = _tracked_run(root)
    (root / "second.json").write_bytes(snapshot.read_bytes())
    (root / "bad.json").write_text("{")
    browser = WorkspaceWindow(root)
    select(browser, "workflow")
    form = WorkspaceChangesForm(browser, browser.current())
    assert not form.submit.isEnabled()
    form.snapshot.setCurrentIndex(1)
    form.submit.click()
    assert form.report and not form.warnings.isHidden()
    dialog(form.warnings.click, lambda modal: modal.findChild(QPlainTextEdit).toPlainText().index("bad.json"))
    form.snapshot.setCurrentIndex(2)
    assert form.report is None and form.results is None
    (root / form.snapshot.currentData()).write_text("{}")
    form.submit.click()
    assert "changed after scanning" in form.problem.text()
    assert form.report is None


def test_run_uses_matching_snapshot_and_detects_replaced_report(root):
    from praxic._workspace_changes import WorkspaceChangesForm

    snapshot = _tracked_run(root)
    (root / "copy.json").write_bytes(snapshot.read_bytes())
    browser = WorkspaceWindow(root)
    select(browser, "run")
    form = WorkspaceChangesForm(browser, browser.current())
    assert form.snapshot.currentData() == "demand/run/workflow-snapshot.json"
    (snapshot.parent / "report.json").write_text("{}")
    form.submit.click()
    assert "changed after scanning" in form.problem.text()


def test_expand_json_budget_and_keep_it_for_refresh(root):
    browser = WorkspaceWindow(root)
    browser._scan(root, max_files=1)
    assert browser.index["truncated"]

    def expand(modal):
        action, = [b for b in modal.findChildren(QPushButton) if "Scan up to" in b.text()]
        action.click()

    failures = []

    def choose():
        try:
            expand(QApplication.activeModalWidget())
        except Exception as error:
            failures.append(error)
            QApplication.activeModalWidget().reject()

    QTimer.singleShot(0, choose)
    browser.scan_details()
    assert not failures
    assert browser.index["limits"]["max_files"] == 20000 and not browser.index["truncated"]
    browser.refresh()
    assert browser.index["limits"]["max_files"] == 20000
    browser.refresh(root=root / "demand")
    assert browser.index["limits"]["max_files"] == 1000
