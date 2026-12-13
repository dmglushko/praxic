"""Plan, run and monitor a local queue using the same files as the CLI."""

from __future__ import annotations

import json
import os
import sys
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFrame, QHeaderView, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QScrollArea, QTableView, QWidget,
)

from ._queue_forms import JobForm, LimitsForm, QueueRunForm, queue_args
from ._queue_status import (
    DONE, LIVE, Capacity, History, JobList, LogForm, PoolForm, check_rows, read_status, report_dir, state_detail,
)
from ._studio import show_window
from ._studio_task import perform
from ._studio_widgets import button, divider, layout, symbol, text
from ._workflow_forms import ERRORS, FD, Form, count_text
from ._workflow_inspector import field_text, tool
from ._workflow_results import ResultsForm
from ._workflow_run import prepare_command
from .config import load_config
from .queue import _limits, request_queue_control
from .queue_draft import QueueDraft


def open_queue(owner, kind):
    if kind == "new":
        file, _ = QFileDialog.getSaveFileName(owner, "New queue plan", "queue.json", "Queue plan (*.json)",
                                               options=FD | QFileDialog.Option.DontConfirmOverwrite)
    elif kind == "open":
        file, _ = QFileDialog.getOpenFileName(owner, "Open queue plan", "", "Queue plan (*.json)", options=FD)
    else:
        file = QFileDialog.getExistingDirectory(owner, "Monitor a queue directory", options=FD)
    if file:
        show_window(QueueWindow.from_path(file, kind=kind))


class QueueWindow(QMainWindow):
    @classmethod
    def from_path(cls, path, *, kind="open"):
        if kind == "monitor":
            directory = Path(path).absolute()
            return cls(directory=directory, snapshot=read_status(directory))
        if kind == "new":
            if os.path.lexists(path):
                raise ValueError("This path already exists. Open the plan or choose another name.")
            draft = QueueDraft(path, project_directory=True)
        else:
            draft = QueueDraft.open(path, project_directory=True)
            check_rows(draft.data["jobs"])
            if not isinstance(draft.data.get("limits", {}), dict):
                raise ValueError("Expected a queue limits object.")
        return cls(draft=draft)

    def __init__(self, *, draft=None, directory=None, snapshot=None):
        super().__init__()
        self.draft = draft
        self.directory = directory
        self.snapshot = snapshot
        self.launched_pool = None
        self.process = None
        self.signature = None
        self.stderr = bytearray()
        self.timer = QTimer(self)
        self.timer.setInterval(350)
        self.timer.timeout.connect(self.refresh)
        self.setMinimumSize(900, 555)
        self.resize(1250, 750)
        self.setWindowTitle("Local queue · Praxic Studio")
        container = QWidget()
        self.setCentralWidget(container)
        outer = layout(container)
        outer.addWidget(self._header())
        split = layout(horizontal=True)
        outer.addLayout(split, 1)
        main = layout(margins=(24, 21, 24, 18), gap=15)
        split.addLayout(main, 1)
        title = layout(horizontal=True, gap=9)
        title.addWidget(text("Local queue", "title"))
        self.state = text("", "emphasis")
        title.addWidget(self.state)
        title.addStretch()
        self.limits_button = button(" Capacity", image="setup", role="quiet", action=self.edit_limits)
        title.addWidget(self.limits_button)
        self.pool_button = button(" Shared pool…", image="machine", role="link", action=self.inspect_pool)
        title.addWidget(self.pool_button)
        main.addLayout(title)
        self.capacity = Capacity()
        main.addWidget(self.capacity)
        bar = layout(horizontal=True, gap=8)
        self.counts = field_text("", "muted")
        bar.addWidget(self.counts, 1)
        self.add = button(" Add job", image="plus", action=self.add_job)
        bar.addWidget(self.add)
        main.addLayout(bar)
        self.table = self._table()
        main.addWidget(self.table, 1)
        self.history = History()
        main.addWidget(self.history)
        self.caption = text("", "caption", wrap=True)
        main.addWidget(self.caption)
        self.sidebar = self._details()
        split.addWidget(self.sidebar)
        outer.addWidget(self._footer())
        self._render()
        if self.snapshot and self.snapshot["state"] in LIVE:
            self.timer.start()
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.save)
        QShortcut(QKeySequence.StandardKey.Refresh, self, activated=self.reload)
        QShortcut(QKeySequence.StandardKey.Open, self, activated=lambda: self.browse("open"))
        QShortcut(QKeySequence.StandardKey.New, self, activated=lambda: self.browse("new"))

    def _header(self):
        frame = QFrame()
        frame.setObjectName("top")
        frame.setFixedHeight(64)
        bar = layout(frame, horizontal=True, margins=(20, 0, 20, 0), gap=10)
        bar.addWidget(symbol("logo", size=28))
        bar.addWidget(text("Praxic", "brand"))
        bar.addWidget(text("Studio", "studio"))
        self.files = button(" Queues", image="folder", role="quiet")
        menu = QMenu(self.files)
        for key, title in (("new", "New queue…"), ("open", "Open plan…"), ("monitor", "Monitor directory…")):
            menu.addAction(title, lambda checked=False, k=key: self.browse(k))
        menu.addAction("Reload", self.reload)
        self.files.setMenu(menu)
        bar.addWidget(self.files)
        self.name = field_text("", "muted")
        bar.addWidget(self.name, 1)
        self.save_button = button("Save", action=self.save)
        self.preview_button = button("Plan", action=self.preview)
        self.run_button = button("Run queue…", role="primary", action=self.confirm)
        self.pause_button = button("Pause", action=self.toggle)
        self.cancel_button = button("Cancel queue", action=self.cancel)
        self.back_button = button("Edit plan", action=self.edit_plan)
        self.resume_button = button("Resume…", role="primary", action=lambda: self.confirm(resume=self.directory))
        for ctrl in (self.save_button, self.preview_button, self.run_button, self.pause_button,
                     self.cancel_button, self.back_button, self.resume_button):
            bar.addWidget(ctrl)
        return frame

    def _table(self):
        table = QTableView()
        table.setAccessibleName("Queue jobs")
        self.model = JobList(table)
        table.setModel(self.model)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(46)
        head = table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setMinimumSectionSize(60)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.selectionModel().currentRowChanged.connect(self._selection)
        table.doubleClicked.connect(self.edit_job)
        return table

    def _details(self):
        sidebar = QFrame()
        sidebar.setObjectName("inspector")
        box = layout(sidebar)
        head = layout(horizontal=True, margins=(18, 19, 16, 15), gap=8)
        head.addWidget(text("Job details", "section"), 1)
        self.edit = tool("edit", "Edit selected job", self.edit_job)
        self.remove = tool("trash", "Remove selected job", self.remove_job)
        head.addWidget(self.edit)
        head.addWidget(self.remove)
        box.addLayout(head)
        box.addWidget(divider())
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.addWidget(self.scroll, 1)
        buttons = layout(horizontal=True, margins=(15, 14, 15, 14), gap=8)
        self.logs = button("View log", action=self.log)
        self.results = button(" Results…", image="review", role="link", action=self.open_results)
        buttons.addWidget(self.logs)
        buttons.addWidget(self.results)
        box.addLayout(buttons)
        return sidebar

    def _footer(self):
        bar = QFrame()
        bar.setObjectName("bottom")
        row = layout(bar, horizontal=True, margins=(20, 10, 20, 10), gap=10)
        self.reload_button = tool("reset", "Refresh from disk (F5)", self.reload)
        self.notice = field_text("", "notice")
        row.addWidget(self.reload_button)
        row.addWidget(self.notice, 1)
        return bar

    def _message(self, value, severity=""):
        self.notice.setToolTip(value)
        self.notice.setText(value[:230] + ("…" if len(value) > 230 else ""))
        self.notice.setProperty("severity", severity)
        self.notice.style().unpolish(self.notice)
        self.notice.style().polish(self.notice)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 1130
        self.sidebar.setFixedWidth(280 if narrow else 335)
        for i, size in enumerate((106, 70, 87, 67, 94), 1):
            self.table.setColumnWidth(i, size - (6 if narrow and i > 1 else 0))

    def browse(self, kind):
        try:
            open_queue(self, kind)
        except ERRORS as exc:
            self._message(str(exc), "error")

    def current(self):
        row = self.table.currentIndex().row()
        return self.model.jobs[row] if 0 <= row < len(self.model.jobs) else None

    def _selection(self, *_):
        job = self.current()
        page = QWidget()
        card = layout(page, margins=(18, 18, 18, 18), gap=8)
        self.edit.setEnabled(bool(job))
        self.remove.setEnabled(bool(job))
        self.logs.setEnabled(bool(job and self.snapshot and job.get("attempts")))
        self.results.setEnabled(bool(job and self.snapshot and report_dir(self.directory, job)))
        if not job:
            card.addWidget(text("Select a job to inspect its inputs and resource requests.", "muted", wrap=True))
        else:
            card.addWidget(field_text(job["id"], "resource"))
            kind = "workflow" if "workflow" in job else "script"
            target = Path(job[kind])
            if self.draft and target.is_relative_to(self.draft.path.parent):
                target = target.relative_to(self.draft.path.parent)
            card.addWidget(field_text(f"{kind.capitalize()}  ·  {target}", "mono"))
            if job.get("reason"):
                card.addWidget(field_text(state_detail(job), "emphasis" if job.get("state") != "failed" else "invalid"))
            sections = [
                ("Depends on", ", ".join(job.get("depends_on", [])) or "No prerequisites"),
                ("CPU cores", str(job.get("cores", 1))),
                ("Memory reserved", f"{job.get('memory_mb', 0):,} MiB"),
                ("GPUs requested", str(job.get("gpus", 0))),
                ("Priority", str(job.get("priority", 0))),
                ("Retries", str(job.get("retries", 0))),
                ("Retry delay", f"{job.get('retry_backoff_s', 0)} s"),
                ("Timeout", f"{job['timeout_s']} s" if "timeout_s" in job else "None"),
            ]
            if job.get("cpu_ids"):
                sections.append(("Assigned CPUs", ", ".join(map(str, job["cpu_ids"]))))
            if job.get("gpu_ids"):
                sections.append(("Assigned GPUs", ", ".join(map(str, job["gpu_ids"]))))
            if job.get("inputs"):
                sections.append(("Tracked files", ", ".join(job["inputs"])))
            for key, value in sections:
                card.addWidget(divider())
                row = layout(horizontal=True, margins=(0, 4, 0, 4), gap=12)
                row.addWidget(text(key, "caption"))
                detail = field_text(value)
                detail.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                row.addWidget(detail, 1)
                card.addLayout(row)
        card.addStretch()
        if old := self.scroll.takeWidget():
            old.deleteLater()
        self.scroll.setWidget(page)

    def _render(self, selected=None):
        selected = selected or (self.current() or {}).get("id")
        editing = self.snapshot is None and self.process is None
        data = self.snapshot or self.draft.data
        jobs = data["jobs"]
        state = self.snapshot["state"] if self.snapshot else (
            "starting" if self.process else "draft" if self.draft.dirty else "ready"
        )
        live = state in LIVE
        self.state.setText(state.capitalize())
        self.state.setObjectName("invalid" if state in ("failed", "cancelled", "interrupted") else
                                 "warning" if state in ("paused", "cancelling") else "emphasis")
        self.state.style().unpolish(self.state)
        self.state.style().polish(self.state)
        self.history.update_events(data.get("events", []))
        self.name.setText(self.directory.name if self.directory else self.draft.path.name)
        self.name.setToolTip(str(self.directory or self.draft.path))
        for ctrl in (self.save_button, self.preview_button, self.run_button, self.add,
                     self.edit, self.remove, self.limits_button):
            ctrl.setVisible(editing)
        self.save_button.setEnabled(bool(editing and self.draft.dirty))
        self.run_button.setEnabled(bool(editing and jobs))
        self.preview_button.setEnabled(bool(editing and jobs))
        self.pool_button.setVisible(bool(self.snapshot and data.get("resource_pool")))
        self.pool_button.setToolTip(data.get("resource_pool", ""))
        self.logs.setVisible(not editing)
        self.results.setVisible(not editing)
        self.cancel_button.setVisible(live)
        self.cancel_button.setEnabled(state != "cancelling")
        self.pause_button.setVisible(live and state != "cancelling")
        self.pause_button.setText("Continue" if state == "paused" else "Pause")
        self.pause_button.setEnabled(True)
        for ctrl in (self.back_button, self.resume_button):
            ctrl.setVisible(bool(state in DONE and self.draft and not self.process))
        self.model.update_jobs(jobs)
        if jobs:
            index = next((i for i, j in enumerate(jobs) if j["id"] == selected), 0)
            self.table.selectRow(index)
        self._selection()
        self.counts.setText(count_text(len(jobs), "job") + ("  ·  " + "  ·  ".join(
            f"{sum(j.get('state') == k for j in jobs)} {k}" for k in ("running", "pending", "succeeded")
        ) if self.snapshot else "  ·  Select a row to inspect requests"))
        if self.snapshot and data.get("resource_pool"):
            self.caption.setText("These reservations cover this queue. Open Shared pool to see all queues.")
        else:
            self.caption.setText("Capacity shows active reservations. Memory is not a hard limit."
                                 if jobs else "Add a workflow or a Python experiment to get started.")
        if self.snapshot:
            limits = self.snapshot["limits"]
        else:
            try:
                machine = load_config(directory=self.draft.path.parent).queue_limits()
                limits = _limits(data.get("limits", {}), None, None, None, machine)
            except ERRORS as exc:
                self.capacity.hide()
                self._message(str(exc), "error")
                return
        self.capacity.show()
        self.capacity.update_usage(limits, jobs)
        if editing:
            self._message("Unsaved queue" if self.draft.dirty else "Plan loaded. No jobs have been started.",
                          "warn" if self.draft.dirty else "")
        elif self.snapshot:
            self._message(f"Queue directory   ·   {self.directory.name}", "ok" if state == "succeeded" else
                          "error" if state in ("failed", "interrupted") else "")
            self.notice.setToolTip(str(self.directory))

    def update_draft(self, method, *args, selected=None, **options):
        old = deepcopy(self.draft.data)
        try:
            getattr(self.draft, method)(*args, **options)
            check_rows(self.draft.data["jobs"])
            if method == "set_limits":
                machine = load_config(directory=self.draft.path.parent).queue_limits()
                _limits(self.draft.data.get("limits", {}), None, None, None, machine)
        except ERRORS:
            self.draft.data = old
            raise
        self._render(selected)

    def add_job(self):
        JobForm(self).exec()

    def edit_job(self):
        if not self.snapshot and not self.process and self.current():
            JobForm(self, self.current()).exec()

    def remove_job(self):
        try:
            if self.current():
                self.update_draft("remove_job", self.current()["id"])
        except ERRORS as exc:
            self._message(str(exc), "error")

    def edit_limits(self):
        LimitsForm(self).exec()

    def save(self):
        if not self.draft or self.snapshot or self.process:
            return False
        try:
            perform(self, "Checking all declared files and saving…", self.draft.save)
        except ERRORS as exc:
            self._message(str(exc), "error")
            return False
        self._render()
        self._message("Saved queue plan", "ok")
        return True

    def _guard(self):
        if self.process:
            self._message("Cancel the queue or wait for it to finish before closing this window.", "warn")
            return False
        if not self.draft or not self.draft.dirty:
            return True
        options = QMessageBox.StandardButton
        answer = QMessageBox.question(self, "Unsaved queue", "Save changes to this plan first?",
                                      options.Save | options.Discard | options.Cancel, options.Cancel)
        return answer == options.Discard or (answer == options.Save and self.save())

    def closeEvent(self, event):
        if self._guard():
            self.timer.stop()
            event.accept()
        else:
            event.ignore()

    def reload(self):
        if self.directory:
            self.signature = None
            self.refresh()
        elif self._guard():
            try:
                draft = QueueDraft.open(self.draft.path, project_directory=True)
                check_rows(draft.data["jobs"])
                self.draft = draft
                self._render()
            except ERRORS as exc:
                self._message(str(exc), "error")

    def edit_plan(self):
        if self.draft and not self.process:
            self.timer.stop()
            self.snapshot = self.directory = self.signature = None
            self._render()

    def _plan(self):
        return perform(self, "Validating the plan and hashing tracked files…", self.draft.validate)

    def preview(self):
        try:
            plan = self._plan()
        except ERRORS as exc:
            self._message(str(exc), "error")
            return
        dialog = Form(self, "Queue plan", "Close")
        dialog.resize(700, 550)
        dialog.cancel.hide()
        dialog.body.addWidget(text("No jobs have run. These hashes cover the files and settings used for confirmation.",
                                   "muted", wrap=True))
        listing = QPlainTextEdit(json.dumps(plan, ensure_ascii=False, indent=2))
        listing.setAccessibleName("Validated queue plan")
        listing.setObjectName("code")
        listing.setReadOnly(True)
        dialog.body.addWidget(listing, 1)
        dialog.exec()

    def confirm(self, checked=False, *, resume=None):
        if not self.draft or self.process:
            return
        if self.draft.dirty:
            self._message("Save this plan before starting the queue.", "warn")
            return
        try:
            QueueRunForm(self, self._plan(), resume=resume).exec()
        except ERRORS as exc:
            self._message(str(exc), "error")

    def launch(self, plan, out, resume, resource_pool=None):
        if self.process:
            raise ValueError("This window already has a running queue.")
        args = queue_args(self.draft.path, out, plan["confirmation_sha256"], resume, resource_pool)
        self.launched_pool = plan.get("resource_pool")
        self.directory = out
        self.snapshot = self.signature = None
        self.stderr.clear()
        self.process = proc = QProcess(self)
        prepare_command(proc, self.draft.path.parent)
        proc.setStandardOutputFile(QProcess.nullDevice())
        proc.readyReadStandardError.connect(self._read_error)
        proc.finished.connect(self._finished)
        proc.errorOccurred.connect(self._error)
        self._render()
        self._message("Checking confirmed limits and file digests…")
        self.timer.start()
        proc.start(sys.executable, ["-P", "-m", "praxic", *args])

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._finished(-1)

    def _read_error(self):
        if self.process:
            self.stderr.extend(bytes(self.process.readAllStandardError()))
            del self.stderr[:-8192]

    def _finished(self, code, _status=None):
        if not self.process:
            return
        self._read_error()
        self.process.deleteLater()
        self.process = None
        self.timer.stop()
        self.refresh()
        if not self.snapshot:
            self.edit_plan()
        else:
            self._render()
        if code and (self.stderr or not self.snapshot):
            error = self.stderr.decode("utf-8", "replace").strip()
            self._message(error or f"Queue process exited with status {code}.", "error")

    def refresh(self):
        if not self.directory:
            return
        try:
            info = (self.directory / "status.json").lstat()
            signature = info.st_ino, info.st_size, info.st_mtime_ns
            if signature == self.signature:
                return
            self.snapshot = read_status(self.directory)
            self.signature = signature
        except FileNotFoundError:
            if not self.process or self.snapshot:
                self._message("Status is unavailable. Check the queue directory.", "warn")
            return
        except ERRORS as exc:
            self._message(str(exc), "error")
            return
        self._render()
        if self.snapshot["state"] in DONE:
            self.timer.stop()

    def control(self, action):
        try:
            directory = self.directory
            perform(self, "Sending the request to the queue…", lambda: request_queue_control(directory, action))
        except ERRORS as exc:
            self._message(str(exc), "error")
            return
        self._message(f"Requested {action}. Waiting for the scheduler…", "warn")
        self.pause_button.setEnabled(False)
        if action == "cancel":
            self.cancel_button.setEnabled(False)
        # Re-read even if the request raced with an already committed transition.
        self.signature = None
        self.timer.start()

    def toggle(self):
        self.control("continue" if self.snapshot["state"] == "paused" else "pause")

    def cancel(self):
        buttons = QMessageBox.StandardButton
        if QMessageBox.question(self, "Cancel this queue?",
                                "Stop active jobs and cancel pending jobs? Completed results will be kept.",
                                buttons.Yes | buttons.No, buttons.No) == buttons.Yes:
            self.control("cancel")

    def inspect_pool(self):
        if self.snapshot and (path := self.snapshot.get("resource_pool")):
            form = PoolForm(self, path, confirmed=path == self.launched_pool)
            form.exec()
            form.deleteLater()

    def log(self):
        if self.current():
            LogForm(self, self.current()).exec()

    def open_results(self):
        job = self.current()
        if job and (run := report_dir(self.directory, job)):
            # Use local paths only. A shared status file may refer to another host.
            workflow = None
            if self.draft and "workflow" in job:
                target = Path(job["workflow"])
                workflow = target / "workflow.json" if target.is_dir() else target
            try:
                ResultsForm(self, run, workflow=workflow or False).exec()
            except ERRORS as exc:
                self._message(str(exc), "error")
