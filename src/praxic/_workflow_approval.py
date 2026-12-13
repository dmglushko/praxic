"""Private operator handoff for a saved workflow. No server starts here."""

from __future__ import annotations

import shlex

from PySide6.QtWidgets import QCheckBox, QLineEdit

from ._queue_forms import _grid, _number
from ._studio_task import perform
from ._studio_widgets import layout, text
from ._workflow_forms import count_text, identifier
from ._workflow_handoff import _Handoff
from .approvals import prepare_approval, preview_approval

_FIELDS = {
    "name": "Job name", "cores": "Cores per run", "timeout": "Seconds per run",
    "max_plans": "Plan allowance", "max_runs": "Run allowance", "max_new_stage_executions": "New stages per run",
}


class ApprovalForm(_Handoff):
    def __init__(self, owner):
        super().__init__(owner, "Prepare an agent job", "Create private copy")
        self.resize(920, 746)
        self.workflow = owner.draft.path
        self.result = None
        self.display(perform(self, "Checking all declared files…", lambda: preview_approval(self.workflow)))
        self.overview.setText(count_text(len(self.inventory["files"]), "declared file") + "    ·    "
                              + count_text(len(self.inventory["inputs"]), "raw input"))
        self.body.addWidget(text("Review the files that will be copied. This creates a private jobs.json and a "
                                 "workflow folder. Starting an MCP server is a separate step.", "muted", wrap=True))
        row = layout(horizontal=True, gap=16)
        self.inputs = QCheckBox("Include declared raw data")
        self.inputs.setVisible(bool(self.inventory["inputs"]))
        self.execute = QCheckBox("Allow trusted workflow execution")
        row.addWidget(self.inputs)
        row.addWidget(self.execute)
        row.addStretch()
        self.body.addLayout(row)
        name = identifier(owner.draft.root.name)[:64]
        self.destination("New private directory", owner.draft.root.parent / f"{name}-approval", "Folder name (*)")
        values = dict(name=name, cores=1, timeout=60, max_plans=1, max_runs=0, max_new_stage_executions=0)
        grid, self.fields = _grid(_FIELDS, values, 3)
        self.body.addWidget(grid)
        self.command = QLineEdit()
        self.command.setReadOnly(True)
        self.field("Terminal command", self.command)
        self.warning = text("", "warning", wrap=True)
        self.body.addWidget(self.warning)
        self.execute.toggled.connect(self.toggle)
        self.inputs.toggled.connect(self.refresh)
        for control in [*self.fields.values(), self.path]:
            control.textChanged.connect(self.refresh)
        self.toggle(False)
        self.submit.setAutoDefault(False)
        self.submit.setDefault(False)
        self.cancel.setDefault(True)
        self.cancel.setFocus()

    def toggle(self, enabled):
        for key in ("max_runs", "max_new_stage_executions"):
            self.fields[key].setEnabled(enabled)
            self.fields[key].setText("1" if enabled and key == "max_runs" else "0")
        self.refresh()

    def refresh(self):
        missing = bool(self.inventory["inputs"]) and not self.inputs.isChecked()
        self.submit.setEnabled(not missing)
        if missing:
            self.command.clear()
            self.warning.setText("Only include raw inputs you have permission to copy.")
            return
        self.warning.setText("Trusted code runs with the server account’s permissions. A zero stage budget can "
                             "still return cached results." if self.execute.isChecked() else
                             "Plan only. This manifest permits no workflow executions.")
        try:
            output = self.output()
        except (ValueError, RuntimeError, OSError):
            self.command.clear()
            self.submit.setEnabled(False)
            self.warning.setText("Choose a new private directory.")
            return
        parts = ["praxic", "approval", "prepare", str(self.workflow), "--out", str(output)]
        for key, control in self.fields.items():
            parts.extend(("--" + key.replace("_", "-"), control.text().strip()))
        if self.inputs.isChecked():
            parts.append("--include-inputs")
        parts.extend(("--expect-inventory", self.inventory["inventory_sha256"]))
        self.command.setText(shlex.join(parts))
        self.command.setCursorPosition(0)

    def commit(self):
        self.owner._saved_workflow()
        values = {key: _number(control, _FIELDS[key], minimum=int(key in ("cores", "timeout")))
                  for key, control in self.fields.items() if key != "name"}
        if not self.execute.isChecked():
            values.update(max_runs=0, max_new_stage_executions=0)
        else:
            if not values["max_runs"]:
                raise ValueError("Choose a positive run allowance or turn off execution.")
        output = self.output()
        name = self.fields["name"].text().strip()
        allow_inputs = self.inputs.isChecked()
        pin = self.inventory["inventory_sha256"]
        self.result = perform(self, "Checking and copying the reviewed files…", lambda: prepare_approval(
            self.workflow, out=output, name=name, include_inputs=allow_inputs, expected_inventory=pin, **values))
