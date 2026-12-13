"""Drive the module editor with real manifests, public fixtures and subprocesses."""

import json
import os
from pathlib import Path
import shutil
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from praxic import cli, inspect_module, load_module, studio
from praxic._module_forms import EntryForm
from praxic._module_tools import ChecksForm, ExportForm
from praxic._module_window import ManifestForm, ModuleWindow
from praxic._studio_style import apply_style

DECAY = Path(__file__).resolve().parents[1] / "examples/contributions/decay"


def wait_for(check, seconds=18):
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
        QTest.qWait(20)
    assert check()


@pytest.fixture(scope="module")
def app():
    obj = QApplication.instance() or QApplication(["praxic-studio"])
    apply_style(obj)
    return obj


@pytest.fixture
def lab(tmp_path, app, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("PRAXIC_CACHE_DIR", str(tmp_path / "cache"))
    root = shutil.copytree(DECAY, tmp_path / "decay")
    monkeypatch.chdir(tmp_path)
    yield root
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    for window in app.topLevelWidgets():
        if isinstance(window, ChecksForm) and window.runner:
            window.runner.stop()
            wait_for(lambda: window.runner is None)
        if isinstance(window, ModuleWindow):
            window.close()
    app.processEvents()


@pytest.fixture
def editor(lab):
    obj = ModuleWindow.from_path(lab / "modules/decay")
    obj.show()
    QApplication.processEvents()
    return obj


def test_new_module_and_both_cli_routes(lab, monkeypatch):
    opened = []
    monkeypatch.setattr(studio, "open_studio", lambda **args: opened.append(args) or 0)
    assert cli.main(["configure", "--new-module", "one"]) == 0
    assert studio.main(["--module", "two"]) == 0
    assert opened[0]["new_module"] == "one" and opened[1]["module"] == "two"
    window = ModuleWindow.from_path(lab / "new-method", new=True)
    assert window.module.name == "new-method"
    assert window.draft.path.exists() and not window.draft.dirty
    with pytest.raises(ValueError):
        ModuleWindow.from_path(lab / "new-method", new=True)


def test_open_and_validate_are_passive_at_narrow_size(lab):
    script = lab / "modules/decay/solve.py"
    script.write_text("raise RuntimeError('must never execute')")
    files = {f: f.stat().st_mtime_ns for f in lab.rglob("*")}
    editor = ModuleWindow.from_path(script.with_name("module.json"))
    editor.resize(900, 560)
    editor.show()
    editor.validation.click()
    QApplication.processEvents()
    assert "valid" in editor.notice.text() and editor.table.rowCount() == 7
    assert editor.scroll.horizontalScrollBar().maximum() == 0
    assert not editor.draft.dirty and editor.grab().toImage().pixelColor(1, 1).lightness() < 45
    assert files == {f: f.stat().st_mtime_ns for f in lab.rglob("*")}


def test_edit_parameter_save_undo_redo_and_discard(editor):
    row = editor.entries.index(("settings", "steps"))
    editor.table.setCurrentCell(row, 0)
    form = EntryForm(editor, *editor.current())
    form.show()
    form.default.setText("0")
    form.submit.click()
    assert form.isVisible() and form.problem.text() and not editor.draft.dirty
    form.default.setText("7")
    form.submit.click()
    assert not form.isVisible() and editor.module.settings["steps"].default == 7
    assert editor.draft.dirty and not editor.pack_button.isEnabled() and not editor.check_button.isEnabled()
    assert load_module(editor.draft.root).settings["steps"].default == 4
    editor.save_button.click()
    assert not editor.draft.dirty and load_module(editor.draft.root).settings["steps"].default == 7
    editor.undo_button.click()
    assert editor.draft.dirty and editor.module.settings["steps"].default == 4
    editor.redo_button.click()
    assert not editor.draft.dirty and editor.module.settings["steps"].default == 7
    assert editor.current() == ("settings", "steps")
    editor.remove.click()
    assert "steps" not in editor.module.settings
    editor.undo()
    assert not editor.draft.dirty


def test_edit_json_omissions_and_bad_updates(editor):
    original = editor.draft.path.read_bytes()
    form = ManifestForm(editor)
    form.show()
    form.raw.setPlainText('{"name":"a","name":"b"}')
    form.submit.click()
    assert form.isVisible() and "duplicate" in form.problem.text()
    assert not editor.draft.dirty
    form.raw.setPlainText(json.dumps({**editor.draft.data, "x-owner": "methods"}))
    form.submit.click()
    assert editor.draft.dirty and editor.draft.path.read_bytes() == original
    editor.table.selectRow(editor.entries.index(("outputs", "endpoint")))
    editor.remove_entry()
    assert "at least one output" in editor.notice.text()
    assert editor.draft.data["outputs"]["endpoint"]
    assert editor.save()
    assert json.loads(editor.draft.path.read_bytes())["x-owner"] == "methods"


def test_external_manifest_and_close_guard(editor, monkeypatch):
    editor.apply_manifest({**editor.draft.data, "description": "changed"})
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Cancel)
    assert not editor.close() and editor.draft.dirty
    raw = editor.draft.path.read_bytes() + b"\n"
    editor.draft.path.write_bytes(raw)
    assert not editor.save() and editor.draft.path.read_bytes() == raw
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    editor.reload()
    assert not editor.draft.dirty and not editor.past
    editor.draft.path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="Reload"):
        editor.saved_module()


def test_export_binds_the_preview(editor, lab):
    form = ExportForm(editor)
    target = lab / "new.zip"
    form.path.setText(str(target))
    script = editor.draft.root / editor.module.entry
    script.write_bytes(script.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="changed"):
        form.commit()
    assert not target.exists()
    again = ExportForm(editor)
    again.path.setText(str(target))
    again.commit()
    assert again.receipt["sha256"] == inspect_module(target)["archive_sha256"]
    with pytest.raises(ValueError):
        again.commit()


def test_reference_checks_export_and_hold_unchanged(editor, lab, monkeypatch):
    form = ChecksForm(editor, lab / "checks/suite.json")
    form.show()
    assert form.result is None and not (lab.parent / "cache").exists()
    assert "--expect-validation" in form.args
    form.raw.click()
    assert '"expected"' in form.detail.toPlainText()
    form.submit.click()
    wait_for(lambda: not form.runner)
    assert form.result["status"] == "passed" and form.state.text() == "Passed"
    form.table.setCurrentIndex(form.table.model().index(1, 0))
    assert form.measures.model().rowCount() == 2
    assert form.measures.model().index(0, 2).data() == "8"
    out = lab / "evidence.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    form.save.click()
    assert json.loads(out.read_bytes()) == form.result
    out.write_bytes(b"other")
    form.export()
    assert out.read_bytes() == b"other" and form.problem.isVisible()
    form.reject()
    assert not (lab.parent / "cache").exists()


def test_checks_cannot_silently_change_after_review(editor, lab):
    suite = lab / "checks/suite.json"
    form = ChecksForm(editor, suite)
    script = editor.draft.root / editor.module.entry
    script.write_text("from pathlib import Path\nPath('unreviewed').touch()\n")
    form.show()
    form.submit.click()
    wait_for(lambda: not form.runner)
    assert form.result["status"] == "invalid" and "no cases executed" in form.problem.text()
    assert not list(lab.rglob("unreviewed"))


def test_wrong_module_suite_rejected(lab):
    other = shutil.copytree(lab / "modules/decay", lab / "other")
    editor = ModuleWindow.from_path(other)
    with pytest.raises(ValueError, match="different module"):
        ChecksForm(editor, lab / "checks/suite.json")


@pytest.mark.parametrize("stop", [False, True])
def test_interrupt_checks_reaps_trusted_program(editor, lab, stop):
    script = editor.draft.root / editor.module.entry
    marker = lab / "pid"
    script.write_text(f"""import os, signal, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path({str(marker)!r}).write_text(str(os.getpid()))
time.sleep(30)
""")
    form = ChecksForm(editor, lab / "checks/suite.json")
    form.show()
    form.timeout.setText("20" if stop else "2")
    form.submit.click()
    wait_for(marker.exists)
    form.reject()
    assert form.isVisible()
    if stop:
        form.stop.click()
    wait_for(lambda: form.runner is None)
    assert form.result["status"] == "cancelled"
    assert form.result["error"] == ("Cancelled" if stop else "Time limit reached")
    assert not Path("/proc", marker.read_text()).exists()
    form.reject()


def test_double_click_dispatches_the_correct_editor(editor):
    observed = []

    def dismiss():
        form = QApplication.activeModalWidget()
        observed.append((form.section, form.original))
        form.reject()

    editor.table.selectRow(0)
    QTimer.singleShot(0, dismiss)
    editor.table.cellDoubleClicked.emit(0, 0)
    assert observed == [editor.entries[0]]


def test_source_checks_without_execution_and_keeps_bytes(editor, lab, monkeypatch):
    from praxic._module_source import SourceForm

    script = editor.draft.root / editor.module.entry
    marker = lab / "should-not-run"
    script.write_bytes(f"# α\u00a0β\r\nfrom pathlib import Path\r\nPath({str(marker)!r}).touch()\r\n".encode())
    before = script.read_bytes()
    form = SourceForm(editor, script.name)
    form.show()
    assert not form.source.dirty
    assert form.check() and not marker.exists()
    form.search.setText("touch")
    form.find()
    assert form.code.textCursor().selectedText() == "touch"
    form.code.setPlainText("if True:\n")
    form.submit.click()
    assert form.isVisible() and form.problem.text()
    assert script.read_bytes() == before and not marker.exists()
    form.code.setPlainText(before.decode().replace("\r\n", "\n") + "# preserved\n")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Cancel)
    form.reject()
    assert form.isVisible() and form.source.dirty
    form.submit.click()
    assert not form.isVisible() and form.saved
    assert script.read_bytes() == before + b"# preserved\r\n" and not marker.exists()


def test_source_save_conflict_keeps_edits(editor, lab, monkeypatch):
    from praxic._module_source import SourceForm

    form = SourceForm(editor, editor.module.entry)
    form.show()
    form.code.setPlainText("print(1)\n")
    form.source.path.write_text("print(2)\n")
    form.submit.click()
    assert form.isVisible() and form.problem.text()
    assert form.source.path.read_text() == "print(2)\n"
    assert form.code.contents() == "print(1)\n"
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    form.reject()
    assert not form.isVisible()


def test_source_menu_tracks_current_module_and_undo(editor, lab):
    from praxic._module_source import SourceForm

    helper = editor.draft.root / "shared.py"
    helper.write_text("x = 0\n")
    editor.apply_manifest({**editor.draft.data, "code": ["shared.py"]})
    assert not editor.sources.isEnabled()
    editor.undo()
    assert len(editor.sources.menu().actions()) == 1
    editor.redo()
    assert editor.save()
    assert len(editor.sources.menu().actions()) == 2

    def change():
        form = QApplication.activeModalWidget()
        assert isinstance(form, SourceForm)
        form.code.setPlainText("x = 1\n")
        form.submit.click()

    QTimer.singleShot(0, change)
    editor.sources.menu().actions()[1].trigger()
    assert helper.read_text() == "x = 1\n"
    assert "Saved shared.py" in editor.notice.text()
