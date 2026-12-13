"""Review and explicitly run a pinned suite, or export declared module files."""

from __future__ import annotations

import json
import os
import shlex
import signal
import sys
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QLineEdit, QPlainTextEdit, QStackedWidget

from ._format import format_bytes
from ._studio_task import perform
from ._studio_widgets import button, layout, text
from ._workflow_forms import ERRORS, FD, Form, count_text
from ._workflow_handoff import _Handoff
from ._workflow_results import _table
from ._workflow_run import Runner, prepare_command
from .conformance import validate_suite
from .modules import load_module, pack_module


class ExportForm(_Handoff):
    def __init__(self, owner):
        super().__init__(owner, "Pack module", "Create archive")
        module = owner.saved_module()
        self.files = perform(self, "Checking declared files…", lambda: module.to_dict()["files"])
        size = sum(item["size"] for item in self.files)
        self.overview.setText(f"{module.label}    ·    {count_text(len(self.files), 'file')}    ·    {format_bytes(size)}")
        rows = [(item["path"], format_bytes(item["size"]), "Yes" if item["executable"] else "No",
                 item["sha256"][:16]) for item in self.files]
        self.table = _table(["Declared file", "Size", "Executable", "SHA-256 prefix"], rows, "Files to pack", self)
        self.listing.addWidget(self.table)
        self.body.addWidget(text("Check all files for private material. The archive includes the manifest, entry "
                                 "point and declared code. Share fixtures and tests separately.", "warning", wrap=True))
        self.destination("New module archive", module.root.parent / f"{module.name}-{module.version}.praxic.zip",
                         "Praxic module (*.praxic.zip)")
        self.receipt = None

    def commit(self):
        target = self.output()
        module = self.owner.saved_module()
        self.receipt = perform(self, "Verifying the preview and packing the module…",
                               lambda: pack_module(module.root, target, expected_files=self.files))


class SuiteRunner(Runner):
    """Run a trusted CLI in its own session. The supervisor reaps descendants."""

    _LIMIT = 8 * 1024 * 1024

    def launch_checks(self, suite, args, timeout):
        prepare_command(self, suite.parent)
        # Studio's timer owns the limit. The subreaper cleans up any children
        # left by an interrupted test, including those in separate sessions.
        wrapper = "from praxic.queue import _supervise; raise SystemExit(_supervise(float('inf'), None))"
        self.start(sys.executable, ["-P", "-c", wrapper, sys.executable, "-P", "-m", "praxic", *args])
        if timeout:
            self.timer.start(timeout * 1000)

    def stop(self, reason="Cancelled"):
        if self.stop_reason or self.reported:
            return
        if self.processId():
            try:
                os.killpg(self.processId(), signal.SIGTERM)
            except ProcessLookupError:
                pass
        super().stop(reason)


class ChecksForm(Form):
    def __init__(self, owner, suite):
        super().__init__(owner, "Reference checks", "Run checks")
        self.resize(880, 656)
        self.path = Path(suite).absolute()
        self.runner = self.result = None
        self.preview = perform(self, "Checking reference data and module files…", lambda: validate_suite(self.path))
        module = owner.saved_module()
        if self.preview["status"] != "valid":
            errors = [c.get("error", "") for c in self.preview["cases"] if "error" in c]
            raise ValueError("; ".join(errors[:3]) or self.preview["error"])
        ref = self.path.parent / self.preview["module"]["path"]
        if load_module(ref).root != module.root or self.preview["module"]["manifest_sha256"] != module.manifest_sha256:
            raise ValueError("This suite uses a different module. Choose a suite for the open module.")
        self.args = ["conformance", "run", str(self.path), "--expect-validation",
                     self.preview["validation_sha256"], "--json"]
        self.overview = text(f"{module.label}    ·    {self.path.name}    ·    "
                             + count_text(len(self.preview["cases"]), "test case"), "label", wrap=True)
        self.body.addWidget(self.overview)
        self.body.addWidget(text("Run only trusted code. Each case uses a fresh temporary cache and your account "
                                 "permissions. Select a case to inspect its data and expected results.",
                                 "warning", wrap=True))
        self.table = None
        self.rows = layout()
        self.body.addLayout(self.rows, 1)
        row = layout(horizontal=True, gap=8)
        self.subject = text("Expected values", "label")
        row.addWidget(self.subject, 1)
        self.raw = button("Case JSON", role="link", action=self.toggle)
        self.raw.setAutoDefault(False)
        row.addWidget(self.raw)
        self.body.addLayout(row)
        self.stack = QStackedWidget()
        self.measures = None
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setObjectName("code")
        self.detail.setAccessibleName("Reference case evidence")
        self.stack.addWidget(self.detail)
        self.body.addWidget(self.stack, 1)
        self._display(self.preview)
        bar = layout(horizontal=True, gap=9)
        bar.addWidget(text("Time limit in seconds", "label"))
        self.timeout = QLineEdit("120")
        self.timeout.setAccessibleName("Time limit in seconds")
        self.timeout.setMaximumWidth(110)
        bar.addWidget(self.timeout)
        bar.addStretch()
        self.state = text("Validated    ·    No code has run", "emphasis")
        bar.addWidget(self.state)
        self.body.addLayout(bar)
        command = QLineEdit(shlex.join(["praxic", *self.args]))
        command.setReadOnly(True)
        command.setCursorPosition(0)
        self.field("Terminal command without Studio’s time limit", command)
        self.cancel.setText("Close")
        self.submit.setAutoDefault(False)
        self.submit.setDefault(False)
        self.cancel.setDefault(True)
        self.cancel.setFocus()
        self.stop = button("Stop", action=lambda: self.runner.stop())
        self.stop.hide()
        self.actions.addWidget(self.stop)
        self.save = button("Save report…", image="export", action=self.export)
        self.save.hide()
        self.actions.addWidget(self.save)

    def _display(self, result):
        self.cases = result["cases"]
        rows = []
        for case in self.cases:
            expected = case.get("expected", {})
            rows.append((case["name"], case["status"].capitalize(),
                         ", ".join(expected.get("outputs", {})) or "None",
                         ", ".join(expected.get("metrics", {})) or "None"))
        old = self.table
        self.table = _table(["Case", "Status", "File checks", "Metric checks"], rows, "Reference checks", self)
        self.rows.addWidget(self.table)
        if old is not None:
            self.rows.removeWidget(old)
            old.deleteLater()
        self.table.selectionModel().currentRowChanged.connect(self._details)
        if rows:
            row = next((i for i, c in enumerate(self.cases) if c["status"] in ("failed", "error")), 0)
            self.table.setCurrentIndex(self.table.model().index(row, 0))

    def _details(self, current, _):
        if not current.isValid():
            return
        case = self.cases[current.row()]
        self.detail.setPlainText(json.dumps(case, indent=2, ensure_ascii=False))
        self.subject.setText(case["name"])
        if self.measures is not None:
            self.stack.removeWidget(self.measures)
            self.measures.deleteLater()
        expected, measured = case.get("expected", {}), case.get("measured", {})
        rows = []
        for key, spec in expected.get("metrics", {}).items():
            value = measured.get("metrics", {}).get(key)
            shown = str(value) if value is not None else "Missing" if measured else "No result"
            bounds = [f"{k} {spec[k]}" for k in ("atol", "rtol") if spec.get(k)]
            rows.append((key, str(spec["value"]), shown, ", ".join(bounds) or "Exact"))
        for key, digest in expected.get("outputs", {}).items():
            actual = measured.get("outputs", {}).get(key)
            shown = actual[:14] + "…" if actual else "No result"
            rows.append((key, digest[:14] + "…", shown, "Exact BLAKE3"))
        self.measures = _table(["Check", "Expected", "Measured", "Tolerance"], rows, "Case measurements", self)
        self.stack.addWidget(self.measures)
        self.stack.setCurrentWidget(self.detail if "error" in case else self.measures)
        self._switch_label()

    def _switch_label(self):
        self.raw.setText("Show values" if self.stack.currentWidget() is self.detail else "Case JSON")

    def toggle(self):
        self.stack.setCurrentWidget(self.measures if self.stack.currentWidget() is self.detail else self.detail)
        self._switch_label()

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "New reference check report", "checks.json", "JSON (*.json)",
                                               options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if not path or not self.result:
            return
        try:
            content = json.dumps(self.result, ensure_ascii=False, indent=2, allow_nan=False)
            with Path(path).open("x", encoding="utf-8") as file:
                file.write(content + "\n")
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
        else:
            self.save.setText("Report saved")
            self.save.setEnabled(False)

    def apply(self):
        if self.runner or self.result:
            return
        try:
            self.owner.saved_module()
            timeout = int(self.timeout.text())
            if not 1 <= timeout <= 2_147_483:
                raise ValueError("Choose a positive time limit up to 2,147,483 seconds.")
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        self.problem.hide()
        self.timeout.setEnabled(False)
        self.cancel.setEnabled(False)
        self.submit.hide()
        self.stop.show()
        self.state.setText("Running reference checks…")
        self.runner = SuiteRunner(self)
        self.runner.complete.connect(self._finished)
        self.runner.launch_checks(self.path, self.args, timeout)

    def _finished(self, data):
        self.runner.deleteLater()
        self.runner = None
        self.result = data
        self.cancel.setEnabled(True)
        self.stop.hide()
        self.save.show()
        if data.get("cases"):
            self._display(data)
        status = data["status"]
        if status == "passed" and (any(c.get("status") != "passed" for c in data.get("cases", []))
                                   or data.get("validation_sha256") != self.preview["validation_sha256"]
                                   or len(data.get("cases", [])) != len(self.preview["cases"])):
            status = data["status"] = "error"
            data["error"] = "The result does not match the confirmed test suite."
        self.state.setText(status.capitalize())
        self.state.setObjectName("emphasis" if status == "passed" else "invalid")
        self.state.style().unpolish(self.state)
        self.state.style().polish(self.state)
        if data.get("error"):
            self.problem.setText(data["error"][:640])
            self.problem.show()

    def reject(self):
        if not self.runner:
            super().reject()

    def closeEvent(self, event):
        if self.runner:
            event.ignore()
        else:
            super().closeEvent(event)
