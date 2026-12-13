"""A native visual editor for Praxic workflow files. Opening a graph never launches it."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QMainWindow, QMenu, QMessageBox, QSizePolicy, QWidget,
)

from ._studio import StudioWindow, show_window
from ._studio_widgets import button, divider, layout, symbol, text
from ._workflow_forms import ERRORS, FD, AddFile, count_text
from ._workflow_graph import WorkflowGraph
from ._workflow_inspector import Inspector, tool
from ._workflow_run import PlanForm, RunForm, Runner, project_env, settings_for
from .authoring import WorkflowDraft
from .config import config_path
from .workflow import WorkflowError


class WorkflowWindow(QMainWindow):
    @classmethod
    def from_path(cls, path, *, blank=False):
        if blank:
            draft = WorkflowDraft(path)
            if not draft.root.is_dir():
                raise WorkflowError("Choose an existing folder for the workflow.")
            if os.path.lexists(draft.path):
                raise WorkflowError("A workflow already exists here. Open it or choose another folder.")
        else:
            draft = WorkflowDraft.open(path)
        return cls(draft)

    def __init__(self, draft):
        super().__init__()
        self.draft = draft
        self.saved = self._identity() if draft.path.exists() else None
        self.history, self.future = [], []
        self.runner = self.last_run = self.result = None
        self.selected = next(iter(draft.modules), "")
        self.setMinimumSize(840, 550)
        self.resize(1340, 800)
        container = QWidget()
        self.setCentralWidget(container)
        outer = layout(container)
        outer.addWidget(self._header())
        middle = layout(horizontal=True)
        outer.addLayout(middle, 1)
        workspace = layout()
        middle.addLayout(workspace, 1)
        self.graph = WorkflowGraph()
        self.graph.nodeSelected.connect(self.select)
        workspace.addWidget(self._toolbar())
        workspace.addWidget(self.graph, 1)
        self.inspector = Inspector(self)
        middle.addWidget(self.inspector)
        outer.addWidget(self._footer())
        for shortcut, action in (
            (QKeySequence.StandardKey.Save, self.save), (QKeySequence.StandardKey.Open, self.open_file),
            (QKeySequence.StandardKey.Undo, self.undo), (QKeySequence.StandardKey.Redo, self.redo),
            (QKeySequence.StandardKey.Refresh, self.reload), (QKeySequence("Ctrl+Return"), self.confirm_run),
        ):
            QShortcut(shortcut, self, activated=action)
        self._refresh()

    def _header(self):
        bar = QFrame()
        bar.setObjectName("top")
        bar.setFixedHeight(64)
        row = layout(bar, horizontal=True, margins=(20, 0, 20, 0), gap=10)
        row.addWidget(symbol("logo", size=28))
        row.addWidget(text("Praxic", "brand"))
        self.studio_label = text("Studio", "studio")
        row.addWidget(self.studio_label)
        row.addSpacing(10)
        self.files = button(" Workflow", image="folder", role="quiet")
        menu = QMenu(self.files)
        menu.addAction("Open workflow…", self.open_file)
        menu.addAction("Reload from disk", self.reload)
        menu.addSeparator()
        menu.addAction("Open saved run…", self.open_run)
        menu.addAction("Compare with snapshot…", self.compare_snapshot)
        menu.addSeparator()
        self.approve_action = menu.addAction("Prepare agent job…", self.approve)
        menu.addAction("Project settings…", self.settings)
        self.files.setMenu(menu)
        self.files.setAccessibleName("Workflow and project menu")
        self.files.setToolTip("Open a workflow, a saved run or project settings")
        row.addWidget(self.files)
        self.project_name = text(self.draft.root.name, "muted")
        self.project_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.project_name.setToolTip(str(self.draft.path))
        row.addWidget(self.project_name, 1)
        self.settings_button = tool("setup", "Project settings", self.settings)
        row.addWidget(self.settings_button)
        self.pack_button = button(" Share…", image="export", role="quiet", action=self.share)
        self.pack_button.setToolTip("Preview the project inventory and save an offline archive")
        row.addWidget(self.pack_button)
        self.save_button = button("Save", action=self.save)
        self.save_button.setToolTip("Save the validated workflow (Ctrl+S)")
        self.plan_button = button("Plan", action=self.plan)
        self.run_button = button("Run…", role="primary", action=self.confirm_run)
        self.run_button.setToolTip("Choose limits and confirm execution (Ctrl+Enter)")
        for control in (self.save_button, self.plan_button, self.run_button):
            row.addWidget(control)
        return bar

    def _toolbar(self):
        bar = QFrame()
        bar.setObjectName("bar")
        row = layout(bar, horizontal=True, margins=(15, 9, 15, 9), gap=6)
        self.input_button = button(" Input", image="plus", action=lambda: AddFile(self, module=False).exec())
        self.module_button = button(" Module", image="plus", action=lambda: AddFile(self, module=True).exec())
        self.undo_button = tool("undo", "Undo edit (Ctrl+Z)", self.undo)
        self.redo_button = tool("redo", "Redo edit (Ctrl+Shift+Z)", self.redo)
        row.addWidget(self.input_button)
        row.addWidget(self.module_button)
        row.addSpacing(5)
        row.addWidget(self.undo_button)
        row.addWidget(self.redo_button)
        row.addStretch()
        self.counts = text("", "caption")
        row.addWidget(self.counts)
        row.addSpacing(5)
        for image, title, action in (("minus", "Zoom out", self.graph.zoom_out),
                                     ("plus", "Zoom in", self.graph.zoom_in),
                                     ("fit", "Fit graph (0)", self.graph.fit_graph)):
            row.addWidget(tool(image, title, action))
        return bar

    def _footer(self):
        footer = QFrame()
        footer.setObjectName("bottom")
        row = layout(footer, horizontal=True, margins=(18, 12, 19, 12), gap=10)
        self.filename = text(self.draft.path.name, "mono")
        self.filename.setMaximumWidth(185)
        self.filename.setToolTip(str(self.draft.path))
        row.addWidget(self.filename)
        rule = divider(vertical=True)
        rule.setFixedHeight(19)
        row.addWidget(rule)
        self.notice = text("", "notice", wrap=True)
        self.notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.notice, 1)
        self.impact_button = button("Check changes", role="quiet", action=self.check_changes)
        self.results_button = button(" Results…", image="review", role="link", action=self.results)
        self.stop_button = button("Stop run", action=self.stop)
        for control in (self.impact_button, self.results_button, self.stop_button):
            row.addWidget(control)
        return footer

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 1050
        self.inspector.setFixedWidth(325 if narrow else 380)
        self.studio_label.setVisible(not narrow)
        self.counts.setVisible(not narrow)

    def _identity(self):
        return json.dumps(self.draft.data, allow_nan=False)

    @property
    def dirty(self):
        return self.saved != self._identity()

    def _message(self, message, kind=""):
        self.notice.setToolTip(message)
        self.notice.setText(message if len(message) < 225 else message[:222] + "…")
        self.notice.setProperty("severity", kind)
        self.notice.style().unpolish(self.notice)
        self.notice.style().polish(self.notice)

    def select(self, name):
        self.selected = name or ""
        self.graph.select(self.selected)
        self.inspector.refresh()

    def _capture(self):
        return deepcopy(self.draft.data), dict(self.draft.modules), self.selected

    def modify(self, method, *args, select=None, **options):
        """Apply one edit, retaining the file revision independently of undo history."""
        if self.runner:
            raise WorkflowError("Wait for this run to finish before editing.")
        previous = self._capture()
        before = self._identity()
        getattr(self.draft, method)(*args, **options)
        if self._identity() != before:
            self.history.append(previous)
            del self.history[:-64]
            self.future.clear()
        if select is not None:
            self.selected = select
        self._refresh()

    def change(self, method, *args, select=None):
        try:
            self.modify(method, *args, select=select)
        except ERRORS as exc:
            self._message(str(exc), "error")

    def _move(self, old, target):
        if old and not self.runner:
            target.append(self._capture())
            self.draft.data, self.draft.modules, self.selected = old.pop()
            self._refresh()

    def undo(self):
        self._move(self.history, self.future)

    def redo(self):
        self._move(self.future, self.history)

    def _refresh(self):
        busy = self.runner is not None
        self.graph.set_draft(self.draft)
        self.select(self.selected)
        self.setWindowTitle(f"{self.draft.root.name}{' *' if self.dirty else ''} · Praxic Studio")
        self.undo_button.setEnabled(bool(self.history) and not busy)
        self.redo_button.setEnabled(bool(self.future) and not busy)
        self.save_button.setEnabled(self.dirty and not busy)
        self.pack_button.setEnabled(not busy and not self.dirty)
        self.approve_action.setEnabled(not busy and not self.dirty)
        self.stop_button.setVisible(busy)
        self.stop_button.setEnabled(busy)
        ready = bool(self.last_run) and not busy
        self.results_button.setVisible(ready)
        self.impact_button.setVisible(ready and (self.last_run / "workflow-snapshot.json").is_file())
        for widget in (self.input_button, self.module_button, self.inspector, self.files, self.settings_button):
            widget.setEnabled(not busy)
        try:
            workflow = self.draft.validate()
        except ERRORS as exc:
            self.counts.setText("Incomplete")
            self._message(str(exc) if self.draft.modules else "Start by adding a module and its input files.", "warn")
        else:
            n = len(workflow.nodes)
            b = workflow.branches
            self.counts.setText(f"{n} module{'s' if n != 1 else ''}  ·  {b:,} branch{'es' if b != 1 else ''}")
            self._message("Unsaved workflow changes" if self.dirty else "Workflow validated", "warn" if self.dirty else "ok")
        self.plan_button.setEnabled(not busy)
        self.run_button.setEnabled(not busy and bool(self.draft.modules))

    def save(self):
        if self.runner:
            return False
        try:
            self.draft.save()
        except ERRORS as exc:
            self._message(str(exc), "error")
            return False
        self.saved = self._identity()
        self._refresh()
        self._message("Saved workflow", "ok")
        return True

    def _guard(self):
        if self.runner:
            self._message("Stop the active run or wait for it to finish before closing.", "warn")
            return False
        if not self.dirty:
            return True
        actions = QMessageBox.StandardButton
        reply = QMessageBox.question(self, "Unsaved workflow", "Save changes to the workflow first?",
                                     actions.Save | actions.Discard | actions.Cancel, actions.Cancel)
        return reply == actions.Discard or (reply == actions.Save and self.save())

    def closeEvent(self, event):
        if self._guard():
            event.accept()
        else:
            event.ignore()

    def reload(self):
        if not self._guard():
            return
        try:
            self.draft = WorkflowDraft.open(self.draft.path)
        except ERRORS as exc:
            self._message(str(exc), "error")
            return
        self.history.clear()
        self.future.clear()
        self.selected = next(iter(self.draft.modules), "")
        self.saved = self._identity()
        self._refresh()

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open a workflow", str(self.draft.root),
                                               "Workflows (*.json)", options=FD)
        if path:
            try:
                show_window(WorkflowWindow.from_path(path))
            except ERRORS as exc:
                self._message(str(exc), "error")

    def settings(self):
        env = project_env(self.draft.root)
        paths = {"project": self.draft.root / "praxic.json", "machine": config_path("machine", env=env)}
        if env.get("PRAXIC_CONFIG"):
            paths["project"] = config_path(env=env)
        try:
            show_window(StudioWindow(paths=paths, env=env))
        except ERRORS as exc:
            self._message(str(exc), "error")

    def approve(self):
        from ._workflow_approval import ApprovalForm
        try:
            self._saved_workflow()
            form = ApprovalForm(self)
            if form.exec():
                self._message(f"Prepared {form.result['manifest']}. No server started.", "ok")
        except ERRORS as exc:
            self._message(str(exc), "error")

    def share(self):
        from ._workflow_handoff import PackForm
        try:
            self._saved_workflow()
            PackForm(self).exec()
        except ERRORS as exc:
            self._message(str(exc), "error")

    def plan(self):
        try:
            PlanForm(self, self.draft.validate()).exec()
        except ERRORS as exc:
            self._message(str(exc), "error")

    def _saved_workflow(self):
        if self.dirty:
            raise WorkflowError("Save the workflow first (Ctrl+S).")
        # A check with an unchanged draft leaves the original bytes intact.
        self.draft.save()
        workflow = self.draft.validate()
        if any(m.manifest_sha256 != self.draft.modules[n].manifest_sha256 for n, m in workflow.modules.items()):
            raise WorkflowError("A module manifest changed. Reload the workflow (F5) to review its ports and settings.")
        return workflow

    def confirm_run(self):
        if self.runner:
            return
        try:
            RunForm(self, self._saved_workflow()).exec()
        except ERRORS as exc:
            self._message(str(exc), "error")

    def start_run(self, out, cores, limit, timeout, *, settings_id=None, select=None, snapshot_id=None):
        if self.runner:
            raise WorkflowError("This editor already has a running workflow.")
        self._saved_workflow()
        if settings_id is None:
            settings_id = settings_for(self.draft.root).fingerprint()
        self.last_run = self.result = None
        self.run_directory = out
        self.runner = Runner(self)
        self.runner.complete.connect(self._finished)
        self._refresh()
        self._message(f"Running {out.name}  ·  {count_text(cores, 'core')}  ·  up to {count_text(limit, 'new request')}")
        self.runner.launch(self.draft.path, out, cores, limit, timeout, settings_id,
                           select=select, snapshot_id=snapshot_id)

    def stop(self):
        if self.runner:
            self.stop_button.setEnabled(False)
            self._message("Stopping the current workflow…", "warn")
            self.runner.stop()

    def _finished(self, data):
        self.runner.deleteLater()
        self.runner = None
        self.result = data
        self._refresh()
        if data.get("status") in ("ok", "partial", "failed", "changed") and (self.run_directory / "report.json").is_file():
            self.last_run = self.run_directory
            self._refresh()
            if "branches" in data and data["status"] in ("ok", "partial"):
                state = "Complete" if data["status"] == "ok" else "Partial"
                self._message(f"{state}  ·  {count_text(data['branches'], 'branch', 'es')}  ·  {data['cache_misses']} ran  ·  "
                              f"{data['cache_hits']} cached  ·  {data['reused']} shared  ·  {self.last_run.name}",
                              "ok" if state == "Complete" else "warn")
                return
        self._message(data.get("error", "Workflow failed. Check the saved run."), "error")

    def open_run(self):
        path = QFileDialog.getExistingDirectory(self, "Open saved run", str(self.draft.root), options=FD)
        if path:
            if not (Path(path) / "report.json").is_file():
                self._message("Select a directory containing report.json.", "error")
                return
            self.last_run = Path(path)
            self._refresh()
            self.results()

    def results(self):
        from ._workflow_results import ResultsForm
        if self.last_run:
            try:
                ResultsForm(self, self.last_run).exec()
            except ERRORS as exc:
                self._message(str(exc), "error")

    def compare_snapshot(self):
        path, _ = QFileDialog.getOpenFileName(self, "Compare with saved snapshot", str(self.draft.root),
                                               "Snapshots (*.json)", options=FD)
        if path:
            self._compare(path)

    def check_changes(self):
        self._compare(self.last_run / "workflow-snapshot.json")

    def _compare(self, path):
        from ._workflow_results import ImpactForm
        try:
            self._saved_workflow()
            ImpactForm(self, path).exec()
        except ERRORS as exc:
            self._message(str(exc), "error")
