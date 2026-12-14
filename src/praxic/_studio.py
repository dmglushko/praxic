"""Desktop editor for the same configuration files used by the headless commands."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Event

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QHeaderView, QLineEdit, QMainWindow,
    QMenu, QMessageBox, QScrollArea, QSizePolicy, QTableWidget, QTableWidgetItem, QWidget,
)

from ._format import format_bytes
from ._studio_style import ACCENT, BLUE, MUTED, apply_style, icon
from ._studio_widgets import FieldRow, button, display, divider, layout, panel, symbol, text
from .config import (
    FIELDS, SCOPES, _entries, config_path, new_config, read_config, resolve_config, save_config, with_setting,
)
from .doctor import diagnose
from .preset_cli import _init as write_example
from .presets import preset_catalog
from .visual_review import write_review_html

_NAV = (
    ("setup", "Overview"), ("execution", "Execution"), ("cache", "Cache & files"),
    ("memory", "Memory & GPU"), ("replay", "Replay"), ("slurm", "Slurm"),
    ("effective", "Effective settings"), ("diagnostics", "Diagnostics"), ("review", "Review"),
)
_PAGES = {
    "execution": ("Execution", "Set how scripts and module workflows run on this computer."),
    "cache": ("Cache & files", "Decide when to reuse computed results and which files to keep."),
    "memory": ("Memory & GPU", "Keep live values in memory with explicit limits per device."),
    "replay": ("Isolated replay", "Set defaults for trusted experiments run in a fresh Linux namespace."),
    "slurm": ("Slurm", "Prepare scripts for a worker pool. No jobs are submitted here."),
    "effective": ("Effective settings", "See which values would apply after saving, including environment overrides."),
    "diagnostics": ("Diagnostics", "Check the local installation and visible hardware without running a job."),
    "review": ("Review", "Compare two methods with a saved protocol and write an interactive offline report."),
}
_FD = QFileDialog.Option.DontUseNativeDialog
_ERRORS = (ValueError, OSError, RuntimeError, OverflowError)


class _Signals(QObject):
    ready = Signal(object)


class _Probe(QRunnable):
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.signals = _Signals()
        self.cancelled = Event()

    def run(self):
        try:
            result = diagnose(cache_dir=self.path)
        except _ERRORS as exc:
            result = str(exc)
        if not self.cancelled.is_set():
            try:
                self.signals.ready.emit(result)
            except RuntimeError:
                # Qt can destroy the signal source during application shutdown.
                if not self.cancelled.is_set() and not QApplication.closingDown():
                    raise


def _as_size(n):
    return format_bytes(n).replace(".00 ", " ") if n is not None else "Unknown"


def _short_path(path):
    try:
        return str(Path("~") / path.relative_to(Path.home()))
    except ValueError:
        return str(path)


class StudioWindow(QMainWindow):
    """Edit one scope at a time. Never overwrite another editor's revision."""

    def __init__(self, scope="project", *, paths=None, env=None, diagnostics=None):
        super().__init__()
        self.env = dict(os.environ if env is None else env)
        self.paths = paths or {s: config_path(s, env=self.env) for s in SCOPES}
        if self.paths["project"].resolve() == self.paths["machine"].resolve():
            raise ValueError("Choose different files for project and machine settings.")
        self.scope = scope
        self.page = "setup"
        self.hardware = diagnostics
        self.probe = None
        self.review_paths = {}
        self.review_result = None
        self._load()
        self.setWindowTitle("Praxic Studio")
        self.setMinimumSize(780, 540)
        self.resize(1090, 775)
        self.narrow = self.width() < 980
        self.short = self.height() < 645
        content = QWidget()
        self.setCentralWidget(content)
        outer = layout(content)
        outer.addWidget(self._header())
        split = layout(horizontal=True)
        outer.addLayout(split, 1)
        self.sidebar = self._sidebar()
        split.addWidget(self.sidebar)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        split.addWidget(self.scroll, 1)
        outer.addWidget(self._footer())
        QShortcut(QKeySequence.StandardKey.Save, self, activated=self.save_changes)
        QShortcut(QKeySequence.StandardKey.Refresh, self, activated=self.reload)
        self._show_page()
        self.centralWidget().setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.centralWidget().setFocus()
        if self.hardware is None:
            self.refresh_diagnostics()

    def _load(self):
        docs, revisions = {}, {}
        for scope, path in self.paths.items():
            try:
                docs[scope], revisions[scope] = read_config(path, scope=scope)
            except FileNotFoundError:
                docs[scope], revisions[scope] = new_config(scope), None
        resolve_config(**docs, env=self.env)
        self.imported = False
        self.docs, self.revisions = docs, revisions
        self.draft = docs[self.scope]
        self.errors = {}

    @property
    def dirty(self):
        return bool(self.errors) or self.draft != self.docs[self.scope]

    def _settings(self, *, draft=None, editing=False):
        docs = {**self.docs, self.scope: self.draft if draft is None else draft}
        # When editing the global defaults, show what a new project would see.
        if editing and self.scope == "machine":
            docs["project"] = new_config()
        return resolve_config(**docs, env=self.env)

    def _header(self):
        header = QFrame()
        header.setObjectName("top")
        header.setFixedHeight(65)
        bar = layout(header, horizontal=True, margins=(23, 0, 24, 0), gap=10)
        bar.addWidget(symbol("logo", size=28))
        bar.addWidget(text("Praxic", "brand"))
        bar.addWidget(text("Studio", "studio"))
        bar.addSpacing(15)
        rule = divider(vertical=True)
        rule.setFixedHeight(23)
        bar.addWidget(rule)
        bar.addSpacing(10)
        bar.addWidget(symbol("folder"))
        path = self.paths["project"].parent
        name = text(path.name or str(path), "muted")
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name.setToolTip(str(path))
        bar.addWidget(name, 1)
        self.import_button = button(" Import", image="import", role="quiet", action=self.import_project)
        self.import_button.setToolTip("Preview a portable configuration in the project editor")
        self.export_button = button(" Export settings", image="export", action=self.export_project)
        self.export_button.setToolTip("Save the current portable choices without machine-specific settings")
        self.workflows_button = button(" Workflows", image="workflow")
        menu = QMenu(self.workflows_button)
        menu.addAction("Browse workspace…", self.open_workspace)
        menu.addSeparator()
        menu.addAction("New from preset…", self.new_project)
        menu.addAction("Starter library…", self.open_library)
        menu.addSeparator()
        menu.addAction("New module…", lambda: self.open_module(True))
        menu.addAction("Open module…", lambda: self.open_module(False))
        menu.addSeparator()
        menu.addAction("Open workflow…", self.open_workflow)
        menu.addAction("Restore project…", self.restore_project)
        menu.addAction("Start blank workflow…", self.blank_workflow)
        menu.addSeparator()
        for key, title in (("new", "New queue…"), ("open", "Open queue…"), ("monitor", "Monitor queue…")):
            menu.addAction(title, lambda checked=False, k=key: self.open_queue(k))
        menu.addSeparator()
        for key, title in (("new", "New study…"), ("open", "Open study…"), ("restore", "Restore study…")):
            menu.addAction(title, lambda checked=False, k=key: self.open_study(k))
        self.workflows_button.setMenu(menu)
        self.workflows_button.setToolTip("Create a project or open a workflow (Ctrl+O)")
        QShortcut(QKeySequence.StandardKey.Open, self, activated=self.open_workflow)
        QShortcut(QKeySequence("Ctrl+Shift+O"), self, activated=self.open_workspace)
        QShortcut(QKeySequence.StandardKey.New, self, activated=self.new_project)
        bar.addWidget(self.workflows_button)
        bar.addWidget(self.import_button)
        bar.addWidget(self.export_button)
        return header

    def _sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(224)
        column = layout(sidebar, margins=(15, 23, 15, 18), gap=4)
        self.sidebar_layout = column
        switch, choices = panel(horizontal=True, margins=(3, 3, 3, 3), gap=2)
        switch.setObjectName("segment")
        self.scopes = {}
        for scope in SCOPES:
            btn = button(scope.title(), role="scope", action=lambda _, s=scope: self.change_scope(s))
            btn.setCheckable(True)
            btn.setAccessibleName(f"Edit {scope} settings")
            choices.addWidget(btn, 1)
            self.scopes[scope] = btn
        switch.setFixedHeight(38)
        column.addWidget(switch)
        self.navigation = {}
        for key, title in _NAV:
            if key in ("setup", "effective"):
                column.addSpacing(17)
                heading = text("SETTINGS" if key == "setup" else "TOOLS", "kicker")
                heading.setContentsMargins(11, 0, 0, 6)
                column.addWidget(heading)
            btn = button("  " + title.replace("&", "&&"), role="nav", action=lambda _, k=key: self.navigate(k))
            btn.setAccessibleName(title)
            btn.setCheckable(True)
            btn.setIconSize(QSize(18, 18))
            self.navigation[key] = btn
            column.addWidget(btn)
        column.addStretch()
        return sidebar

    def _footer(self):
        bottom = QFrame()
        bottom.setObjectName("bottom")
        row = layout(bottom, horizontal=True, margins=(22, 12, 24, 12), gap=10)
        self.notice = text("", "notice", wrap=True)
        self.notice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.notice.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.reload_button = button("", image="reset", role="quiet", action=self.reload)
        self.reload_button.setFixedWidth(38)
        self.reload_button.setAccessibleName("Reload settings from disk")
        self.reload_button.setToolTip("Reload both settings files (F5)")
        self.revert_button = button("Revert", role="quiet", action=self.revert)
        self.save_button = button("Save changes", role="primary", action=self.save_changes)
        self.save_button.setToolTip("Save changes to the selected scope (Ctrl+S)")
        row.addWidget(self.reload_button)
        row.addWidget(self.notice, 1)
        row.addWidget(self.revert_button)
        row.addWidget(self.save_button)
        return bottom

    def _status(self, message="", severity=""):
        missing = self.revisions[self.scope] is None
        self.save_button.setText("Create settings" if missing and not self.dirty else "Save changes")
        self.save_button.setEnabled((self.dirty or missing) and not self.errors)
        self.revert_button.setEnabled(self.dirty)
        self.export_button.setEnabled(not self.errors)
        self.import_button.setEnabled(self.scope == "project")
        path = self.paths[self.scope]
        location = path.name if self.scope == "project" else _short_path(path)
        if self.errors:
            message, severity = next(iter(self.errors.values())), "error"
        elif not message:
            if self.dirty:
                message, severity = f"Unsaved changes  ·  {location}", "warn"
            elif self.env.get("PRAXIC_NO_CONFIG") == "1":
                message, severity = "Automatic settings are disabled by PRAXIC_NO_CONFIG.", "warn"
            else:
                message = f"New {self.scope} file  ·  {location}" if missing else f"Saved in {location}"
        self.notice.setText(message)
        self.notice.setToolTip(str(path))
        self.notice.setProperty("severity", severity)
        self.notice.style().unpolish(self.notice)
        self.notice.style().polish(self.notice)
        self.setWindowTitle(f"Praxic Studio{' *' if self.dirty else ''}")

    def _guard(self):
        if not self.dirty:
            return True
        actions = QMessageBox.StandardButton
        reply = QMessageBox.question(
            self, "Unsaved settings", f"Save changes to the {self.scope} settings first?",
            actions.Save | actions.Discard | actions.Cancel, actions.Cancel,
        )
        return reply == actions.Discard or (reply == actions.Save and self.save_changes())

    def closeEvent(self, event):
        if self._guard():
            if self.probe is not None:
                self.probe.cancelled.set()
                self.probe = None
            event.accept()
        else:
            event.ignore()

    def change_scope(self, scope):
        if scope != self.scope and self._guard():
            self.scope = scope
            self.imported = False
            self.draft = self.docs[scope]
            self.errors.clear()
            self._show_page()
        for name, btn in self.scopes.items():
            btn.setChecked(name == self.scope)

    def navigate(self, page):
        if self.errors:
            self.rows[next(iter(self.errors))].control.setFocus()
            self._status()
        elif self.page != page:
            self.page = page
            self._show_page()
        for name, btn in self.navigation.items():
            btn.setChecked(name == self.page)

    def revert(self):
        self.imported = False
        self.draft = self.docs[self.scope]
        self.errors.clear()
        self._show_page()

    def reload(self):
        if self._guard():
            try:
                self._load()
                self._show_page()
            except _ERRORS as exc:
                self._status(str(exc), "error")

    def save_changes(self):
        if self.errors:
            self._status()
            return False
        if not self.dirty and self.revisions[self.scope] is not None:
            return True
        try:
            if self.imported:
                from ._studio_compare import check_revisions
                check_revisions(self)
            self.revisions[self.scope] = save_config(
                self.paths[self.scope], self.draft, expected_sha256=self.revisions[self.scope])
        except _ERRORS as exc:
            self._status(str(exc), "error")
            return False
        self.docs[self.scope] = self.draft
        self.imported = False
        self._status()
        return True

    def import_project(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import project settings", "", "Settings (*.json)", options=_FD)
        if not path:
            return
        try:
            from ._studio_compare import ImportForm
            if self.scope != "project" or not self._guard():
                return
            preview = ImportForm(self, path)
            if preview.exec():
                self.draft = preview.data
                self.imported = True
                self.errors.clear()
                self.page = "setup"
                self._show_page()
                self._status("Imported for review. Save changes to apply." if self.dirty else "Settings already match.")
        except _ERRORS as exc:
            self._status(str(exc), "error")

    def export_project(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export portable settings to a new file", "project-settings.json", "Settings (*.json)",
            options=_FD | QFileDialog.Option.DontConfirmOverwrite)
        if path:
            try:
                if Path(path).resolve() in [p.resolve() for p in self.paths.values()]:
                    raise ValueError("Use Save changes for the active configuration. Export to a new file.")
                save_config(path, self._settings().portable())
                self._status(f"Exported portable settings to {Path(path).name}", "ok")
            except _ERRORS as exc:
                self._status(str(exc), "error")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "sidebar"):
            self._fit()

    def _fit(self):
        self.narrow = self.width() < 980
        self.short = self.height() < 645
        self.sidebar.setFixedWidth(193 if self.narrow else 224)
        if self.sidebar.property("short") != self.short:
            self.sidebar.setProperty("short", self.short)
            for btn in self.navigation.values():
                btn.style().unpolish(btn)
                btn.style().polish(btn)
        self.sidebar_layout.setContentsMargins(10 if self.narrow else 15, 12 if self.short else 23,
                                               10 if self.narrow else 15, 6 if self.short else 18)
        self.sidebar_layout.setSpacing(1 if self.short else 4)
        margin = 19 if self.narrow else 34
        self.body.setContentsMargins(margin, 22, margin, 18)
        if getattr(self, "resources", None):
            self._fit_resources()

    def _show_page(self):
        self.resources = None
        for name, btn in self.navigation.items():
            btn.setChecked(name == self.page)
            btn.setIcon(icon(name, ACCENT if name == self.page else MUTED))
        for name, btn in self.scopes.items():
            btn.setChecked(name == self.scope)
        page = QWidget()
        page.setObjectName("page")
        self.body = layout(page, gap=0)
        self._fit()
        self.rows = {}
        local = self.scope == "machine"
        if self.page == "setup":
            title, subtitle = (
                ("Machine defaults", "Use these settings for new projects on this computer.") if local else
                ("Project setup", "Choose the defaults to share with this project.")
            )
        else:
            title, subtitle = _PAGES[self.page]
        self.body.addWidget(text(title, "title"))
        self.body.addSpacing(6)
        self.body.addWidget(text(subtitle, "muted", wrap=True))
        if self.page == "setup":
            self._group("", ["profile", "preset"])
            self._template()
            self._resources()
        elif self.page == "execution":
            if local:
                self._group("Local scheduling", ["machine.max_cores", "machine.memory_mb", "machine.resource_pool"])
            self._group("Run defaults", ["execution.cores", "execution.lazy", "execution.max_branches",
                                         "execution.continue_on_error"])
            self._group("Measurement policy", ["execution.repeats", "execution.warmup"])
            self._group("Script launcher", ["launch.max_new_stage_executions", "launch.timeout_s"])
            self._note("Launcher limits apply to praxic run. Planning also uses the time limit.")
        elif self.page == "cache":
            if local:
                self._group("Storage on this machine",
                            ["machine.cache_dir", "machine.cache_max_gb", "machine.lock_mode"])
            self._group("Reuse and retention", ["cache.mode", "cache.verify_hashes", "cache.bundle"])
            self._note("Bypassing a file cache can still create temporary files. Use a resident session "
                       "to keep intermediates in memory.")
        elif self.page == "memory":
            self._resources()
            if local:
                self._group("Local limits", ["machine.memory_mb", "machine.gpu_memory_mb", "machine.gpu_ids"])
            self._group("Resident session", ["resident.cpu_mb", "resident.gpu_mb", "resident.max_cached"])
            self._note("Configured sessions count the size of live values. Leave room for device libraries, "
                       "allocator pools and temporary workspaces.")
        elif self.page == "replay":
            self._group("Resource limits", ["replay.cores", "replay.timeout_s", "replay.memory_mb", "replay.scratch_mb"])
            self._note("Replay needs Bubblewrap and Linux user namespaces. A replay starts with an empty cache.")
        elif self.page == "slurm":
            if local:
                self._group("Cluster settings", ["machine.slurm_cache_dir", "machine.account", "machine.partition"])
            self._group("Worker allocation", ["slurm.workers", "slurm.cpus", "slurm.gpus", "slurm.mem", "slurm.time"])
            self._note("Run praxic slurm render from the project directory to generate scripts for review.")
        elif self.page == "effective":
            self._effective()
        elif self.page == "diagnostics":
            self._diagnostics()
        elif self.page == "review":
            self._review()
        if self.page != "effective":
            self.body.addStretch()
        self.scroll.setWidget(page)
        self._refresh_fields()
        self._status()
        self.scroll.verticalScrollBar().setValue(0)

    def _note(self, content):
        self.body.addSpacing(12)
        self.body.addWidget(text(content, "caption", wrap=True))

    def _section(self, title, action=None):
        self.body.addSpacing(17)
        row = layout(horizontal=True, gap=10)
        row.addWidget(text(title, "section"), 1)
        if action is not None:
            row.addWidget(action)
        self.body.addLayout(row)
        self.body.addSpacing(10)

    def _group(self, title, fields):
        if title:
            self._section(title)
        else:
            self.body.addSpacing(18)
        card, column = panel()
        for index, key in enumerate(fields):
            if index:
                column.addWidget(divider())
            row = FieldRow(key)
            row.changed.connect(self._change)
            row.invalid.connect(self._invalid)
            self.rows[key] = row
            column.addWidget(row)
        self.body.addWidget(card)

    def _change(self, key, value):
        self.errors.pop(key, None)
        self.draft = with_setting(self.draft, key, value)
        self._refresh_fields(typing=key if self.sender().control.hasFocus() and value is not None else None)
        self._status()

    def _invalid(self, key, message):
        self.errors[key] = message
        self._refresh_fields()
        self._status()

    def _refresh_fields(self, typing=None):
        settings = self._settings(editing=True)
        flat = _entries(self.draft)
        for key, row in self.rows.items():
            inherited = self._settings(draft=with_setting(self.draft, key, None), editing=True).get(key)
            row.refresh(flat.get(key), inherited, settings, invalid=key in self.errors, typing=typing == key)
        if self.page == "setup":
            doc = preset_catalog()[settings.get("preset")]
            for role, labels in self.metric_labels.items():
                metric = doc["metrics"][role]
                units = metric["unit"]
                direction = {"higher": "Higher is better", "lower": "Lower is better",
                             "increasing": "Increasing"}[metric["direction"]]
                for label, value in zip(labels, (metric["column"], units, direction)):
                    label.setText(value)
                    label.setToolTip(metric["description"])
            self.cases.setText("Match by  " + "  ·  ".join(doc["match"]))

    def _template(self):
        actions = QWidget()
        buttons = layout(actions, horizontal=True, gap=6)
        self.example_button = button("Sample CSV…", role="quiet", action=self.create_example)
        self.example_button.setToolTip("Try the review protocol with synthetic rows")
        buttons.addWidget(self.example_button)
        self.new_button = button(" New project…", image="plus", role="link", action=self.new_project)
        self.new_button.setToolTip("Create a runnable project with this preset and profile (Ctrl+N)")
        buttons.addWidget(self.new_button)
        self._section("Study template", actions)
        card, column = panel(margins=(19, 4, 19, 4))
        self.metric_labels = {}
        for role, color in (("", MUTED), ("progress", MUTED), ("quality", ACCENT), ("cost", BLUE)):
            if role:
                column.addWidget(divider())
            row = layout(horizontal=True, margins=(0, 10, 0, 10), gap=12)
            if role:
                group = layout(horizontal=True, gap=9)
                group.addWidget(symbol(role, color, 17))
                group.addWidget(text(role.title()), 1)
                row.addLayout(group, 3)
                labels = (text("", "mono", wrap=True), text("", "muted", wrap=True), text("", "muted", wrap=True))
                self.metric_labels[role] = labels
                for widget, weight in zip(labels, (4, 3, 3)):
                    row.addWidget(widget, weight)
            else:
                for heading, weight in zip(("Measure", "Output", "Unit", "Direction"), (3, 4, 3, 3)):
                    row.addWidget(text(heading, "caption"), weight)
            column.addLayout(row)
        column.addWidget(divider())
        self.cases = text("", "caption", wrap=True)
        self.cases.setContentsMargins(0, 10, 0, 10)
        column.addWidget(self.cases)
        self.body.addWidget(card)

    def _open_editor(self, path, *, blank=False):
        from ._workflow_window import WorkflowWindow
        try:
            return show_window(WorkflowWindow.from_path(path, blank=blank))
        except _ERRORS as exc:
            self._status(str(exc), "error")

    def open_workspace(self):
        from ._workspace_window import WorkspaceWindow
        root = QFileDialog.getExistingDirectory(self, "Browse workspace", str(self.paths["project"].parent),
                                                options=_FD | QFileDialog.Option.DontResolveSymlinks)
        if root:
            try:
                return show_window(WorkspaceWindow(root))
            except _ERRORS as exc:
                self._status(str(exc), "error")

    def open_study(self, kind):
        from ._study_window import open_study
        try:
            return open_study(self, kind, self.paths["project"].parent)
        except _ERRORS as exc:
            self._status(str(exc), "error")

    def open_module(self, new):
        from ._module_window import open_module
        try:
            open_module(self, new)
        except _ERRORS as exc:
            self._status(str(exc), "error")

    def open_library(self):
        from ._studio_library import LibraryForm
        path = QFileDialog.getExistingDirectory(self, "Choose an offline starter library",
                                                  str(self.paths["project"].parent), options=_FD)
        if path:
            try:
                dialog = LibraryForm(self, path)
                if dialog.exec():
                    self._open_editor(dialog.project)
            except _ERRORS as exc:
                self._status(str(exc), "error")

    def open_queue(self, kind):
        from ._queue_window import open_queue
        try:
            open_queue(self, kind)
        except _ERRORS as exc:
            self._status(str(exc), "error")

    def restore_project(self):
        from ._workflow_handoff import RestoreForm
        path, _ = QFileDialog.getOpenFileName(self, "Inspect a project archive", str(self.paths["project"].parent),
                                               "Praxic project (*.praxic);;All files (*)", options=_FD)
        if path:
            try:
                dialog = RestoreForm(self, path)
                if dialog.exec():
                    self._open_editor(dialog.restored)
            except _ERRORS as exc:
                self._status(str(exc), "error")

    def open_workflow(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open a workflow", str(self.paths["project"].parent),
                                               "Workflows (*.json)", options=_FD)
        if path:
            self._open_editor(path)

    def blank_workflow(self):
        directory = QFileDialog.getExistingDirectory(self, "Choose a workspace for a blank workflow",
                                                      str(self.paths["project"].parent), options=_FD)
        if directory:
            self._open_editor(directory, blank=True)

    def new_project(self):
        from .starters import create_project
        settings = self._settings(editing=True)
        preset = settings.get("preset")
        path, _ = QFileDialog.getSaveFileName(
            self, "New project from the selected preset", preset + "-study", "Folder name (*)",
            options=_FD | QFileDialog.Option.DontConfirmOverwrite)
        if not path:
            return
        try:
            create_project(path, preset=preset, profile=settings.get("profile"))
        except _ERRORS as exc:
            self._status(str(exc), "error")
            return
        self._status(f"Created {Path(path).name} with the selected preset and profile.", "ok")
        self._open_editor(path)

    def create_example(self):
        slug = self._settings(editing=True).get("preset")
        destination, _ = QFileDialog.getSaveFileName(
            self, "Create a synthetic example in a new folder", slug + "-example", "Folder name (*)",
            options=_FD | QFileDialog.Option.DontConfirmOverwrite)
        if not destination:
            return
        dest = Path(destination)
        try:
            write_example(dest, preset_catalog()[slug])
        except _ERRORS as exc:
            self._status(str(exc), "error")
            return
        self.review_paths = {"source": str(dest / "observations.csv"), "protocol": str(dest / "review.json"),
                             "out": str(dest / "review.html")}
        self.review_result = None
        self.navigate("review")
        self._status(f"Created a synthetic example in {dest.name}. Ready for review.", "ok")

    def refresh_diagnostics(self):
        if self.probe is not None:
            return
        self.probe = _Probe(self._settings().cache_path())
        self.probe.signals.ready.connect(self._received)
        if self.page == "diagnostics":
            self.refresh_button.setEnabled(False)
            self.refresh_button.setText("Checking…")
        QThreadPool.globalInstance().start(self.probe)

    def _received(self, result):
        self.probe = None
        if not isinstance(result, dict):
            if self.page == "diagnostics":
                self.refresh_button.setEnabled(True)
                self.refresh_button.setText(" Check again")
            self._status(f"Diagnostics unavailable. {result}", "error")
            return
        self.hardware = result
        if self.page in ("setup", "memory", "diagnostics"):
            self._update_resources()
        if self.page == "diagnostics":
            self._show_page()

    def _resources(self):
        self._section("This machine", button("Diagnostics", role="link", action=lambda: self.navigate("diagnostics"))
                      if self.page != "diagnostics" else None)
        block, line = panel(horizontal=True, margins=(19, 14, 19, 14), gap=18)
        self.resources = line
        self.resource_labels = {}
        self.resource_icons = []
        self.resource_names = []
        for index, (key, name, image) in enumerate((
            ("cpu", "Available CPUs", "memory"), ("memory", "Usable RAM", "slurm"),
            ("gpu", "Visible GPUs", "gpu"), ("disk", "Free storage", "storage"),
        )):
            if index:
                line.addWidget(divider(vertical=True))
            data = layout(gap=5)
            tag = text(name, "caption")
            self.resource_names.append((tag, name))
            data.addWidget(tag)
            value = text("Checking…", "resource")
            data.addWidget(value)
            self.resource_labels[key] = value
            group = layout(horizontal=True, gap=12)
            item = symbol(image, MUTED, 22)
            self.resource_icons.append(item)
            group.addWidget(item)
            group.addLayout(data, 1)
            line.addLayout(group, 1)
        self.body.addWidget(block)
        self._fit_resources()
        self._update_resources()

    def _fit_resources(self):
        self.resources.setSpacing(7 if self.narrow else 18)
        for item, (label, name), short in zip(self.resource_icons, self.resource_names,
                                              ("CPUs", "RAM", "GPUs", "Disk free")):
            item.setVisible(not self.narrow)
            label.setText(short if self.narrow else name)

    def _update_resources(self):
        data = self.hardware
        if data is None:
            return
        values = {
            "cpu": data["cpu"]["count"], "memory": _as_size(data["memory"]["effective_bytes"]),
            "gpu": data["gpus"]["count"], "disk": _as_size(data["cache"]["free_bytes"]),
        }
        for key, value in values.items():
            self.resource_labels[key].setText("Unknown" if value is None else str(value))
        self.resource_labels["gpu"].setToolTip("\n".join(
            d["model"] or "Unknown GPU" for d in data["gpus"]["devices"]
        ) or data["gpus"]["status"])

    def _effective(self):
        settings = self._settings()
        self.body.addSpacing(19)
        self.search = QLineEdit()
        self.search.setObjectName("filter")
        self.search.setPlaceholderText("Filter by setting, value or source")
        self.search.setAccessibleName("Filter effective settings")
        self.search.setClearButtonEnabled(True)
        self.body.addWidget(self.search)
        self.body.addSpacing(12)
        table = QTableWidget(len(FIELDS), 3)
        table.setAccessibleName("Resolved settings")
        table.setHorizontalHeaderLabels(["Setting", "Effective value", "Source"])
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(35)
        table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        for i, key in enumerate(FIELDS):
            value = settings.get(key)
            shown = display(key, value)
            if value is not None and FIELDS[key].unit:
                shown += " " + FIELDS[key].unit
            for j, field in enumerate((key, shown, settings.sources[key])):
                item = QTableWidgetItem(field)
                note = "" if key not in settings.limits else f"\nRequested: {settings.limits[key]['requested']}"
                item.setToolTip(field + note)
                table.setItem(i, j, item)
        self.body.addWidget(table, 1)
        self.table = table

        def filter_rows(query):
            for i in range(table.rowCount()):
                values = " ".join(table.item(i, j).text() for j in range(3))
                table.setRowHidden(i, query.casefold() not in values.casefold())

        self.search.textChanged.connect(filter_rows)

    def _diagnostics(self):
        self._resources()
        self.refresh_button = button(" Check again", image="reset", action=self.refresh_diagnostics)
        self.refresh_button.setEnabled(self.probe is None)
        self._section("Hardware and tools", self.refresh_button)
        data = self.hardware
        if data is None:
            self._note("Waiting for hardware detection.")
            return
        rows = [("Python", data["python"])]
        for idx, device in enumerate(data["gpus"]["devices"]):
            rows.append((f"GPU {idx + 1}", (device["model"] or "Unknown model") +
                         "  ·  " + _as_size(device["memory_bytes"])))
        rows += [("Physical memory", _as_size(data["memory"]["physical_bytes"])),
                 ("Cache directory", data["cache"]["status"].capitalize()),
                 ("Bubblewrap", "Available" if data["tools"]["bwrap"] else "Missing"),
                 ("Slurm commands", ", ".join(k for k, v in data["tools"].items() if v and k != "bwrap") or "None")]
        self._details(rows)
        self._section("Python packages")
        self._details([(k, v["version"] or "Found" if v["launchable"] else "Not installed")
                       for k, v in data["packages"].items()])

    def _details(self, rows):
        card, column = panel()
        for i, (name, value) in enumerate(rows):
            if i:
                column.addWidget(divider())
            row = layout(horizontal=True, margins=(0, 10, 0, 10), gap=10)
            row.addWidget(text(name, "muted", wrap=True), 2)
            result = text(value, wrap=True)
            result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(result, 3)
            column.addLayout(row)
        self.body.addWidget(card)

    def _review(self):
        self._section("Files")
        frame, column = panel(margins=(20, 15, 20, 15), gap=14)
        self.review_edits = {}
        for key, name, placeholder in (
            ("source", "Observations", "Saved report.json or a CSV file"),
            ("protocol", "Review protocol", "A versioned review.json file"),
            ("out", "HTML report", "A new file, such as review.html"),
        ):
            row = layout(horizontal=True, gap=12)
            field = QLineEdit(self.review_paths.get(key, ""))
            field.setAccessibleName(name)
            field.setPlaceholderText(placeholder)
            field.setClearButtonEnabled(True)
            title = text(name)
            title.setMinimumWidth(118)
            title.setBuddy(field)
            row.addWidget(title)
            row.addWidget(field, 1)
            browse = button("Browse…", action=lambda _, k=key: self._browse(k))
            browse.setAccessibleName(f"Choose {name.lower()}")
            row.addWidget(browse)
            field.textChanged.connect(lambda value, k=key: self._review_changed(k, value))
            self.review_edits[key] = field
            column.addLayout(row)
        self.body.addWidget(frame)
        self._note("The report contains observed values and check results. It opens offline in a browser.")
        self.body.addSpacing(16)
        actions = layout(horizontal=True)
        actions.addStretch()
        self.generate_button = button("Create report", role="primary", action=self.create_review)
        self.generate_button.setEnabled(all(self.review_paths.get(k) for k in self.review_edits))
        actions.addWidget(self.generate_button)
        self.body.addLayout(actions)
        if self.review_result:
            r = self.review_result
            self._section("Last review")
            self._details([("Status", r["status"].capitalize()),
                           ("Methods", f"{r['baseline']} and {r['candidate']}"),
                           ("Cases compared", str(len(r["pairs"]))),
                           ("Report", self.review_result_path)])
            if r["issues"]:
                self._note("  ".join(r["issues"][:4]))

    def _browse(self, key):
        if key == "out":
            name, _ = QFileDialog.getSaveFileName(
                self, "New offline review", "review.html", "HTML (*.html)",
                options=_FD | QFileDialog.Option.DontConfirmOverwrite)
        else:
            pattern = "Evidence (*.json *.csv)" if key == "source" else "Protocol (*.json)"
            name, _ = QFileDialog.getOpenFileName(self, "Choose file", "", pattern, options=_FD)
        if name:
            self.review_edits[key].setText(name)

    def _review_changed(self, key, value):
        self.review_paths[key] = value.strip()
        self.generate_button.setEnabled(all(self.review_paths.get(k) for k in self.review_edits))

    def create_review(self):
        try:
            self.review_result = write_review_html(
                self.review_paths["source"], self.review_paths["protocol"], self.review_paths["out"])
            self.review_result_path = self.review_paths["out"]
            self._show_page()
            self._status("Offline report created. Open the HTML file in your browser.", "ok")
        except _ERRORS as exc:
            self._status(str(exc), "error")


class _WindowEvents(QObject):
    """Keep the previous frame until WSLg finishes positioning a resized window."""

    def __init__(self, window):
        super().__init__(window)
        self.resume = QTimer(self, singleShot=True)
        self.resume.timeout.connect(lambda: window.setUpdatesEnabled(True))
        window.installEventFilter(self)

    def eventFilter(self, window, event):
        if event.type() == QEvent.Type.WindowStateChange and window.updatesEnabled():
            if (window.windowState() | event.oldState()) & (
                    Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen):
                window.setUpdatesEnabled(False)
                # Fallback for compositors that send no move or resize.
                self.resume.start(100)
        elif self.resume.isActive() and event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self.resume.start(16)
        return False


def _studio_args():
    # WSLg can leave a closed Wayland popup visible on the Windows desktop.
    # Prefer XWayland there, respecting explicit Qt platform selections.
    args = ["praxic-studio"]
    if (Path("/mnt/wslg").is_dir() and os.environ.get("DISPLAY")
            and not os.environ.get("QT_QPA_PLATFORM")):
        args.extend(["-platform", "xcb;wayland"])
    return args


_windows = set()


def show_window(window):
    """Keep independent windows alive until closed, even if their opener exits."""
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    _windows.add(window)
    window.destroyed.connect(lambda: _windows.discard(window))
    area = window.screen().availableSize()
    window.resize(min(round(area.width() * 0.85), 1920),
                  min(round(area.height() * 0.85), 1200))
    if Path("/mnt/wslg").is_dir():
        window._window_events = _WindowEvents(window)

    def toggle_full_screen():
        if window.isFullScreen():
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowFullScreen)
        else:
            window.showFullScreen()

    QShortcut(QKeySequence("F11"), window, activated=toggle_full_screen)
    window.show()
    return window


def run(scope, *, workflow=None, blank=None, queue=None, new_queue=None, monitor=None,
        module=None, new_module=None, study=None, workspace=None):
    app = QApplication.instance() or QApplication(_studio_args())
    apply_style(app)
    if workspace:
        from ._workspace_window import WorkspaceWindow
        window = WorkspaceWindow(workspace)
    elif study:
        from ._study_window import StudyWindow
        window = StudyWindow.from_path(study)
    elif module or new_module:
        from ._module_window import ModuleWindow
        window = ModuleWindow.from_path(module or new_module, new=bool(new_module))
    elif queue or new_queue or monitor:
        from ._queue_window import QueueWindow
        window = QueueWindow.from_path(queue or new_queue or monitor,
                                       kind="open" if queue else "new" if new_queue else "monitor")
    elif workflow or blank:
        from ._workflow_window import WorkflowWindow
        window = WorkflowWindow.from_path(workflow or blank, blank=bool(blank))
    else:
        window = StudioWindow(scope)
    show_window(window)
    try:
        return app.exec()
    finally:
        # A window can close while its hardware probe is still running.
        # Finish that work before Python tears down Qt and the signal objects.
        QThreadPool.globalInstance().waitForDone()
