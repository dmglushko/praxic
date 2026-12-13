"""Offscreen study sharing against real notebooks and archives."""

import hashlib
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow

from praxic import study_exchange as exchange
from praxic._studio_style import apply_style
from praxic._study_share import StudyMergeForm, StudyPackForm, StudyRestoreForm
from praxic.study import add_study_entry, create_study


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    apply_style(app)
    return app


@pytest.fixture
def owner(app, tmp_path):
    window = QMainWindow()
    window.path = book = tmp_path / "cooling.json"
    create_study(book, "<b>Cooling</b>")
    add_study_entry(book, "target", "hypothesis", "All trials pass")
    (tmp_path / "other.json").write_bytes(book.read_bytes())
    (tmp_path / "data").write_bytes(b"7")
    (tmp_path / "code.py").write_text("raise AssertionError()")
    add_study_entry(book, "trial", "observation", "<img src='x'>", supports=["target"],
                    files=[("code", "code.py"), ("dataset", "data")])
    window.revision = hashlib.sha256(book.read_bytes()).hexdigest()
    yield window
    window.close()
    window.deleteLater()
    app.processEvents()


def test_metadata_only(owner, tmp_path):
    (tmp_path / "data").unlink()
    form = StudyPackForm(owner)
    assert form.preview == exchange.study_inventory(owner.path)
    assert "<img src='x'>" in form.review.toPlainText()
    assert "missing" in form.review.toPlainText()
    assert not form.files.item(1).flags() & Qt.ItemFlag.ItemIsEnabled
    form.submit.click()
    assert form.result() == QDialog.DialogCode.Accepted
    assert form.destination == tmp_path / "cooling.pack"
    assert form.result_data == exchange.inspect_study_pack(form.destination)
    assert not any(item["included"] for item in form.result_data["files"])


def test_select_preview_and_pack(owner, app, tmp_path):
    form = StudyPackForm(owner)
    form.resize(440, 340)
    form.show()
    app.processEvents()
    assert form.scroll.verticalScrollBar().maximum() > 0
    form.files.setCurrentRow(0)
    QTest.keyClick(form.files, Qt.Key.Key_Space)
    assert not form.submit.isEnabled() and form.preview is None
    form.refresh.click()
    assert form.preview == exchange.study_inventory(owner.path, include=["code.py"])
    (tmp_path / "data").write_bytes(b"8")
    form.submit.click()
    assert "inventory changed" in form.problem.text()
    assert not (tmp_path / "cooling.pack").exists()
    form.refresh.click()
    form.submit.click()
    assert form.result() == QDialog.DialogCode.Accepted
    assert form.result_data == exchange.study_inventory(owner.path, include=["code.py"])
    assert form.result_data["source_status"]["trial"]["status"] == "stale"


@pytest.mark.parametrize("pack", [True, False])
def test_open_revision_required(owner, tmp_path, pack):
    form = StudyPackForm(owner) if pack else StudyMergeForm(owner, tmp_path / "other.json")
    add_study_entry(owner.path, "new", "claim", "Changed on disk")
    form.submit.click()
    assert form.destination is None
    form.refresh.click()
    assert not form.submit.isEnabled() and "Reload" in form.problem.text()
    owner.revision = hashlib.sha256(owner.path.read_bytes()).hexdigest()
    form.refresh.click()
    assert form.submit.isEnabled()
    owner.revision = "0" * 64
    form.submit.click()
    assert "Reload" in form.problem.text() and form.result_data is None


def test_merge_preview_and_stale_result(owner, tmp_path):
    other = tmp_path / "other.json"
    form = StudyMergeForm(owner, other)
    add_study_entry(other, "repeat", "question", "Repeat?")
    form.submit.click()
    assert "Stale" in form.problem.text()
    assert not (tmp_path / "cooling-merged.json").exists()
    form.refresh.click()
    assert form.preview["identical"] == ["target"]
    assert form.preview["right_only"] == ["repeat"]
    assert "trial" in form.review.toPlainText()
    (tmp_path / "data").unlink()
    form.submit.click()
    assert form.result() == QDialog.DialogCode.Accepted
    assert form.destination == tmp_path / "cooling-merged.json"
    assert form.destination.exists()
    assert form.result_data["evidence_status"] == "stale"
    assert form.result_data["changes"] == [{"entry_id": "trial", "path": "data", "reason": "missing"}]


def test_conflict_blocks_merge(owner, tmp_path):
    other = tmp_path / "other.json"
    add_study_entry(other, "trial", "observation", "Failed")
    form = StudyMergeForm(owner, other)
    assert "Conflicting entry ID trial" in form.review.toPlainText()
    assert not form.submit.isEnabled()
    form.apply()
    assert form.destination is None


def test_restore_preview_swap_and_existing_destination(owner, tmp_path):
    archive = tmp_path / "notes.pack"
    expected = exchange.pack_study(owner.path, archive, include=["code.py"])
    parent = QMainWindow()
    form = StudyRestoreForm(parent, archive)
    assert form.preview == expected
    assert "Included   code.py" in form.review.toPlainText()
    assert "Omitted   data" in form.review.toPlainText()
    new = tmp_path / "replacement"
    exchange.pack_study(owner.path, new)
    new.replace(archive)
    form.submit.click()
    assert "archive changed" in form.problem.text()
    assert not (tmp_path / "notes-restored").exists()
    form.refresh.click()
    form.output.setText(str(tmp_path))
    form.submit.click()
    assert form.destination is None
    form.output.setText(str(tmp_path / "received"))
    form.submit.click()
    assert form.result() == QDialog.DialogCode.Accepted
    assert form.destination == tmp_path / "received/study.json"
    assert list(form.destination.parent.iterdir()) == [form.destination]
    assert form.result_data == exchange.inspect_study_pack(archive)


def test_restore_uses_verified_copy(owner, tmp_path, monkeypatch):
    archive = tmp_path / "notes.pack"
    expected = exchange.pack_study(owner.path, archive, include=["data"])
    form = StudyRestoreForm(owner, archive)
    restore = exchange.restore_study

    def swap_then_restore(source, destination):
        archive.write_bytes(b"invalid")
        return restore(source, destination)

    monkeypatch.setattr(exchange, "restore_study", swap_then_restore)
    form.submit.click()
    assert form.result_data == expected
    assert (form.destination.parent / "data").read_bytes() == b"7"
    invalid = StudyRestoreForm(owner, archive)
    assert invalid.preview is None and not invalid.submit.isEnabled()


def test_relative_destinations_next_to_source(owner, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    pack = StudyPackForm(owner)
    pack.output.setText("shared.pack")
    pack.apply()
    assert pack.destination == tmp_path / "shared.pack" and pack.destination.is_file()
    restore = StudyRestoreForm(owner, pack.destination)
    restore.output.setText("restored")
    restore.apply()
    assert restore.destination == tmp_path / "restored/study.json"
    merge = StudyMergeForm(owner, restore.destination)
    merge.output.setText("merged.json")
    merge.apply()
    assert merge.destination == tmp_path / "merged.json"
    assert merge.result_data["evidence_status"] == "current"
    assert not list(elsewhere.iterdir())


def test_share_selected_note_with_or_without_incoming_observations(owner, tmp_path):
    from praxic._study_window import StudyWindow
    from praxic.workspace import scan_workspace

    add_study_entry(owner.path, "failed", "observation", "One failure", contradicts=["target"])
    window = StudyWindow.from_path(owner.path)
    window.select("target")
    form = StudyPackForm(window)
    form.files.item(0).setCheckState(Qt.CheckState.Checked)
    form.selector.setCurrentIndex(1)
    assert form.preview["selected"] == ["target"]
    assert form.files.count() == 0 and not form.scope.isHidden()
    assert "One failure" not in form.review.toPlainText()
    form.selector.setCurrentIndex(2)
    assert form.preview["selected"] == ["failed", "target", "trial"]
    assert not any(file["included"] for file in form.preview["files"])
    assert "One failure" in form.review.toPlainText() and form.scope.isHidden()
    form.selector.setCurrentIndex(1)
    form.submit.click()
    restore = StudyRestoreForm(window, form.destination)
    assert not restore.scope.isHidden()
    restore.submit.click()
    received = StudyWindow.from_path(restore.destination)
    received.check()
    assert not received.scope.isHidden()
    assert received.current == "target"
    assert not StudyMergeForm(window, restore.destination).scope.isHidden()
    item, = scan_workspace(restore.destination.parent)["items"]
    assert item["kind"] == "study" and item["scope"] == "excerpt"
    window.close()
    received.close()
