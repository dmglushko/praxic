"""Plan and control real, disposable local queues from native Studio widgets."""

from __future__ import annotations

import json
import os
import shlex
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from praxic import QueueDraft, create_project, queue_status, request_queue_control
from praxic._queue_forms import JobForm, LimitsForm, QueueRunForm
from praxic._queue_status import LogForm, PoolForm, _tail, read_status
from praxic._queue_window import QueueWindow
from praxic._studio_style import apply_style
from praxic._workflow_results import ResultsForm

HOLD = """
import os
import sys
import time
from pathlib import Path
out = Path(sys.argv[sys.argv.index('--out')+1])
print('Reached first stage',flush=True)
(out.parent/'started').write_text(str(os.getpid()))
while not Path('release').exists():
    time.sleep(0.01)
out.mkdir()
"""


def wait_for(predicate, seconds=17):
    until = time.monotonic() + seconds
    while not predicate() and time.monotonic() < until:
        QTest.qWait(20)
    assert predicate()


@pytest.fixture(scope="module")
def app():
    obj = QApplication.instance() or QApplication(["praxic-studio"])
    apply_style(obj)
    return obj


@pytest.fixture
def plan(tmp_path, app, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("PRAXIC_", "SLURM_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "lab"
    root.mkdir()
    create_project(root / "model", preset="numerical-simulation")
    (root / "prepare.py").write_text(HOLD)
    path = root / "batch.json"
    draft = QueueDraft(path, project_directory=True)
    draft.set_limits(cores=1, memory_mb=256, gpu_ids=[])
    draft.set_job({"id": "prepare", "script": "prepare.py", "timeout_s": 30, "memory_mb": 64})
    draft.set_job({"id": "calculate", "workflow": "model", "depends_on": ["prepare"], "memory_mb": 128})
    draft.save()
    yield path
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Discard)
    for window in app.topLevelWidgets():
        if isinstance(window, QueueWindow) and window.isVisible():
            if window.process:
                (root / "release").touch()
                wait_for(lambda: window.process is None)
            window.close()
    app.processEvents()


@pytest.fixture
def window(plan):
    obj = QueueWindow.from_path(plan)
    obj.show()
    QApplication.processEvents()
    return obj


def launch(window, *, resume=None):
    form = QueueRunForm(window, window._plan(), resume=resume)
    form.show()
    assert "--expect-plan" in form.command.text()
    out = Path(form.out.text())
    form.submit.click()
    assert not form.isVisible() and window.process is not None, form.problem.text()
    return out


def test_open_plan_is_passive_and_narrow(window, plan):
    window.resize(900, 555)
    QApplication.processEvents()
    assert window.model.rowCount() == 2 and window.current()["id"] == "prepare"
    assert not window.draft.dirty and not (plan.parent / "queues").exists()
    assert window.scroll.horizontalScrollBar().maximum() == 0
    assert window.grab().toImage().pixelColor(1, 1).lightness() < 45
    assert not (plan.parent / ".praxic_cache").exists()

    def dismiss():
        form = QApplication.activeModalWidget()
        form.submit.click()

    QTimer.singleShot(100, dismiss)
    window.preview_button.click()
    assert not (plan.parent / "queues").exists()
    window.remove.click()
    assert "depends on" in window.notice.text() and not window.draft.dirty


def test_new_plan_and_dialog_validation(plan):
    new = plan.parent / "another.json"
    w = QueueWindow.from_path(new, kind="new")
    w.show()
    assert w.draft.dirty and not w.save()
    job = JobForm(w)
    job.name.setText("first")
    job.path.setText("model/workflow.json")
    job.limits["cores"].setText("0")
    job.show()
    job.submit.click()
    assert job.problem.isVisible() and not w.model.jobs
    job.limits["cores"].setText("1")
    job.limits["retry_backoff_s"].setText("1.5")
    job.limits["retries"].setText("2")
    job.submit.click()
    assert w.model.jobs[0]["retry_backoff_s"] == 1.5
    limits = LimitsForm(w)
    limits.cores.setText("1")
    limits.devices.setText("[]")
    limits.submit.click()
    assert w.save() and new.is_file()
    assert QueueDraft.open(new).data == w.draft.data
    assert w.close()


def test_unchanged_form_preserves_resume_and_numeric_types(window, plan):
    current = window.draft.validate()["fingerprint"]
    for job in list(window.draft.data["jobs"]):
        JobForm(window, job).commit()
    assert not window.draft.dirty
    assert window.draft.validate()["fingerprint"] == current
    original = {"id": "test", "script": "prepare.py", "inputs": [], "depends_on": [],
                "retry_backoff_s": 2, "timeout_s": 12.0, "cores": 1}
    window.update_draft("set_job", original)
    window.save()
    form = JobForm(window, original)
    form.commit()
    assert not window.draft.dirty
    form.limits["memory_mb"].setText("32")
    form.commit()
    revised = window.draft.data["jobs"][-1]
    assert revised == {**original, "memory_mb": 32}
    assert type(revised["retry_backoff_s"]) is int and type(revised["timeout_s"]) is float


def test_queue_run_preview_matches_dash_prefixed_output(window, plan, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "launch", lambda *args: calls.append(args))
    form = QueueRunForm(window, window._plan())
    form.out.setText("-with a space")
    command = shlex.split(form.command.text())
    form.commit()
    expected = plan.parent / "-with a space"
    assert str(calls[0][1]) == command[command.index("--out") + 1] == str(expected)


def test_pool_override_and_live_reservations_from_studio(window, plan, monkeypatch):
    pool = plan.parent / "lab pool"
    form = QueueRunForm(window, window._plan())
    form.show()
    form.pool.setText("../outside")
    form.submit.click()
    assert form.isVisible() and not window.process and not form.command.text()
    form.pool.setText("lab pool")
    args = shlex.split(form.command.text())
    expected = window.draft.validate(resource_pool=pool)
    assert args[args.index("--resource-pool") + 1] == str(pool)
    assert args[args.index("--expect-plan") + 1] == expected["confirmation_sha256"]
    assert not pool.exists() and "resource_pool" not in window.draft.data
    out = Path(form.out.text())
    form.submit.click()
    wait_for(lambda: window.snapshot is not None and (out / "jobs/prepare/1/started").exists())
    assert window.snapshot["resource_pool"] == str(pool) and window.pool_button.isVisible()
    view = PoolForm(window, str(pool), confirmed=True)
    view.show()
    assert view.table.rowCount() == 1
    assert view.table.item(0, 0).text() == out.name
    assert view.table.item(0, 0).toolTip() == str(out)
    assert view.table.item(0, 1).text() == "prepare"
    assert view.capacity.controls["memory_mb"][0].text() == "64 / 256 MiB"
    assert view.timer.isActive()

    # An externally opened status can display an address but must wait for explicit inspection.
    monitor = QueueWindow.from_path(out, kind="monitor")
    snapshot = PoolForm(monitor, str(pool))
    snapshot.show()
    assert not snapshot.timer.isActive() and snapshot.previous is None
    snapshot.read.click()
    assert snapshot.table.rowCount() == 1
    snapshot.close()
    assert not snapshot.timer.isActive()
    monitor.close()
    (plan.parent / "release").touch()
    wait_for(lambda: window.process is None)
    view.refresh()
    assert not view.table.rowCount() and window.snapshot["state"] == "succeeded"
    (pool / "unexpected").touch()
    view.refresh()
    assert view.problem.isVisible() and not view.timer.isActive() and not view.capacity.isVisible()
    view.close()
    resume = QueueRunForm(window, window._plan(), resume=out)
    assert resume.pool.text() == str(pool)


def test_machine_pool_change_after_confirmation_is_refused(window, plan, tmp_path):
    from praxic import config_path, new_config, save_config

    machine = config_path("machine")
    pool = tmp_path / "resources"
    revision = save_config(machine, {**new_config("machine"), "machine": {"resource_pool": str(pool)}})
    form = QueueRunForm(window, window._plan())
    form.show()
    assert form.pool.text() == str(pool) and "--resource-pool" not in shlex.split(form.command.text())
    save_config(machine, new_config("machine"), expected_sha256=revision)
    form.submit.click()
    wait_for(lambda: window.process is None)
    assert not Path(form.out.text()).exists() and not pool.exists()
    assert "confirmation" in window.notice.text()


@pytest.mark.parametrize("recorded", [[], "relative/path", "/tmp/../elsewhere", "/"])
def test_monitor_rejects_malformed_pool_paths(plan, tmp_path, recorded):
    out = tmp_path / "imported"
    out.mkdir()
    status = QueueDraft.open(plan).validate()
    status.update(state="succeeded", resource_pool=recorded)
    (out / "status.json").write_text(json.dumps(status))
    with pytest.raises(ValueError, match="resource pool"):
        read_status(out)


def test_pause_from_monitor_continue_and_resume(window, plan):
    out = launch(window)
    marker = out / "jobs/prepare/1/started"
    wait_for(lambda: marker.is_file() and window.snapshot is not None)
    assert not window.close()
    monitor = QueueWindow.from_path(out, kind="monitor")
    monitor.show()
    assert monitor.capacity.controls["cores"][0].text() == "1 / 1"
    assert monitor.capacity.controls["memory_mb"][0].text() == "64 / 256 MiB"
    assert monitor.logs.isEnabled()
    log = LogForm(monitor, monitor.current())
    assert "Reached first stage" in log.viewer.toPlainText()
    log.close()
    monitor.pause_button.click()
    wait_for(lambda: monitor.state.text() == window.state.text() == "Paused")
    (plan.parent / "release").touch()
    wait_for(lambda: monitor.model.jobs[0]["state"] == "succeeded")
    assert monitor.state.text() == "Paused" and monitor.model.jobs[1]["attempts"] == 0
    assert monitor.capacity.controls["cores"][0].text() == "0 / 1"
    window.pause_button.click()
    wait_for(lambda: window.process is None and monitor.state.text() == "Succeeded")
    assert monitor.close()
    assert window.state.text() == "Succeeded" and window.history.isVisible()
    window.table.selectRow(1)
    assert window.results.isEnabled()
    result = ResultsForm(window, out / "jobs/calculate/1/run", workflow=plan.parent / "model/workflow.json")
    assert result.table.model().rowCount() == 4 and result.protocol.text().endswith("review.json")
    copied = launch(window, resume=out)
    wait_for(lambda: window.process is None)
    assert window.state.text() == "Succeeded" and copied != out
    assert all(j["attempts"] == 0 for j in queue_status(copied)["jobs"])
    window.back_button.click()
    assert window.draft.path == plan and window.run_button.isVisible() and not window.snapshot


def test_cancel_kills_active_jobs_and_preserves_earlier_files(window, monkeypatch):
    out = launch(window)
    marker = out / "jobs/prepare/1/started"
    wait_for(lambda: marker.is_file() and bool(marker.read_text()) and window.snapshot is not None)
    pid = int(marker.read_text())
    unrelated = out / "keep"
    unrelated.write_text("unchanged")
    (out / ".control.tmp").symlink_to(unrelated)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    window.cancel_button.click()
    wait_for(lambda: window.process is None)
    assert not Path(f"/proc/{pid}").exists()
    assert unrelated.read_text() == "unchanged"
    assert window.state.text() == "Cancelled"
    assert [j["state"] for j in window.model.jobs] == ["cancelled", "cancelled"]
    with pytest.raises(ValueError, match="closed"):
        request_queue_control(out, "continue")


def test_changes_after_prompt_refuse_launch(window, plan):
    form = QueueRunForm(window, window._plan())
    form.show()
    target = plan.parent / "prepare.py"
    target.write_text(target.read_text() + "\n# late change\n")
    form.submit.click()
    wait_for(lambda: window.process is None)
    assert not Path(form.out.text()).exists()
    assert window.run_button.isEnabled() and window.notice.property("severity") == "error"


def test_monitor_refuses_malformed_status_and_log_links(tmp_path, plan):
    out = tmp_path / "old"
    logs = out / "jobs/job/1"
    logs.mkdir(parents=True)
    report = out / "status.json"
    report.write_text(json.dumps({"jobs": [{"id": "../other", "script": "x.py"}], "version": 1,
                                  "limits": {"cores": 1, "memory_mb": 256, "gpu_ids": []}, "state": "running"}))
    with pytest.raises(ValueError):
        read_status(out)
    (logs / "stdout.log").symlink_to(plan)
    with pytest.raises(ValueError):
        _tail(out, {"id": "job", "attempts": 1}, "stdout")
