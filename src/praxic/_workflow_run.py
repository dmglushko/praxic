"""Plan without running modules. Launch confirmed work in a separate process."""

from __future__ import annotations

import json
import os
import shlex
import signal
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Signal
from PySide6.QtWidgets import QFileDialog, QLineEdit, QPlainTextEdit

from ._studio_widgets import button, layout, text
from ._workflow_forms import FD, Form, count_text
from .config import _directory_env as project_env, load_config
from .workflow import plan_workflow


def settings_for(root):
    return load_config(directory=root)


def next_dir(root):
    base = root / "runs"
    index = 1
    while os.path.lexists(base / f"run-{index:03d}"):
        index += 1
    return base / f"run-{index:03d}"


def run_args(path, out, cores, limit, settings_id, *, select=None, snapshot_id=None):
    args = ["workflow", "run", str(path), "--out", str(out), "--cores", str(cores),
            "--max-new-stage-executions", str(limit), "--expect-settings", settings_id,
            "--record-impact", "--summary-only", "--json"]
    if snapshot_id is not None:
        args.extend(("--expect-snapshot", snapshot_id))
    for axis, label in (select or {}).items():
        args.extend(("--select", f"{axis}={label}"))
    return args


class PlanForm(Form):
    def __init__(self, owner, workflow):
        super().__init__(owner, "Workflow plan", "Close")
        self.cancel.hide()
        self.resize(645, 570)
        data = plan_workflow(workflow)
        self.body.addWidget(text(f"{count_text(workflow.branches, 'branch', 'es')}  ·  {count_text(len(workflow.nodes), 'module')}", "label"))
        self.body.addWidget(text("Order    " + "   →   ".join(workflow.order), "mono", wrap=True))
        self.body.addWidget(text("This preview uses the current draft. It runs no code and does not check the cache.",
                                 "muted", wrap=True))
        self.preview = QPlainTextEdit(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
        self.preview.setAccessibleName("Validated plan")
        self.preview.setObjectName("code")
        self.preview.setReadOnly(True)
        self.body.addWidget(self.preview, 1)
        self.body.addWidget(text("From the project directory after saving", "caption"))
        command = QLineEdit(shlex.join(["praxic", "workflow", "plan", "./" + workflow.path.name, "--json"]))
        command.setReadOnly(True)
        command.setAccessibleName("Equivalent command")
        self.body.addWidget(command)

    def commit(self):
        pass


class RunForm(Form):
    def __init__(self, owner, workflow, *, select=None, snapshot_id=None, branch=None):
        super().__init__(owner, f"Rerun branch {branch}" if select else "Run trusted modules", "Run locally")
        self.workflow = workflow
        self.select = select
        self.snapshot_id = snapshot_id
        self.settings = settings = settings_for(owner.draft.root)
        self.scroll_body()
        screen = self.screen().availableGeometry()
        self.resize(min(610, screen.width() - 40), min(635 if select else 590, screen.height() - 68))
        branches = workflow.branches
        cap = settings.get("execution.max_branches")
        if select:
            if not snapshot_id or set(select) != set(workflow.sweeps):
                raise ValueError("A point needs a matching snapshot and one label for every sweep.")
            scheduled = plan_workflow(workflow, select=select, settings=settings)["branches"]
            self.body.addWidget(text("   ·   ".join(f"{key} = {select[key]}" for key in workflow.sweeps),
                                     "mono", wrap=True))
            self.body.addWidget(text("Only this point will be saved. The report will be marked partial.",
                                     "warning", wrap=True))
        else:
            scheduled = min(cap, branches) if cap else branches
        count = scheduled * len(workflow.nodes)
        self.body.addWidget(text(
            f"{scheduled:,} of {count_text(branches, 'branch', 'es')}  ·  {count_text(len(workflow.nodes), 'module')}  ·  "
            f"{count_text(settings.get('execution.repeats', 1), 'repeat')}  ·  "
            f"{count_text(settings.get('execution.warmup', 0), 'warmup')}  ·  "
            f"Cache {settings.get('cache.mode') or 'per stage'}",
            "muted", wrap=True))
        modules = ", ".join(f"{name} ({spec.runtime})" for name, spec in workflow.modules.items())
        self.body.addWidget(text("Runs with your account permissions. Review the code first.", "warning", wrap=True))
        self.body.addWidget(text(modules, "mono", wrap=True))
        if scheduled < branches and not select:
            self.body.addWidget(text("Your branch limit will produce a partial report.", "warning", wrap=True))
        row = layout(horizontal=True, gap=8)
        self.out = QLineEdit(str(next_dir(owner.draft.root)))
        self.out.setAccessibleName("New run directory")
        self.body.addWidget(text("New run directory", "label"))
        row.addWidget(self.out, 1)
        pick = button("Browse…", action=self.browse)
        pick.setAutoDefault(False)
        row.addWidget(pick)
        self.body.addLayout(row)
        self.cores = QLineEdit(str(settings.cores()))
        self.field("CPU cores", self.cores)
        self.limit = QLineEdit(str(settings.get("launch.max_new_stage_executions", count)))
        self.field("Maximum new stage requests", self.limit,
                   "Zero allows cache hits only. Repeats and warmups share one request.")
        self.command = QLineEdit()
        self.command.setReadOnly(True)
        self.field("Equivalent command", self.command)
        for ctrl in (self.out, self.cores, self.limit):
            ctrl.textChanged.connect(self.refresh)
        self.refresh()
        self.submit.setAutoDefault(False)
        self.submit.setDefault(False)
        self.cancel.setDefault(True)
        self.cancel.setFocus()

    def browse(self):
        path, _ = QFileDialog.getSaveFileName(self, "New run directory", self.out.text(), "Folder name (*)",
                                               options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if path:
            self.out.setText(path)

    def refresh(self):
        args = run_args(self.workflow.path, self.owner.draft.root / Path(self.out.text()).expanduser(),
                        self.cores.text(), self.limit.text(), self.settings.fingerprint(),
                        select=self.select, snapshot_id=self.snapshot_id)
        self.command.setText(shlex.join(["praxic", *args]))
        self.command.setCursorPosition(0)

    def commit(self):
        if not self.out.text().strip():
            raise ValueError("Choose a new directory for the results.")
        out = self.owner.draft.root / Path(self.out.text()).expanduser()
        if os.path.lexists(out):
            raise ValueError("Select a new directory. That path already exists.")
        if not self.limit.text().isdecimal() or not self.cores.text().isdecimal():
            raise ValueError("Use whole numbers for the CPU and request limits.")
        cores = self.settings.cores(int(self.cores.text()))
        limit = int(self.limit.text())
        digest = self.settings.fingerprint()
        if digest != settings_for(self.owner.draft.root).fingerprint():
            raise ValueError("Effective settings changed. Close this dialog and review the new limits before running.")
        self.owner.start_run(out, cores, limit, self.settings.get("launch.timeout_s"), settings_id=digest,
                             select=self.select, snapshot_id=self.snapshot_id)


def prepare_command(process, root):
    """Use the Studio installation in the target directory, with no shell or stdin."""
    process.setWorkingDirectory(str(root))
    process.setUnixProcessParameters(QProcess.UnixProcessFlag.CreateNewSession)
    env = QProcessEnvironment()
    variables = project_env(root)
    # Keep the same installation. A local file named praxic.py in the
    # project directory must not shadow the command that enforces the limit.
    roots = [str(Path(__file__).resolve().parents[1])]
    roots.extend(str(Path(p).absolute()) for p in variables.get("PYTHONPATH", "").split(os.pathsep) if p)
    variables["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(roots))
    for name, value in variables.items():
        env.insert(name, value)
    process.setProcessEnvironment(env)
    process.setStandardInputFile(QProcess.nullDevice())


class Runner(QProcess):
    """Asynchronous, bounded output capture. Cancellation targets the local run."""

    complete = Signal(dict)
    _LIMIT = 1024 * 1024

    def __init__(self, parent):
        super().__init__(parent)
        self.stop_reason = None
        self.stdout = bytearray()
        self.stderr = bytearray()
        self.readyReadStandardOutput.connect(self._read)
        self.readyReadStandardError.connect(self._read)
        self.finished.connect(self._finish)
        self.errorOccurred.connect(self._error)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self.stop("Time limit reached"))
        self.hard_stop = QTimer(self)
        self.hard_stop.setSingleShot(True)
        self.hard_stop.timeout.connect(self._kill)
        self.reported = False

    def launch(self, path, out, cores, limit, timeout, settings_id, *, select=None, snapshot_id=None):
        prepare_command(self, path.parent)
        args = run_args(path, out, cores, limit, settings_id, select=select, snapshot_id=snapshot_id)
        self.start(sys.executable, ["-P", "-m", "praxic", *args])
        if timeout:
            self.timer.start(min(2_147_483_647, timeout * 1000))

    def stop(self, reason="Cancelled"):
        if not self.stop_reason and not self.reported:
            self.stop_reason = reason
            self.timer.stop()
            self.terminate()
            self.hard_stop.start(4000)

    def _kill(self):
        if self.processId():
            try:
                os.killpg(self.processId(), signal.SIGKILL)
            except ProcessLookupError:
                self.kill()

    def _read(self):
        self.stdout.extend(bytes(self.readAllStandardOutput()))
        self.stderr.extend(bytes(self.readAllStandardError()))
        del self.stdout[self._LIMIT:]
        del self.stderr[:-self._LIMIT]

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._finish(-1)

    def _finish(self, code, _status=None):
        if self.reported:
            return
        self.reported = True
        self.timer.stop()
        self.hard_stop.stop()
        self._read()
        if self.stop_reason:
            data = {"status": "cancelled", "error": self.stop_reason}
        else:
            try:
                data = json.loads(self.stdout)
                if not isinstance(data, dict) or not isinstance(data.get("status"), str):
                    raise ValueError
                if code and data["status"] in ("ok", "partial", "passed"):
                    raise ValueError
            except ValueError:
                message = self.stderr.decode("utf-8", "replace").strip()[-1600:]
                data = {"status": "error", "error": message or f"Workflow command failed ({code}). {self.errorString()}"}
        self.complete.emit(data)
