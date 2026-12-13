"""Forms for local queue plans, resource requests and explicit run confirmation."""

from __future__ import annotations

import math
import os
import shlex
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QGridLayout, QLineEdit, QPlainTextEdit, QWidget

from ._studio_widgets import button, layout, text
from ._workflow_forms import FD, Form, choice, count_text, identifier


def _number(control, key, *, minimum=0, decimal=False):
    raw = control.text().strip()
    try:
        value = float(raw) if decimal else int(raw)
        if decimal and not math.isfinite(value):
            raise ValueError
        if minimum is not None and value < minimum:
            raise ValueError
        return value
    except ValueError:
        kind = "a number" if decimal else "an integer"
        limit = "" if minimum is None else f" of at least {minimum}"
        raise ValueError(f"{key} needs {kind}{limit}.") from None


def _grid(labels, initial, cols):
    group = QWidget()
    grid = QGridLayout(group)
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(14)
    grid.setVerticalSpacing(10)
    controls = {}
    for i, (name, title) in enumerate(labels.items()):
        field = QLineEdit(str(initial.get(name, "")))
        field.setAccessibleName(title)
        caption = text(title, "caption")
        caption.setBuddy(field)
        row, column = divmod(i, cols)
        grid.addWidget(caption, 2 * row, column)
        grid.addWidget(field, 2 * row + 1, column)
        controls[name] = field
    return group, controls


def _browse(row, target, action):
    row.addWidget(target, 1)
    pick = button("Browse…", action=action)
    pick.setAutoDefault(False)
    row.addWidget(pick)
    return pick


class LimitsForm(Form):
    def __init__(self, owner):
        super().__init__(owner, "Queue capacity")
        values = owner.draft.data.get("limits", {})
        self.body.addWidget(text(
            "Leave fields blank to inherit local limits. A plan can reserve less than the machine allows.",
            "muted", wrap=True))
        self.cores = QLineEdit(str(values.get("cores", "")))
        self.memory = QLineEdit(str(values.get("memory_mb", "")))
        ids = values.get("gpu_ids")
        self.devices = QLineEdit("" if ids is None else ", ".join(map(str, ids)) if ids else "[]")
        self.initial_fields = self.cores.text(), self.memory.text(), self.devices.text()
        for control in (self.cores, self.memory, self.devices):
            control.setPlaceholderText("Inherit")
        self.field("CPU cores", self.cores)
        self.field("Memory in MiB", self.memory, "Reservations guide admission. They do not enforce a hard limit.")
        self.field("Visible GPU IDs", self.devices, "Separate IDs with commas. Enter [] to disable GPUs.")

    def commit(self):
        if self.initial_fields == (self.cores.text(), self.memory.text(), self.devices.text()):
            return
        raw = self.devices.text().strip()
        ids = None if not raw else [] if raw == "[]" else [s.strip() for s in raw.split(",")]
        if self.devices.text() == self.initial_fields[2]:
            ids = self.owner.draft.data.get("limits", {}).get("gpu_ids")
        self.owner.update_draft(
            "set_limits",
            cores=_number(self.cores, "CPU cores", minimum=1) if self.cores.text().strip() else None,
            memory_mb=_number(self.memory, "Memory") if self.memory.text().strip() else None,
            gpu_ids=ids,
        )


class JobForm(Form):
    def __init__(self, owner, job=None):
        super().__init__(owner, "Edit job" if job else "Add job", "Apply" if job else "Add job")
        self.resize(606, 0)
        self.initial = job
        job = job or {}
        self.root = owner.draft.path.parent
        self.kind = choice([("Workflow", "workflow"), ("Python script", "script")],
                           "script" if "script" in job else "workflow")
        self.kind.setAccessibleName("Target type")
        self.path = QLineEdit(job.get(self.kind.currentData(), ""))
        self.path.setAccessibleName("File relative to the plan")
        self.path.setPlaceholderText("workflow.json")
        self.body.addWidget(text("Target relative to the queue plan", "label"))
        bar = layout(horizontal=True, gap=8)
        self.kind.setMinimumWidth(160)
        bar.addWidget(self.kind)
        self.browse = _browse(bar, self.path, self.pick)
        self.body.addLayout(bar)
        labels = {"id": "Job ID", "depends_on": "After jobs (comma-separated IDs)"}
        fields, controls = _grid(labels, {"id": job.get("id", ""), "depends_on": ", ".join(job.get("depends_on", []))}, 2)
        self.body.addWidget(fields)
        self.name, self.after = controls["id"], controls["depends_on"]
        self.name.setReadOnly(bool(job))
        self.name.setPlaceholderText("e.g. train")
        names = [j["id"] for j in owner.draft.data["jobs"] if j["id"] != job.get("id")]
        self.after.setPlaceholderText("No prerequisites")
        if names:
            self.body.addWidget(text("Available IDs    " + ", ".join(names[:8]), "caption", wrap=True))
        self.inputs = QPlainTextEdit("\n".join(job.get("inputs", [])))
        self.inputs.setMaximumHeight(57)
        self.inputs.setPlaceholderText("data/train.csv")
        self.inputs_row = self.field("Script inputs to track for resume", self.inputs,
                                     "One relative file path per line. The script opens the files itself.")
        self.kind.currentIndexChanged.connect(self._visibility)
        self.defaults = {"cores": 1, "memory_mb": 0, "gpus": 0, "priority": 0, "retries": 0, "retry_backoff_s": 0}
        self.labels = {"cores": "CPU cores", "memory_mb": "Memory (MiB)", "gpus": "GPUs",
                       "timeout_s": "Timeout (seconds)", "priority": "Priority", "retries": "Retries",
                       "retry_backoff_s": "Retry delay (seconds)"}
        grid, self.limits = _grid(self.labels, {**self.defaults, **job}, 3)
        self.limits["timeout_s"].setPlaceholderText("No timeout")
        self.body.addWidget(grid)
        self.body.addWidget(text("Higher priority runs first. Memory is reserved while this job is active.",
                                 "caption", wrap=True))
        self._visibility()

    def _visibility(self):
        script = self.kind.currentData() == "script"
        self.inputs_row.setVisible(script)
        self.path.setPlaceholderText("experiment.py" if script else "workflow.json")
        self.adjustSize()

    def pick(self):
        workflow = self.kind.currentData() == "workflow"
        file, _ = QFileDialog.getOpenFileName(self, "Choose target", str(self.root),
                                               "Workflow (*.json)" if workflow else "Script (*.py)", options=FD)
        if file:
            self.path.setText(os.path.relpath(file, self.root))
            if not self.name.text():
                source = Path(file)
                self.name.setText(identifier(source.parent.name if source.name == "workflow.json" else source.stem))

    def commit(self):
        kind, name = self.kind.currentData(), self.name.text().strip()
        if not name or not self.path.text().strip():
            raise ValueError("Provide both a job ID and a target.")
        if not self.initial and any(j["id"] == name for j in self.owner.draft.data["jobs"]):
            raise ValueError(f"{name!r} is already in this queue. Edit that job or choose another ID.")
        initial = self.initial or {}
        job = {"id": name, kind: self.path.text()}
        if self.after.text().strip():
            job["depends_on"] = [s.strip() for s in self.after.text().split(",")]
        elif "depends_on" in initial:
            job["depends_on"] = []
        if kind == "script":
            inputs = [p.strip() for p in self.inputs.toPlainText().splitlines() if p.strip()]
            if self.inputs.toPlainText() == "\n".join(initial.get("inputs", [])) and "inputs" in initial:
                job["inputs"] = initial["inputs"]
            elif inputs or "inputs" in initial:
                job["inputs"] = inputs
        for key, ctrl in self.limits.items():
            if key == "timeout_s" and not ctrl.text().strip():
                continue
            minimum = 1 if key == "cores" else None if key == "priority" else 0
            value = _number(ctrl, self.labels[key], minimum=minimum, decimal=key in ("timeout_s", "retry_backoff_s"))
            if key == "timeout_s" and value == 0:
                raise ValueError("Timeout must be positive or blank.")
            # Resume fingerprints cover the original JSON, including omitted
            # defaults and the distinction between integers and floats.
            if key in initial and initial[key] == value:
                job[key] = initial[key]
            elif key in initial or value != self.defaults.get(key):
                job[key] = value
        self.owner.update_draft("set_job", job, selected=name)


def queue_args(path, out, token, resume):
    args = ["queue", "run", str(path), "--out", str(out), "--expect-plan", token]
    if resume:
        args.extend(("--resume-from", str(resume)))
    return args


class QueueRunForm(Form):
    def __init__(self, owner, plan, *, resume=None):
        super().__init__(owner, "Run this queue locally", "Resume queue" if resume else "Start queue")
        self.plan, self.resume = plan, resume
        self.root = owner.draft.path.parent
        self.resize(570, 0)
        limits = plan["limits"]
        jobs = plan["jobs"]
        self.body.addWidget(text("  ·  ".join((
            count_text(len(jobs), "job"), count_text(limits["cores"], "core"),
            f"{limits['memory_mb']:,} MiB", count_text(len(limits["gpu_ids"]), "GPU"))), "label", wrap=True))
        self.body.addWidget(text("Only run scripts and modules you trust. They use your account permissions. "
                                 "Keep this window open until the queue finishes.", "warning", wrap=True))
        listing = QPlainTextEdit("\n".join(
            f"{j['id']}    {j.get('script') or j.get('workflow')}" for j in jobs))
        listing.setAccessibleName("Approved job targets")
        listing.setReadOnly(True)
        listing.setObjectName("code")
        listing.setFixedHeight(min(144, 48 + 19 * len(jobs)))
        self.body.addWidget(listing)
        if resume:
            self.body.addWidget(text(f"Reuse verified successes from {resume.name}. Keep the previous folder.",
                                     "muted", wrap=True))
        base = self.root / "queues"
        n = 1
        while os.path.lexists(base / f"batch-{n:03}"):
            n += 1
        self.out = QLineEdit(str(base / f"batch-{n:03}"))
        self.out.setAccessibleName("New queue output directory")
        self.body.addWidget(text("New queue directory", "label"))
        row = layout(horizontal=True, gap=8)
        self.pick = _browse(row, self.out, self.browse)
        self.body.addLayout(row)
        self.command = QLineEdit()
        self.command.setReadOnly(True)
        self.field("Equivalent command", self.command, "Run from the queue plan's folder.")
        self.out.textChanged.connect(self.refresh)
        self.refresh()
        self.submit.setAutoDefault(False)
        self.submit.setDefault(False)
        self.cancel.setDefault(True)
        self.cancel.setFocus()

    def refresh(self):
        args = queue_args(self.owner.draft.path, self.root / self.out.text(), self.plan["confirmation_sha256"], self.resume)
        self.command.setText(shlex.join(["praxic", *args]))
        self.command.setCursorPosition(0)

    def browse(self):
        path, _ = QFileDialog.getSaveFileName(self, "New queue directory", self.out.text(), "Folder name (*)",
                                               options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if path:
            self.out.setText(path)

    def commit(self):
        out = self.root / self.out.text()
        if os.path.lexists(out):
            raise ValueError("Choose a new directory for the queue.")
        self.owner.launch(self.plan, out, self.resume)
