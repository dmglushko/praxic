"""Offscreen interaction tests with real drafts, local execution and review."""

import json
import os
import shutil
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from praxic import WorkflowDraft, WorkflowError, compare_reproduction, create_project
from praxic._studio import StudioWindow, apply_style
from praxic._workflow_forms import AddFile, ChooseResult, LabelForm, SettingForm
from praxic._workflow_results import ImpactForm, ResultsForm
from praxic._workflow_run import PlanForm, RunForm, settings_for
from praxic._workflow_window import WorkflowWindow
from praxic.config import new_config, save_config
from praxic.doctor import diagnose

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/modules"


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication(["praxic-studio"])
    apply_style(app)
    return app


@pytest.fixture(autouse=True)
def workspace(tmp_path, app, monkeypatch):
    for key in list(os.environ):
        if key.startswith("PRAXIC_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)
    root = shutil.copytree(EXAMPLE, tmp_path / "signal-study")
    yield root
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    for window in app.topLevelWidgets():
        if isinstance(window, (StudioWindow, WorkflowWindow)) and window.isVisible():
            if getattr(window, "runner", None):
                window.stop()
                wait_for(lambda: window.runner is None)
            window.close()
    app.processEvents()


def wait_for(predicate, seconds=15):
    until = time.monotonic() + seconds
    while not predicate() and time.monotonic() < until:
        QTest.qWait(20)
    assert predicate()


@pytest.fixture
def editor(workspace):
    window = WorkflowWindow.from_path(workspace)
    window.show()
    QApplication.processEvents()
    return window


def click(btn):
    QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def modal(control, kind, edit):
    failures = []

    def drive():
        form = QApplication.activeModalWidget()
        try:
            assert isinstance(form, kind)
            edit(form)
        except Exception as exc:
            failures.append(exc)
        finally:
            if form and form.isVisible():
                form.reject()

    QTimer.singleShot(0, drive)
    click(control)
    if failures:
        raise failures[0]


def choose(combo, key):
    index = combo.findData(key)
    assert index >= 0
    combo.setCurrentIndex(index)
    combo.activated.emit(index)
    QApplication.processEvents()


def test_studio_preset_creates_a_runnable_project_without_execution(tmp_path, monkeypatch):
    w = StudioWindow(diagnostics=diagnose(cache_dir=tmp_path))
    w.show()
    for setting, key in (("profile", "research"), ("preset", "optimization")):
        combo = w.rows[setting].control
        combo.setCurrentIndex(combo.findData(key))
    root = tmp_path / "optim"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(root), ""))
    click(w.new_button)
    editor = next(t for t in QApplication.topLevelWidgets()
                  if isinstance(t, WorkflowWindow) and t.isVisible() and t.draft.root == root)
    assert editor.draft.validate().branches == 4
    doc = json.loads((root / "praxic.json").read_text())
    assert doc["preset"] == "optimization" and doc["profile"] == "research"
    assert not (root / ".praxic_cache").exists()
    assert not (tmp_path / "praxic.json").exists()
    click(w.new_button)
    assert w.notice.property("severity") == "error"
    w.revert()
    w.close()
    assert editor.isVisible()


def test_passive_open_select_plan_and_resize(editor, workspace):
    marker = workspace / "side-effect"
    (workspace / "smooth/smooth.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    editor.reload()
    editor.resize(840, 550)
    QApplication.processEvents()
    assert editor.grab().toImage().pixelColor(1, 1).lightness() < 45
    for name in ("inputs.clean", "smooth", "score", ""):
        choose(editor.inspector.picker, name)
        assert editor.selected == name
        assert editor.inspector.scroll.horizontalScrollBar().maximum() == 0
    modal(editor.plan_button, PlanForm, lambda dialog: dialog.submit.click())
    assert not marker.exists() and not (workspace / ".praxic_cache").exists()
    assert not editor.dirty


def test_edit_parameter_reject_bad_edit_and_undo_across_save(editor, workspace):
    def edit(dialog):
        assert dialog.mode.currentData() == "sweep"
        dialog.values.setPlainText("0\n5")
        dialog.submit.click()
        assert dialog.problem.isVisible() and not editor.dirty
        dialog.values.setPlainText("1\n5")
        dialog.submit.click()

    modal(editor.inspector.controls["setting", "window"], SettingForm, edit)
    assert editor.dirty and editor.draft.validate().branches == 4
    click(editor.run_button)
    assert "Save" in editor.notice.text() and editor.runner is None
    click(editor.save_button)
    assert not editor.dirty and WorkflowDraft.open(workspace).validate().branches == 4
    click(editor.undo_button)
    assert editor.dirty and editor.draft.validate().branches == 6
    click(editor.redo_button)
    assert not editor.dirty
    editor.undo()
    assert editor.save()
    assert WorkflowDraft.open(workspace).validate().branches == 6


def test_disconnect_reconnect_and_fixed_value(editor, workspace):
    choose(editor.inspector.controls["port", "signal"], "")
    assert editor.dirty and not editor.save()
    assert "signal" in editor.notice.text()
    assert WorkflowDraft.open(workspace).validate().branches == 6
    choose(editor.inspector.controls["port", "signal"], "inputs.clean")

    def fixed(form):
        choose(form.mode, "value")
        choose(form.single, "mean")
        form.submit.click()

    modal(editor.inspector.controls["setting", "method"], SettingForm, fixed)
    assert editor.draft.validate().branches == 3
    assert editor.save()
    assert WorkflowDraft.open(workspace).data["nodes"]["smooth"]["inputs"]["signal"] == "inputs.clean"
    editor.select("inputs.clean")
    click(editor.inspector.controls["remove"])
    assert "feeds" in editor.notice.text()
    assert (workspace / "data/clean.csv").is_file()


def test_blank_workflow_real_forms_and_aliases(workspace):
    with pytest.raises(WorkflowError):
        WorkflowWindow.from_path(workspace, blank=True)
    (workspace / "workflow.json").unlink()
    window = WorkflowWindow.from_path(workspace, blank=True)
    window.show()
    assert not window.save()

    def module(f):
        f.path.setText("smooth/module.json")
        f.name.setText("method")
        f.submit.click()

    def file(f):
        f.path.setText("data/signal.csv")
        f.name.setText("observations")
        f.kind.setEditText("table/csv/series")
        f.submit.click()

    modal(window.module_button, AddFile, module)
    modal(window.input_button, AddFile, file)
    window.select("method")
    choose(window.inspector.controls["port", "signal"], "inputs.observations")
    modal(window.inspector.controls["record", "method.smoothed"], ChooseResult, lambda f: f.submit.click())
    window.select("")

    def label(f):
        f.name.setText("seed")
        choose(f.kind, "int")
        f.value.setText("13")
        f.submit.click()

    modal(window.inspector.controls["label"], LabelForm, label)
    assert window.save()
    doc = WorkflowDraft.open(workspace).data
    assert doc["artifacts"] == {"smoothed": "method.smoothed"}
    assert doc["labels"] == {"seed": 13}
    window.select("method")
    click(window.inspector.controls["drop", "smoothed"])
    assert not window.save()
    click(window.inspector.controls["remove"])
    assert not window.draft.modules and (workspace / "smooth/module.json").is_file()


def test_reload_conflict_and_close_guard(editor, workspace, monkeypatch):
    editor.modify("set_setting", "smooth", "window", 3)
    path = workspace / "workflow.json"
    changed = path.read_bytes() + b"\n"
    path.write_bytes(changed)
    assert not editor.save() and path.read_bytes() == changed
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Cancel)
    assert not editor.close() and editor.dirty
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    editor.reload()
    assert not editor.dirty and not editor.history and editor.draft.validate().branches == 6


def test_settings_are_relative_to_workflow(workspace, tmp_path, monkeypatch):
    save_config(tmp_path / "praxic.json", new_config(profile="publication"))
    assert settings_for(workspace).get("profile") == "quick"
    save_config(workspace / "praxic.json", new_config(profile="research"))
    assert settings_for(workspace).get("profile") == "research"
    monkeypatch.setenv("PRAXIC_NO_CONFIG", "1")
    assert settings_for(workspace).get("profile") == "quick"
    monkeypatch.delenv("PRAXIC_NO_CONFIG")
    monkeypatch.setenv("PRAXIC_CONFIG", "../praxic.json")
    assert settings_for(workspace).get("profile") == "publication"


def submit_run(editor, budget, cores=1):
    def run(f):
        f.limit.setText(str(budget))
        f.cores.setText(str(cores))
        f.submit.click()
        assert not f.isVisible(), f.problem.text()

    modal(editor.run_button, RunForm, run)
    assert editor.runner and not editor.module_button.isEnabled() and not editor.run_button.isEnabled()
    wait_for(lambda: editor.runner is None)
    return editor.result


def test_local_run_reuse_changes_and_html(editor, workspace, monkeypatch):
    cold = submit_run(editor, 12, 2)
    assert cold["status"] == "ok" and cold["cache_misses"] == 11
    # Both window-one branches score identical bytes. The second can join
    # the active request or see its result in the cache after publication.
    assert cold["reused"] + cold["cache_hits"] == 1
    run = editor.last_run
    scores = [b["stages"][1] for b in json.loads((run / "report.json").read_bytes())["branches"]
              if b["choices"]["window"] == "1"]
    assert len(scores) == 2 and scores[0]["request_key"] == scores[1]["request_key"]
    assert sum(stage["status"] == "MISS" for stage in scores) == 1
    snapshot = run / "workflow-snapshot.json"
    assert cold["snapshot_id"] == json.loads(snapshot.read_bytes())["id"]
    assert editor.impact_button.isVisible() and editor.results_button.isVisible()
    result = submit_run(editor, 0)
    assert result["cache_hits"] == 12 and result["cache_misses"] == 0
    assert compare_reproduction(run, editor.last_run)["status"] == "match"
    dest = run / "review.html"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(dest), ""))

    def export(f):
        assert f.table.model().rowCount() == 6
        f.table.setCurrentIndex(f.table.model().index(0, 5))
        assert "rmse" in f.detail.text()
        f.export.click()
        assert f.review["status"] == "comparable"
        assert b"color-scheme:only dark" in dest.read_bytes()
        f.export.click()
        assert f.problem.isVisible() and not f.open_file.isVisible()

    modal(editor.results_button, ResultsForm, export)
    helper = workspace / "smooth/series.py"
    helper.write_text(helper.read_text() + "\n# local edit\n")
    impact = ImpactForm(editor, snapshot)
    assert impact.report["direct"] == {"smooth": ["code"]} and impact.report["downstream"] == ["score"]
    after = submit_run(editor, 6)
    assert after["cache_misses"] == 6 and after["cache_hits"] == 6
    assert compare_reproduction(run, editor.last_run)["status"] == "match"


def test_reject_stale_declaration_and_cold_zero(editor, workspace):
    declined = submit_run(editor, 0)
    assert declined["status"] == "budget_exceeded" and not editor.last_run
    assert not editor.run_directory.exists()
    module = workspace / "smooth/module.json"
    module.write_text(module.read_text() + "\n")
    click(editor.run_button)
    assert not editor.runner and "manifest changed" in editor.notice.text()


def test_cancellation_keeps_window_alive_and_terminates_stage(tmp_path):
    root = tmp_path / "cancel"
    create_project(root, preset="numerical-simulation")
    stage = root / "experiment/experiment.py"
    marker = root / "was-started"
    stage.write_text("import os, time\nfrom pathlib import Path\n"
                     f"Path({str(marker)!r}).write_text(str(os.getpid()))\ntime.sleep(25)\n")
    window = WorkflowWindow.from_path(root)
    window.show()
    window.start_run(root / "output", 1, 4, 20)
    wait_for(lambda: marker.is_file() and bool(marker.read_text()))
    pid = int(marker.read_text())
    assert not window.close()
    click(window.stop_button)
    wait_for(lambda: not window.runner)
    assert window.result["status"] == "cancelled"
    wait_for(lambda: not Path(f"/proc/{pid}").exists())
    assert window.close()


def test_settings_changed_after_confirmation_requires_a_new_plan(editor, workspace):
    path = workspace / "praxic.json"
    save_config(path, {**new_config(profile="quick"), "execution": {"max_branches": 1}})
    confirm = RunForm(editor, editor.draft.validate())
    confirm.show()
    original = confirm.settings.fingerprint()
    path.write_text(json.dumps(new_config(profile="publication")))
    confirm.submit.click()
    assert confirm.isVisible() and "settings changed" in confirm.problem.text()
    assert not editor.runner and not (workspace / "runs").exists()
    confirm.reject()
    # Check the race between the dialog and the command independently.
    editor.start_run(workspace / "out", 1, 12, 10, settings_id=original)
    wait_for(lambda: editor.runner is None)
    assert editor.result["status"] == "error" and "settings changed" in editor.result["error"]
    assert not (workspace / "out").exists() and not (workspace / ".praxic_cache").exists()


def test_refusal_clears_previous_result_controls(editor, workspace):
    assert submit_run(editor, 12)["status"] == "ok"
    original = editor.last_run
    (workspace / "smooth/series.py").write_text("# new source\n")
    assert submit_run(editor, 0)["status"] == "budget_exceeded"
    assert (original / "report.json").is_file()
    assert not editor.last_run and not editor.results_button.isVisible() and not editor.impact_button.isVisible()


def test_input_drift_is_still_incomplete_after_reopening_and_html(editor, workspace, monkeypatch):
    stage = workspace / "score/score.py"
    with stage.open("a") as stream:
        stream.write("\nwith open('smooth/series.py', 'a') as out:\n    out.write('\\n# drift\\n')\n")
    assert submit_run(editor, 12)["status"] == "changed"
    assert editor.last_run and not (editor.last_run / "workflow-snapshot.json").exists()
    editor.reload()
    form = ResultsForm(editor, editor.last_run)
    assert form.summary["status"] == "incomplete"
    assert "changed during execution" in " ".join(form.summary["issues"])
    dest = workspace / "drift.html"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(dest), ""))
    form.create()
    assert form.review["status"] == "incomplete"
    assert "changed during execution" in " ".join(form.review["issues"])
    assert dest.is_file()


def test_handoff_requires_verified_inputs_and_refuses_a_changed_preview(editor, workspace, monkeypatch):
    from praxic._workflow_handoff import PackForm, RestoreForm

    share = PackForm(editor)
    share.show()
    assert not share.options["include_inputs"].currentData() and not share.options["protocol"].currentData()
    assert not any(f["included"] for f in share.inventory["files"] if f["role"] == "input")
    choose(share.options["protocol"], True)
    source = workspace / "data/signal.csv"
    source.write_text(source.read_text() + "\n")
    share.submit.click()
    assert share.isVisible() and "changed after preview" in share.problem.text()
    assert not share.output().exists()
    share.refresh()
    share.submit.click()
    assert not share.isVisible() and share.output().is_file()

    restore = RestoreForm(editor, share.output())
    restore.show()
    assert not restore.submit.isEnabled()
    raw = workspace / "data" / "signal.csv"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(raw), ""))
    restore.pick.click()
    restore.pick.click()
    assert restore.submit.isEnabled()
    restore.submit.click()
    assert "mismatch" in restore.problem.text()
    assert not restore.output().exists()
    raw = workspace / "data/clean.csv"
    choose(restore.inputs, "clean")
    restore.pick.click()
    restore.submit.click()
    assert restore.restored.is_dir()
    assert (restore.restored / "review.json").is_file()
    assert WorkflowDraft.open(restore.restored).validate().branches == 6
    assert not (restore.restored / ".praxic_cache").exists()


def test_restore_complete_project_from_settings(tmp_path, monkeypatch):
    from praxic._workflow_handoff import PackForm, RestoreForm

    root = tmp_path / "source"
    create_project(root, preset="signal-processing", profile="publication")
    window = WorkflowWindow.from_path(root)
    form = PackForm(window)
    for combo in form.options.values():
        choose(combo, True)
    form.submit.click()
    assert form.output().is_file()
    studio = StudioWindow(diagnostics=diagnose(cache_dir=tmp_path))
    studio.show()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(form.output()), ""))

    def restore(f):
        assert not f.required
        f.submit.click()

    action = next(a for a in studio.workflows_button.menu().actions() if a.text() == "Restore project…")
    monkeypatch.setattr(RestoreForm, "exec", lambda f: (restore(f), f.result())[1])
    action.trigger()
    QApplication.processEvents()
    out = tmp_path / "source-restored"
    assert (out / "praxic.json").read_bytes() == (root / "praxic.json").read_bytes()
    assert settings_for(out).get("profile") == "publication"
    assert not (out / "runs").exists()
    assert any(isinstance(t, WorkflowWindow) and t.draft.root == out and t.isVisible()
               for t in QApplication.topLevelWidgets())
    window.close()


def test_heavy_work_keeps_event_loop_responsive(app):
    from praxic._studio_task import perform

    pulses = []
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: pulses.append(True))
    timer.start()
    try:
        assert perform(None, "Checking input data", lambda: (time.sleep(0.32), 42)[1]) == 42
        assert pulses
    finally:
        timer.stop()


def test_input_properties_reject_incompatible_connected_edit(workspace):
    path = workspace / "smooth/module.json"
    contract = {"shape": [None, 3], "unit": "m/s", "dtype": "float64", "frame": "lab"}
    module = json.loads(path.read_text())
    module["inputs"]["signal"]["contract"] = contract
    path.write_text(json.dumps(module))
    workflow = workspace / "workflow.json"
    declaration = json.loads(workflow.read_text())
    declaration["inputs"]["signal"]["contract"] = {**contract, "shape": [60, 3]}
    workflow.write_text(json.dumps(declaration))
    editor = WorkflowWindow.from_path(workspace)
    editor.show()
    editor.select("inputs.signal")

    def change(form):
        assert form.properties["shape"].text() == "60, 3"
        form.properties["shape"].setText("60, 2")
        form.submit.click()
        assert "shape" in form.problem.text() and not editor.dirty
        form.properties["shape"].setText("?, 3")
        form.properties["unit"].setText("km/h")
        form.submit.click()
        assert "unit" in form.problem.text() and not editor.dirty
        form.properties["unit"].setText("m/s")
        form.submit.click()

    modal(editor.inspector.controls["edit_input"], AddFile, change)
    assert editor.dirty and editor.save()
    assert WorkflowDraft.open(workspace).data["inputs"]["signal"]["contract"] == contract
    editor.select("smooth")
    assert editor.inspector.controls["port", "signal"].findData("inputs.clean") < 0


def test_starter_add_library_pin_and_create_from_studio(tmp_path):
    from praxic._studio_library import AddStarter, LibraryForm
    from praxic._workflow_handoff import PackForm

    root, library = tmp_path / "source", tmp_path / "library"
    create_project(root, preset="numerical-simulation")
    editor = WorkflowWindow.from_path(root)
    pack = PackForm(editor)
    for control in pack.options.values():
        choose(control, True)
    pack.submit.click()
    assert pack.output().is_file(), pack.problem.text()
    library.mkdir()
    dialog = LibraryForm(editor, library)
    assert not dialog.submit.isEnabled()
    add = AddStarter(dialog, pack.output(), library)
    add.starter.setText("dynamics@2.0.1")
    add.submit.click()
    assert add.receipt["sha256"] == add.pin, add.problem.text()
    dialog.reload()
    dialog.show()
    assert dialog.starters.currentData() == "dynamics@2.0.1"
    dialog.expected.setText("f" * 64)
    dialog.submit.click()
    assert dialog.isVisible() and not dialog.output().exists()
    dialog.local.click()
    dialog.submit.click()
    assert not dialog.isVisible(), dialog.problem.text()
    assert WorkflowDraft.open(dialog.project).validate().branches == 4
    assert (dialog.project / "data.json").read_bytes() == (root / "data.json").read_bytes()
    assert not (dialog.project / ".praxic_cache").exists()
    editor.close()


def test_approval_is_private_explicit_and_plan_only(editor, tmp_path):
    from praxic import check_approval
    from praxic._workflow_approval import ApprovalForm

    assert editor.approve_action.isEnabled()
    form = ApprovalForm(editor)
    target = tmp_path / "private"
    form.path.setText(str(target))
    assert not form.submit.isEnabled() and not target.exists()
    assert not form.execute.isChecked()
    form.inputs.setChecked(True)
    assert "--expect-inventory" in form.command.text()
    assert form.submit.isEnabled()
    form.commit()
    assert form.result["inventory_sha256"] == form.inventory["inventory_sha256"]
    assert check_approval(target / "jobs.json")["jobs"][0]["max_runs"] == 0
    assert {p.name for p in target.iterdir()} == {"graph", "jobs.json"}
    editor.modify("set_setting", "smooth", "window", 3)
    assert not editor.approve_action.isEnabled()


def test_approval_review_rejects_input_drift(editor, workspace, tmp_path):
    from praxic._workflow_approval import ApprovalForm

    form = ApprovalForm(editor)
    target = tmp_path / "run-bounds"
    form.path.setText(str(target))
    form.inputs.setChecked(True)
    form.execute.setChecked(True)
    form.fields["max_new_stage_executions"].setText("12")
    data = workspace / "data/signal.csv"
    original = data.read_bytes()
    data.write_bytes(original + b"\n")
    with pytest.raises(ValueError, match="inventory changed"):
        form.commit()
    assert not target.exists()
    data.write_bytes(original)
    form.commit()
    spec = form.result["jobs"][0]
    assert spec["max_new_stage_executions"] == 12 and spec["max_runs"] == 1


def _point_form(editor, branch=3, field="rmse"):
    form = ResultsForm(editor, editor.last_run)
    form.show()
    QApplication.processEvents()
    model = form.table.model()
    row = next(idx for idx, record in enumerate(model.rows) if record[0] == branch)
    form.table.setCurrentIndex(model.index(row, model.names.index(field)))
    return form


def test_point_rerun_at_original_index_and_verified_citation(editor, workspace):
    from praxic import check_citation
    from praxic._workflow_results import CitationForm

    assert submit_run(editor, 12)["status"] == "ok"
    original = editor.last_run
    f = _point_form(editor)
    assert f.rerun.isVisible() and f.rerun.isEnabled()

    def launch(dialog):
        assert dialog.select == {"window": "5", "method": "median"}
        assert "--select method=median" in dialog.command.text()
        assert "--expect-snapshot " + editor.result["snapshot_id"] in dialog.command.text()
        dialog.limit.setText("0")
        dialog.submit.click()
        assert not dialog.isVisible(), dialog.problem.text()

    modal(f.rerun, RunForm, launch)
    assert not f.isVisible()
    wait_for(lambda: editor.runner is None)
    assert editor.result["status"] == "partial" and editor.result["branches"] == 1
    assert editor.result["cache_hits"] == 2 and editor.result["cache_misses"] == 0
    assert editor.last_run != original
    second = _point_form(editor)
    item = workspace / "point.json"

    def save(dialog):
        assert dialog.item["branch"] == 3 and dialog.item["coverage"] == "selected"
        dialog.path.setText(str(item))
        dialog.submit.click()
        assert not dialog.isVisible(), dialog.problem.text()

    modal(second.cite, CitationForm, save)
    assert check_citation(editor.last_run, item)["status"] == "verified"
    assert check_citation(original, item)["status"] == "mismatch"
    second.reject()


def test_point_guards_edited_report_and_code(editor, workspace):
    from praxic._workflow_results import CitationForm

    submit_run(editor, 12)
    form = _point_form(editor, field="errors")
    assert form.cite.isEnabled()
    source = workspace / "smooth/series.py"
    source.write_text(source.read_text() + "\n# edit\n")
    form.rerun.click()
    assert "files have changed" in form.problem.text() and editor.runner is None
    cite = CitationForm(form, 3, "errors")
    assert cite.item["result"]["kind"] == "artifact"
    path = editor.last_run / "report.json"
    before = path.read_bytes()
    cite.path.setText(str(path))
    with pytest.raises(FileExistsError):
        cite.commit()
    assert path.read_bytes() == before
    path.write_bytes(before + b"\n")
    target = workspace / "refused.json"
    cite.path.setText(str(target))
    with pytest.raises(ValueError, match="report changed"):
        cite.commit()
    assert not target.exists()
    form.rerun.click()
    assert "report changed" in form.problem.text() and editor.runner is None
    form.reject()


def test_no_launch_after_edit_during_point_confirmation(editor, workspace):
    submit_run(editor, 12)
    form = _point_form(editor)
    def drift(dialog):
        with (workspace / "data/signal.csv").open("a") as stream:
            stream.write("\n")
        dialog.submit.click()
    modal(form.rerun, RunForm, drift)
    wait_for(lambda: editor.runner is None)
    assert editor.result["status"] == "error" and "snapshot" in editor.result["error"].lower()
    assert not editor.run_directory.exists()


def test_short_screen_run_budget_help_never_overlaps_the_field(editor, app):
    from PySide6.QtWidgets import QLabel
    form = RunForm(editor, editor.draft.validate())
    form.resize(520, 425)
    form.show()
    app.processEvents()
    help_text = next(item for item in form.limit.parentWidget().findChildren(QLabel)
                     if "cache hits only" in item.text())
    assert help_text.y() > form.limit.geometry().bottom()
    assert form.scroll.verticalScrollBar().maximum() > 0
    assert form.submit.isVisible()
    form.reject()


def test_plot_round_trip_to_original_cell_and_save(editor, workspace, monkeypatch):
    from praxic import check_figure
    from praxic._workflow_plot import PlotForm

    assert submit_run(editor, 12)["status"] == "ok"
    # Table provenance is sorted by branch index, unlike this report's stored order.
    report = editor.last_run / "report.json"
    data = json.loads(report.read_bytes())
    data["branches"].reverse()
    report.write_text(json.dumps(data))
    form = _point_form(editor)
    target = workspace / "plot"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))

    def export(plot):
        assert plot.branch == 3 and plot.canvas.current_branch == 3
        assert plot.x.currentData() == "window" and plot.y.currentData() == "rmse"
        assert "method = median" in plot.point.text()
        plot.x.setCurrentIndex(plot.x.findData("rmse"))
        assert not plot.submit.isEnabled() and not plot.save.isEnabled() and plot.metadata is None
        plot.redraw.click()
        assert "different" in plot.problem.text()
        plot.x.setCurrentIndex(plot.x.findData("window"))
        plot.title.setText("Signal")
        plot.style.setCurrentIndex(plot.style.findData("line"))
        plot.redraw.click()
        plot.save.click()
        assert plot.destination == target
        assert check_figure(editor.last_run, target / "table", target / "figure")["status"] == "verified"
        QTest.keyClick(plot.canvas, Qt.Key.Key_Left)
        assert plot.branch == 2 and "method = mean" in plot.point.text()
        QTest.keyClick(plot.canvas, Qt.Key.Key_Return)
        assert not plot.isVisible()

    modal(form.plot, PlotForm, export)
    index = form.table.currentIndex()
    assert form.table.model().rows[index.row()][0] == 2
    assert "rmse" in form.detail.text() and form.rerun.isEnabled()
    form.reject()


def test_plot_rechecks_source_before_export(editor, workspace, monkeypatch):
    from praxic._workflow_plot import PlotForm

    submit_run(editor, 12)
    form = _point_form(editor)
    plot = PlotForm(form)
    target = workspace / "figure"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    with (editor.last_run / "report.json").open("a") as source:
        source.write("\n")
    plot.publish()
    assert not target.exists() and "changed" in plot.problem.text()
    plot.refresh()
    assert not plot.metadata and not plot.save.isEnabled()
    plot.reject()
    form.reject()


def test_inspector_popup_reopens_and_full_screen_restores(workspace, app):
    from praxic._studio import show_window

    window = show_window(WorkflowWindow.from_path(workspace))
    window.activateWindow()
    app.processEvents()
    original = window.size()
    picker = window.inspector.picker
    for row in (3, 0):
        picker.showPopup()
        app.processEvents()
        view = picker.view()
        assert view.isVisible()
        index = view.model().index(row, 0)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(index).center())
        app.processEvents()
        assert not view.isVisible()
        assert picker.currentIndex() == row
    window.activateWindow()
    app.processEvents()
    QTest.keyClick(window, Qt.Key.Key_F11)
    wait_for(window.isFullScreen)
    QTest.keyClick(window, Qt.Key.Key_F11)
    wait_for(lambda: not window.isFullScreen() and window.size() == original)
