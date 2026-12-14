"""Exercise the actual optional Qt editor offscreen, including the saved files."""

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from praxic._studio import StudioWindow, apply_style
from praxic.config import FIELDS, load_config, new_config, read_config, save_config
from praxic.doctor import diagnose
from praxic.presets import preset_catalog


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication(["praxic-studio"])
    apply_style(app)
    return app


@pytest.fixture
def window(tmp_path, app, monkeypatch):
    monkeypatch.chdir(tmp_path)
    paths = {"project": tmp_path / "praxic.json", "machine": tmp_path / "preferences/config.json"}
    widget = StudioWindow(paths=paths, env={}, diagnostics=diagnose(cache_dir=tmp_path))
    widget.show()
    app.processEvents()
    yield widget
    widget.revert()
    widget.close()
    app.processEvents()


def click(btn):
    QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def type_into(ctrl, value):
    ctrl.setFocus()
    ctrl.selectAll()
    QTest.keyClicks(ctrl, value)
    QApplication.processEvents()


def choose(row, value):
    ctrl = row.control
    index = ctrl.findData(value)
    assert index > 0
    ctrl.setFocus()
    QTest.keyClick(ctrl, Qt.Key.Key_Home)
    for _ in range(index):
        QTest.keyClick(ctrl, Qt.Key.Key_Down)
    assert ctrl.currentData() == value


def test_dark_no_writes_and_complete_field_access(window, app):
    assert app.palette().color(QPalette.ColorRole.Window).name() == "#101417"
    assert window.grab().toImage().pixelColor(1, 1).lightness() < 45
    assert not list(Path.cwd().iterdir())
    window.resize(780, 540)
    app.processEvents()
    fields = set()
    for scope in ("project", "machine"):
        click(window.scopes[scope])
        assert window.scope == scope
        for key, nav in window.navigation.items():
            click(nav)
            assert window.page == key
            assert window.scroll.horizontalScrollBar().maximum() == 0, (key, scope)
            assert nav.geometry().bottom() < window.sidebar.height()
            for field, row in window.rows.items():
                fields.add(field)
                assert row.control.accessibleName() and row.control.accessibleDescription()
                if scope == "project":
                    assert not field.startswith("machine.")
    assert fields == FIELDS.keys()
    assert not list(Path.cwd().iterdir())


def test_preset_settings(window):
    click(window.navigation["setup"])
    for slug, preset in preset_catalog().items():
        choose(window.rows["preset"], slug)
        for role, metric in preset["metrics"].items():
            column, unit, _ = window.metric_labels[role]
            assert (column.text(), unit.text()) == (metric["column"], metric["unit"])
        click(window.save_button)
        assert read_config(window.paths["project"])[0]["preset"] == slug


def test_settings_edit_cap_provenance_and_keyboard_save(window):
    click(window.scopes["machine"])
    click(window.navigation["execution"])
    type_into(window.rows["machine.max_cores"].control, "2")
    type_into(window.rows["machine.resource_pool"].control, "~/queues/shared")
    click(window.save_button)
    assert not window.dirty and window.paths["machine"].exists()
    click(window.scopes["project"])
    type_into(window.rows["execution.cores"].control, "16")
    assert "Limited to 2" in window.rows["execution.cores"].hint.text()
    choose(window.rows["execution.lazy"], True)
    choose(window.rows["execution.continue_on_error"], False)
    click(window.navigation["setup"])
    choose(window.rows["profile"], "research")
    choose(window.rows["preset"], "signal-processing")
    assert window.metric_labels["quality"][0].text() == "snr"
    QTest.keyClick(window, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert not window.dirty
    saved = load_config(**window.paths, env={})
    assert saved.cores() == 2 and saved.portable()["execution"]["cores"] == 16
    assert saved.get("machine.resource_pool") == "~/queues/shared" and "machine" not in saved.portable()
    assert saved.get("execution.continue_on_error") is False
    assert saved.get("execution.lazy") and saved.get("cache.verify_hashes")
    click(window.navigation["effective"])
    type_into(window.search, "max_cores")
    shown = [i for i in range(window.table.rowCount()) if not window.table.isRowHidden(i)]
    assert {window.table.item(i, 0).text() for i in shown} == {"machine.max_cores", "execution.cores"}


def test_invalid_and_reset_revert(window):
    click(window.navigation["execution"])
    row = window.rows["execution.cores"]
    type_into(row.control, "-2")
    assert window.errors and not window.save_button.isEnabled() and window.dirty
    click(window.navigation["setup"])
    assert window.page == "execution" and row.control.hasFocus()
    click(row.reset)
    assert not row.control.text() and not window.dirty and not window.errors
    type_into(row.control, "12")
    click(window.revert_button)
    assert not window.rows["execution.cores"].control.text() and not window.dirty
    assert not window.paths["project"].exists()


def test_unsaved_guard_and_reloading_an_external_edit(window, monkeypatch):
    choose(window.rows["profile"], "development")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Cancel)
    click(window.scopes["machine"])
    assert window.dirty and window.scope == "project" and window.scopes["project"].isChecked()
    assert not window.close()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Save)
    click(window.scopes["machine"])
    assert window.scope == "machine" and read_config(window.paths["project"])[0]["profile"] == "development"
    click(window.scopes["project"])
    choose(window.rows["profile"], "hpc")
    path = window.paths["project"]
    save_config(path, new_config(profile="publication"), expected_sha256=read_config(path)[1])
    click(window.save_button)
    assert "changed" in window.notice.text() and window.dirty
    assert read_config(path)[0]["profile"] == "publication"
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    click(window.reload_button)
    assert window.draft["profile"] == "publication" and not window.dirty


def test_export_and_import_as_draft(window, tmp_path, monkeypatch):
    choose(window.rows["profile"], "publication")
    exported = tmp_path / "shared.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(exported), ""))
    click(window.export_button)
    assert read_config(exported)[0] == new_config(profile="publication")
    click(window.revert_button)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(exported), ""))
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().submit.click())
    click(window.import_button)
    assert window.dirty and not window.paths["project"].exists()
    assert window.draft == new_config(profile="publication")
    click(window.save_button)
    assert read_config(window.paths["project"])[0] == window.draft


def test_example_to_review(window, tmp_path, monkeypatch):
    dest = tmp_path / "sample"
    choose(window.rows["preset"], "optimization")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(dest), ""))
    click(window.example_button)
    assert window.page == "review"
    assert json.loads((dest / "preset.json").read_bytes())["title"] == "Optimization"
    click(window.generate_button)
    raw = (dest / "review.html").read_bytes()
    assert b"color-scheme:only dark" in raw
    assert window.review_result["status"] == "comparable"
    click(window.generate_button)
    assert window.notice.property("severity") == "error"
    assert (dest / "review.html").read_bytes() == raw
    assert window.dirty and not window.paths["project"].exists()


def test_settings_preview_machine_limits_and_guarded_save(window, tmp_path, monkeypatch):
    from praxic._studio_compare import ImportForm

    machine = new_config("machine")
    machine["machine"] = {"max_cores": 1}
    save_config(window.paths["machine"], machine)
    window.reload()
    proposal = tmp_path / "proposal.json"
    shared = new_config(profile="publication")
    shared["execution"] = {"cores": 12}
    save_config(proposal, shared)
    preview = ImportForm(window, proposal)
    preview.show()
    assert preview.diff["effective"]["execution.cores"]["after"] == 1
    assert "Requested 12" in preview.note.text() and "execution.cores" in preview.detail.text()
    assert not window.dirty
    proposal.write_bytes(proposal.read_bytes() + b"\n")
    click(preview.submit)
    assert preview.isVisible() and "changed" in preview.problem.text()
    click(preview.cancel)
    assert not window.dirty and not window.paths["project"].exists()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(proposal), ""))
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().submit.click())
    click(window.import_button)
    assert window.draft["execution"]["cores"] == 12
    local = window.paths["machine"]
    local.write_bytes(local.read_bytes() + b"\n")
    assert not window.save_changes()
    assert "Machine settings changed" in window.notice.text()
    assert not window.paths["project"].exists()


def test_preview_does_not_replace_unsaved_edits_on_cancel(window, tmp_path, monkeypatch):
    proposal = tmp_path / "other.json"
    save_config(proposal, new_config(profile="publication"))
    choose(window.rows["profile"], "research")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(proposal), ""))
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().cancel.click())
    click(window.import_button)
    assert window.dirty and window.draft["profile"] == "research"
    assert not window.paths["project"].exists()


def test_closing_settings_during_probe_drops_late_result(app, tmp_path, monkeypatch):
    from threading import Event
    from PySide6.QtCore import QThreadPool
    from praxic import _studio

    started, release = Event(), Event()

    def delayed(cache_dir):
        started.set()
        release.wait(5)
        return "late diagnostic"

    monkeypatch.setattr(_studio, "diagnose", delayed)
    paths = {"project": tmp_path / "praxic.json", "machine": tmp_path / "config.json"}
    window = StudioWindow(paths=paths, env={})
    window.show()
    probe = window.probe
    seen = []
    probe.signals.ready.connect(seen.append)
    try:
        assert started.wait(3)
        window.close()
        assert probe.cancelled.is_set()
    finally:
        release.set()
        assert QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()
    assert seen == []


def test_wslg_prefers_xwayland_unless_overridden(monkeypatch):
    from praxic._studio import _studio_args

    monkeypatch.setattr(Path, "is_dir", lambda path: str(path) == "/mnt/wslg")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    assert _studio_args() == ["praxic-studio", "-platform", "xcb;wayland"]
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland")
    assert _studio_args() == ["praxic-studio"]
