"""Use Study with local workflows, advisory file locks and moved evidence."""

import json
import os
from pathlib import Path
import shutil

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from praxic import (
    Cache, add_study_entry, cite_result, cli, create_study, inspect_study, run_workflow,
    studio, study, study_status,
)
from praxic._studio import StudioWindow, apply_style
from praxic._study_forms import CheckCitationForm, NewStudyForm, NoteForm
from praxic._study_window import StudyWindow
from praxic._workflow_results import ResultsForm
from praxic._workflow_window import WorkflowWindow


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication(["praxic-studio"])
    apply_style(app)
    return app


@pytest.fixture(autouse=True)
def workspace(tmp_path, app, monkeypatch):
    for name in list(os.environ):
        if name.startswith("PRAXIC_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "experiment"
    root.mkdir()
    yield root
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    for window in app.topLevelWidgets():
        if isinstance(window, (StudioWindow, WorkflowWindow, StudyWindow)) and window.isVisible():
            window.close()
    app.processEvents()


@pytest.fixture
def book(workspace):
    path = workspace / "study.json"
    create_study(path, "Cooling trials")
    (workspace / "one.csv").write_bytes(b"t\n1\n")
    add_study_entry(path, "q", "question", "Is cooling effective?")
    add_study_entry(path, "h", "hypothesis", "Cooling lowers t", depends_on=["q"])
    add_study_entry(path, "obs", "observation", "Lower in trial one", supports=["h"], files=[("dataset", "one.csv")])
    add_study_entry(path, "different", "observation", "Higher in trial two", contradicts=["h"])
    add_study_entry(path, "claim", "claim", "Lower in the first case only", depends_on=["obs", "different"])
    return path


@pytest.fixture
def view(book, app):
    window = StudyWindow.from_path(book)
    window.show()
    app.processEvents()
    return window


def test_open_is_passive_and_links_work(book, monkeypatch, app):
    original = study._read

    def prevent(root, path):
        assert path == book.name, "Opening must not read evidence"
        return original(root, path)

    monkeypatch.setattr(study, "_read", prevent)
    view = StudyWindow.from_path(book.parent)
    view.show()
    view.select("h")
    assert view.links.rowCount() == 3 and view.current == "h"
    assert [view.links.item(row, 0).text() for row in range(3)] == ["Supported by", "Contradicted by", "Depends on"]
    view.category.setCurrentIndex(view.category.findData("hypothesis"))
    assert view.notes.count() == 1
    view.links.setCurrentCell(1, 0)
    view.links.setFocus()
    QTest.keyClick(view.links, Qt.Key.Key_Return)
    app.processEvents()
    assert view.current == "different"
    view.previous.click()
    assert view.current == "h" and view.notes.count() == 5
    view.search.setText("ONE.CSV")
    assert view.notes.count() == 1 and view.current == "obs"
    view.search.setText("absent")
    assert view.current is None and view.empty.isVisible()
    view.search.clear()
    assert view.notes.count() == 5 and view.current == "q"


def test_changes_and_revision_failure_clear_old_results(view, book, workspace):
    before = book.read_bytes()
    view.check_button.click()
    assert view.checked and "No changes" in view.notice.text()
    (workspace / "one.csv").write_text("different")
    view.check()
    assert view.entries["claim"]["status"] == "stale"
    assert view.entries["h"]["status"] == "current"
    view.category.setCurrentIndex(view.category.findData("stale"))
    assert view.notes.count() == 2
    view.select("claim")
    assert view.files.item(0, 0).text() == "Upstream"
    view.files.setCurrentCell(0, 1)
    assert "one.csv" in view.file_info.text() and "Changed" in view.file_info.text()
    assert book.read_bytes() == before
    book.write_bytes(before + b"\n")
    view.check()
    assert not view.checked and "Reload" in view.notice.text()
    assert "status" not in view.entries["claim"]
    view.reload()
    view.check()
    assert view.checked and view.entries["claim"]["status"] == "stale"


def test_append_and_remove_links_files_without_editing_old_entries(view, book, workspace):
    original = inspect_study(book)["entries"]
    view.select("h")
    dialog = NoteForm(view, link="supports")
    assert dialog.links["supports"] == ["h"]
    dialog.relation.setCurrentIndex(dialog.relation.findData("contradicts"))
    dialog.link_button.click()
    assert dialog.links["contradicts"] == [] and dialog.problem.text()
    dialog.drop()
    dialog.link()
    dialog.attach(workspace / "one.csv", "dataset")
    with pytest.raises(ValueError, match="already"):
        dialog.attach(workspace / "one.csv", "dataset")
    dialog.drop()
    assert dialog.files == {} and dialog.links["contradicts"] == ["h"]
    dialog.key.setText("trial-3")
    dialog.message.setPlainText("Higher again")
    dialog.commit()
    assert dialog.entry["contradicts"] == ["h"]
    view.reload()
    assert view.entries["trial-3"]["text"] == "Higher again"
    assert view.entries["h"]["incoming"]["contradicts"] == ["different", "trial-3"]
    assert view.entries["obs"] == original[2]


def test_note_conflict_preserves_draft(view, book, workspace):
    dialog = NoteForm(view)
    dialog.show()
    dialog.message.setPlainText("Reading one")
    dialog.attach(workspace / "one.csv", "dataset")
    (workspace / "one.csv").write_text("new")
    dialog.submit.click()
    assert "attached file changed" in dialog.problem.text() and dialog.isVisible()
    dialog.drop()
    dialog.attach(workspace / "one.csv", "dataset")
    add_study_entry(book, "other", "claim", "New evidence")
    prior = book.read_bytes()
    dialog.submit.click()
    assert dialog.isVisible() and "Reload" in dialog.problem.text()
    assert dialog.message.toPlainText() == "Reading one" and book.read_bytes() == prior
    dialog.accept()


def test_accidental_note_dismissal(view, monkeypatch):
    form = NoteForm(view)
    form.show()
    form.message.setPlainText("Half written")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Cancel)
    form.reject()
    assert form.isVisible()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    form.reject()
    assert not form.isVisible()


def test_new_study_and_untrusted_text(view, workspace, tmp_path):
    form = NewStudyForm(view, workspace)
    form.title.setText("<b>Question</b>")
    with pytest.raises(FileExistsError):
        form.commit()
    form.path.setText("fresh.json")
    form.commit()
    window = StudyWindow.from_path(form.destination)
    window.show()
    assert window.empty.isVisible() and window.title.text() == "<b>Question</b>"
    assert window.title.textFormat() == Qt.TextFormat.PlainText
    note = NoteForm(window)
    with pytest.raises(ValueError, match="under"):
        note.attach(tmp_path / "other", "code")
    note.message.setPlainText('<img src="local">')
    note.commit()
    window.reload()
    assert window.statement.textFormat() == Qt.TextFormat.PlainText
    assert window.statement.text() == note.message.toPlainText()
    assert not window.links.isVisible() and not window.files.isVisible()


@pytest.fixture
def saved(workspace):
    example = Path(__file__).resolve().parents[1] / "examples/modules"
    project = shutil.copytree(example, workspace / "modules")
    run_workflow(project, out=project / "run", cache=Cache(workspace / "cache"),
                 select={"method": "median", "window": "5"}, record_impact=True)
    return project / "run"


def test_save_selected_result_directly_to_notebook(book, saved, app, monkeypatch):
    editor = WorkflowWindow.from_path(saved.parent)
    form = ResultsForm(editor, saved)
    form.show()
    form.table.setCurrentIndex(form.table.model().index(0, form.table.model().names.index("rmse")))
    assert form.note.isEnabled()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(book), ""))
    def enter():
        active = app.activeModalWidget()
        active.key.setText("point-3")
        active.submit.click()
    QTimer.singleShot(100, enter)
    window = form.add_observation()
    assert window.isVisible() and window.current == "point-3"
    item = window.entries["point-3"]
    assert "Branch 3" in item["text"] and "median" in item["text"] and "selected" in item["text"]
    assert item["files"] == [{"path": "modules/run/report.json", "kind": "run",
                              "sha256": form.summary["report_sha256"]}]
    assert study_status(book)["status"] == "current"
    window.close()


def test_check_saved_citation(view, saved, workspace):
    file = workspace / "point.json"
    item = cite_result(saved, branch=3, output="rmse")
    file.write_text(json.dumps(item))
    form = CheckCitationForm(view)
    form.citation.setText("point.json")
    form.report.setText(str(saved / "report.json"))
    form.apply()
    assert "Verified" in form.status.text() and "Selected coverage" in form.status.text()
    item["result"]["value"] += 1
    file.write_text(json.dumps(item))
    form.submit.click()
    assert "Mismatch" in form.problem.text() and form.status.text() == ""
    form.report.setText("missing")
    assert form.result_data is None


def test_studio_routes_and_menu(book, monkeypatch):
    calls = []
    monkeypatch.setattr(studio, "open_studio", lambda **kw: calls.append(kw) or 0)
    assert cli.main(["configure", "--study", str(book)]) == 0
    assert calls == [{"study": str(book)}]
    assert studio.main(["--study", str(book)]) == 0 and calls[-1]["study"] == str(book)
    view = StudioWindow("project")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(book), ""))
    window = view.open_study("open")
    assert window.isVisible() and window.current == "q"
    window.close()


def test_reload_during_append_keeps_links_and_reviewed_digests(view, book, workspace):
    view.select("h")
    draft = NoteForm(view, link="supports")
    draft.key.setText("mine")
    draft.message.setPlainText("Same result in trial four.")
    draft.attach(workspace / "one.csv", "dataset")
    original_files = dict(draft.files)
    add_study_entry(book, "other", "claim", "Different trial", contradicts=["h"])
    with pytest.raises(ValueError, match="Reload"):
        draft.commit()
    draft.reload_button.click()
    assert draft.message.toPlainText() == "Same result in trial four."
    assert draft.files == original_files and draft.target.findData("other") >= 0
    assert draft.links["supports"] == ["h"] and not draft.invalid_links
    draft.commit()
    assert [item["id"] for item in inspect_study(book)["entries"]][-2:] == ["other", "mine"]
    assert draft.entry["supports"] == ["h"]


@pytest.mark.parametrize("removed", [True, False])
def test_reload_never_retargets_edited_links_silently(view, book, removed):
    view.select("claim")
    draft = NoteForm(view, link="depends_on")
    draft.message.setPlainText("Repeat the comparison.")
    data = json.loads(book.read_bytes())
    if removed:
        data["entries"].pop()
    else:
        data["entries"][-1]["text"] = "Very different claim"
    book.write_text(json.dumps(data))
    draft.refresh()
    draft.refresh()
    assert draft.invalid_links == {("depends_on", "claim")}
    with pytest.raises(ValueError, match="flagged links"):
        draft.commit()
    draft.drop()
    if not removed:
        draft.link()
    draft.commit()
    assert draft.entry["depends_on"] == ([] if removed else ["claim"])


def test_reload_does_not_refresh_attached_files(view, book, workspace):
    draft = NoteForm(view)
    draft.message.setPlainText("Observed")
    draft.attach(workspace / "one.csv", "dataset")
    (workspace / "one.csv").write_bytes(b"edited")
    draft.refresh()
    with pytest.raises(ValueError, match="attached file changed"):
        draft.commit()
