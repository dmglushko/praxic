"""Dark desktop editor for a research module's public interface."""

from __future__ import annotations

import json
from copy import copy, deepcopy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFrame, QHeaderView, QMainWindow, QMenu, QMessageBox,
    QPlainTextEdit, QScrollArea, QTableWidget, QTableWidgetItem, QWidget,
)

from ._module_forms import EntryForm, IdentityForm, ResourcesForm
from ._module_source import SourceForm
from ._module_tools import ChecksForm, ExportForm
from ._studio import show_window
from ._studio_style import ACCENT, AMBER, BLUE, icon
from ._studio_widgets import button, divider, layout, symbol, text
from ._workflow_forms import ERRORS, FD, Form, compact, contract_text, count_text
from ._workflow_inspector import field_text, tool
from .module_draft import ModuleDraft
from .modules import _no_constant, _no_duplicate_keys, init_module, load_module

_SECTIONS = {
    "inputs": ("Input", "import", BLUE),
    "outputs": ("Output", "export", ACCENT),
    "settings": ("Parameter", "setup", AMBER),
    "metrics": ("Metric", "review", BLUE),
}


def open_module(owner, new=False):
    if new:
        path, _ = QFileDialog.getSaveFileName(owner, "Create a module directory", "", "Directory name (*)",
                                              options=FD | QFileDialog.Option.DontConfirmOverwrite)
    else:
        path, _ = QFileDialog.getOpenFileName(owner, "Choose a module manifest", "", "Manifest (module.json)", options=FD)
    if path:
        show_window(ModuleWindow.from_path(path, new=new))


class ManifestForm(Form):
    def __init__(self, owner):
        super().__init__(owner, "Edit manifest JSON", "Apply to draft")
        self.resize(736, 614)
        self.body.addWidget(text("Edit module.json directly. Apply validates all declarations. "
                                 "Save the draft to change the file on disk.", "muted", wrap=True))
        self.raw = QPlainTextEdit(json.dumps(owner.draft.data, ensure_ascii=False, indent=2))
        self.raw.setObjectName("code")
        self.raw.setAccessibleName("Module manifest JSON")
        self.body.addWidget(self.raw)
        self.raw.setFocus()

    def commit(self):
        data = json.loads(self.raw.toPlainText(), object_pairs_hook=_no_duplicate_keys, parse_constant=_no_constant)
        self.owner.apply_manifest(data)


def _rule(section, item):
    if section == "inputs":
        return "  ·  ".join([("Optional" if item.optional else "Required"), *(["Multiple"] if item.multiple else [])])
    if section == "outputs":
        return item.ext
    if section == "metrics":
        return (item.direction or "Report").capitalize()
    return "Required" if item.required else "Default   " + compact(item.default)


class ModuleWindow(QMainWindow):
    @classmethod
    def from_path(cls, path, *, new=False):
        if new:
            init_module(path)
        return cls(ModuleDraft.open(path))

    def __init__(self, draft):
        super().__init__()
        self.draft = draft
        self.module = draft.validate()
        self.past, self.future, self.entries = [], [], []
        self.resize(1216, 750)
        self.setMinimumSize(900, 560)
        main = QWidget()
        self.setCentralWidget(main)
        body = layout(main)
        body.addWidget(self._header())
        split = layout(horizontal=True)
        body.addLayout(split, 1)
        work = layout(margins=(24, 21, 24, 18), gap=10)
        split.addLayout(work, 1)
        row = layout(horizontal=True, gap=9)
        self.name = field_text("", "title")
        self.name.setWordWrap(False)
        self.identity = button(" Edit details", image="edit", role="quiet", action=lambda: IdentityForm(self).exec())
        row.addWidget(self.name, 1)
        row.addWidget(self.identity)
        work.addLayout(row)
        self.description = field_text("", "muted")
        self.description.setMaximumHeight(58)
        work.addWidget(self.description)
        row = layout(horizontal=True, gap=8)
        row.addWidget(symbol("file"))
        self.entry = field_text("", "mono")
        self.entry.setWordWrap(False)
        row.addWidget(self.entry, 1)
        self.sources = button(" Source", image="edit", role="quiet")
        row.addWidget(self.sources)
        self.runtime = button(" Runtime…", image="memory", role="link",
                              action=lambda: ResourcesForm(self).exec())
        row.addWidget(self.runtime)
        work.addLayout(row)
        work.addWidget(divider())
        row = layout(horizontal=True, gap=9)
        row.addWidget(text("Interface", "section"))
        self.count = text("", "muted")
        row.addWidget(self.count, 1)
        self.add = button(" Add field", image="plus")
        menu = QMenu(self.add)
        for key, (title, image, color) in _SECTIONS.items():
            menu.addAction(icon(image, color), title + "…", lambda checked=False, k=key: self.new_entry(k))
        self.add.setMenu(menu)
        row.addWidget(self.add)
        work.addLayout(row)
        self.table = self._table()
        work.addWidget(self.table, 1)
        row = layout(horizontal=True, gap=12)
        self.summary = field_text("", "caption")
        row.addWidget(self.summary, 1)
        self.json = button("Manifest JSON…", role="quiet", action=lambda: ManifestForm(self).exec())
        row.addWidget(self.json)
        work.addLayout(row)
        self.side = self._details()
        split.addWidget(self.side)
        foot = QFrame()
        foot.setObjectName("bottom")
        row = layout(foot, horizontal=True, margins=(18, 9, 20, 9), gap=10)
        self.reload_button = tool("reset", "Reload from disk (F5)", self.reload)
        row.addWidget(self.reload_button)
        self.notice = field_text("", "notice")
        self.notice.setMaximumHeight(42)
        row.addWidget(self.notice, 1)
        self.validation = button("Validate", image="quality", role="quiet", action=self.validate)
        row.addWidget(self.validation)
        body.addWidget(foot)
        for key, action in (("Save", self.save), ("Refresh", self.reload), ("Undo", self.undo), ("Redo", self.redo)):
            QShortcut(getattr(QKeySequence.StandardKey, key), self, activated=action)
        self._render()

    def _header(self):
        frame = QFrame()
        frame.setObjectName("top")
        frame.setFixedHeight(64)
        bar = layout(frame, horizontal=True, margins=(20, 0, 20, 0), gap=10)
        bar.addWidget(symbol("logo", size=28))
        bar.addWidget(text("Praxic", "brand"))
        bar.addWidget(text("Studio", "studio"))
        self.files = button(" Modules", image="folder", role="quiet")
        menu = QMenu(self.files)
        menu.addAction("New module…", lambda: self.browse(True))
        menu.addAction("Open module…", lambda: self.browse(False))
        menu.addAction("Reload", self.reload)
        self.files.setMenu(menu)
        bar.addWidget(self.files)
        self.identity_label = field_text("", "muted")
        self.identity_label.setWordWrap(False)
        bar.addWidget(self.identity_label, 1)
        self.undo_button = tool("undo", "Undo (Ctrl+Z)", self.undo)
        self.redo_button = tool("redo", "Redo (Ctrl+Shift+Z)", self.redo)
        self.pack_button = button(" Pack…", image="export", action=self.pack)
        self.check_button = button(" Test suite…", image="execution", action=self.checks)
        self.save_button = button("Save", role="primary", action=self.save)
        for control in (self.undo_button, self.redo_button, self.pack_button, self.check_button, self.save_button):
            bar.addWidget(control)
        return frame

    def _table(self):
        table = QTableWidget(0, 4)
        table.setAccessibleName("Module declarations")
        table.setHorizontalHeaderLabels(["Role", "Name", "Type or unit", "Rule"])
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(43)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        head = table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setMinimumSectionSize(80)
        head.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        table.setColumnWidth(0, 139)
        table.currentCellChanged.connect(self._selection)
        table.cellDoubleClicked.connect(lambda *_: self.edit_entry())
        QShortcut(QKeySequence("Return"), table, activated=self.edit_entry,
                  context=Qt.ShortcutContext.WidgetShortcut)
        return table

    def _details(self):
        frame = QFrame()
        frame.setObjectName("inspector")
        frame.setFixedWidth(328)
        box = layout(frame)
        top = layout(horizontal=True, margins=(18, 16, 15, 15), gap=8)
        top.addWidget(text("Field details", "section"), 1)
        self.edit = button(" Edit…", image="edit", action=self.edit_entry)
        top.addWidget(self.edit)
        box.addLayout(top)
        box.addWidget(divider())
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.addWidget(self.scroll, 1)
        bar = layout(horizontal=True, margins=(15, 14, 15, 14))
        self.remove = button(" Remove field", image="trash", role="quiet", action=self.remove_entry)
        bar.addWidget(self.remove)
        bar.addStretch()
        box.addLayout(bar)
        return frame

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.side.setFixedWidth(280 if self.width() < 1070 else 328)

    def current(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.entries):
            return self.entries[row]
        return None

    def _selection(self, *_):
        current = self.current()
        self.edit.setEnabled(bool(current))
        self.remove.setEnabled(bool(current))
        if not current:
            return
        section, name = current
        item = getattr(self.module, section)[name]
        role, image, color = _SECTIONS[section]
        container = QWidget()
        area = layout(container, margins=(20, 18, 20, 18), gap=10)
        top = layout(horizontal=True, gap=7)
        top.addWidget(symbol(image, color))
        top.addWidget(text(role, "muted"), 1)
        area.addLayout(top)
        area.addWidget(field_text(name, "resource"))
        if item.description:
            area.addWidget(field_text(item.description, "muted"))
        area.addWidget(divider())
        details = []
        if section == "metrics":
            details = [("Label", item.label), ("Unit", item.unit or "No unit"), ("Direction", _rule(section, item))]
        else:
            details = [("Type", item.type)]
            if section == "settings":
                details.append(("Default", "Required" if item.required else compact(item.default)))
                if item.choices:
                    details.append(("Allowed values", ", ".join(map(compact, item.choices))))
                for label, value in (("Minimum", item.min), ("Maximum", item.max)):
                    if value is not None:
                        details.append((label, str(value)))
            else:
                details.append(("File extension" if section == "outputs" else "Requirement", _rule(section, item)))
                if item.contract:
                    details.append(("File contract", contract_text(item.contract)))
        for title, value in details:
            area.addWidget(text(title, "caption"))
            area.addWidget(field_text(value))
        area.addWidget(divider())
        area.addWidget(text("Program interface", "caption"))
        flag = "--info  →  " + name if section == "metrics" else "--" + name
        area.addWidget(field_text(flag, "mono"))
        area.addWidget(text("The program must write this metric to its JSON report." if section == "metrics" else
                            "Update the program to accept this flag when you change the name.",
                            "caption", wrap=True))
        area.addStretch()
        self.scroll.setWidget(container)

    def _render(self, selected=None):
        module = self.module
        self.name.setText(module.name)
        self.name.setToolTip(module.name)
        self.identity_label.setText(f"{module.category or 'Module'}    /    v{module.version}")
        self.identity_label.setToolTip(str(self.draft.path))
        self.description.setText(module.description or "Edit details to describe what this module does.")
        self.description.setToolTip(self.description.text())
        line = f"{module.runtime.capitalize()}    ·    {module.entry}    ·    {count_text(len(module.files), 'file')}"
        self.entry.setText(line)
        self.entry.setToolTip("\n".join(module.files))
        if old := self.sources.menu():
            old.deleteLater()
        menu = QMenu(self.sources)
        for file in (module.entry, *module.code):
            menu.addAction(file.replace("&", "&&"), lambda checked=False, name=file: self.edit_source(name))
        self.sources.setMenu(menu)
        self.setWindowTitle(f"{module.label}{' *' if self.draft.dirty else ''} · Praxic Studio")
        self.table.blockSignals(True)
        self.entries = [(section, name) for section in _SECTIONS for name in getattr(module, section)]
        self.count.setText(count_text(len(self.entries), "field"))
        self.table.setRowCount(len(self.entries))
        for i, (section, name) in enumerate(self.entries):
            entry = getattr(module, section)[name]
            role, image, color = _SECTIONS[section]
            kind = entry.unit or "No unit" if section == "metrics" else entry.type
            for col, value in enumerate((role, name, kind, _rule(section, entry))):
                cell = QTableWidgetItem(value)
                if col == 0:
                    cell.setIcon(icon(image, color, 16))
                cell.setToolTip(value)
                self.table.setItem(i, col, cell)
        self.table.setCurrentCell(self.entries.index(selected) if selected in self.entries else 0, 0)
        self.table.blockSignals(False)
        self._selection()
        resources = "    ·    ".join(f"{key}  {value}" for key, value in module.resources.items())
        self.summary.setText(resources or "Uses the execution environment’s default resources.")
        self.summary.setToolTip(self.summary.text())
        self.save_button.setEnabled(self.draft.dirty)
        for control in (self.check_button, self.pack_button, self.sources):
            control.setEnabled(not self.draft.dirty)
            control.setToolTip("Save the module to use these files." if self.draft.dirty else "")
        self.undo_button.setEnabled(bool(self.past))
        self.redo_button.setEnabled(bool(self.future))
        if self.draft.dirty:
            self._message("Unsaved module changes. Save before testing or packing.", "warn")
        else:
            self._message("Manifest validated    ·    No program has been launched")

    def _message(self, value, severity=""):
        self.notice.setText(value)
        self.notice.setToolTip(value)
        self.notice.setProperty("severity", severity)
        self.notice.style().unpolish(self.notice)
        self.notice.style().polish(self.notice)

    def _checked(self, data):
        candidate = copy(self.draft)
        candidate.replace(data)
        module = candidate.validate()
        return candidate, module

    def apply_manifest(self, data):
        draft, module = self._checked(data)
        old = self.draft.data
        if json.dumps(old) == json.dumps(draft.data):
            return
        selected = self.current()
        created = [(kind, name) for kind in _SECTIONS for name in getattr(module, kind)
                   if (kind, name) not in self.entries]
        self.past.append((old, selected))
        del self.past[:-100]
        self.future.clear()
        self.draft, self.module = draft, module
        self._render(created[0] if created else selected)

    def _step(self, stack, other):
        if not stack:
            return
        data, selected = stack[-1]
        try:
            candidate, module = self._checked(data)
        except ERRORS as exc:
            self._message(str(exc), "error")
            return
        stack.pop()
        other.append((self.draft.data, self.current()))
        self.draft, self.module = candidate, module
        self._render(selected)

    def undo(self):
        self._step(self.past, self.future)

    def redo(self):
        self._step(self.future, self.past)

    def edit_entry(self):
        if current := self.current():
            EntryForm(self, *current).exec()

    def new_entry(self, section):
        EntryForm(self, section).exec()

    def remove_entry(self):
        if current := self.current():
            kind, name = current
            data = deepcopy(self.draft.data)
            del data[kind][name]
            try:
                self.apply_manifest(data)
            except ERRORS as exc:
                self._message(str(exc), "error")

    def edit_source(self, name):
        try:
            dialog = SourceForm(self, name)
            if dialog.exec() and dialog.saved:
                self._message(f"Saved {name}. Run reference checks again to test the new code.", "ok")
        except ERRORS as exc:
            self._message(str(exc), "error")

    def browse(self, new):
        try:
            open_module(self, new)
        except ERRORS as exc:
            self._message(str(exc), "error")

    def saved_module(self):
        if self.draft.dirty:
            raise ValueError("Save the current draft first.")
        module = load_module(self.draft.root)
        if self.module.manifest_sha256 != module.manifest_sha256:
            raise ValueError("The manifest changed on disk. Reload it before continuing.")
        return module

    def validate(self):
        try:
            self.draft.validate()
            if not self.draft.dirty:
                self.saved_module()
        except ERRORS as exc:
            self._message(str(exc), "error")
        else:
            self._message("Draft is valid. Save to apply." if self.draft.dirty else
                          "Manifest and declared files are valid. No code ran during validation.", "ok")

    def save(self):
        try:
            self.draft.save()
            self.module = self.draft.validate()
        except ERRORS as exc:
            self._message(str(exc), "error")
            return False
        self._render(self.current())
        self._message("Saved module.json    ·    Reload open workflows that use this module.", "ok")
        return True

    def _guard(self):
        if not self.draft.dirty:
            return True
        actions = QMessageBox.StandardButton
        reply = QMessageBox.question(self, "Unsaved module", "Save changes to the module manifest first?",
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
            draft = ModuleDraft.open(self.draft.path)
            self.module = draft.validate()
            self.draft = draft
            self.past.clear()
            self.future.clear()
            self._render(self.current())
        except ERRORS as exc:
            self._message(str(exc), "error")

    def pack(self):
        try:
            dialog = ExportForm(self)
            if dialog.exec():
                self._message(f"Packed {Path(dialog.receipt['archive']).name}    ·    SHA-256 {dialog.receipt['sha256']}", "ok")
        except ERRORS as exc:
            self._message(str(exc), "error")

    def checks(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open a reference suite", str(self.draft.root),
                                               "Test suite (*.json)", options=FD)
        if not path:
            return
        try:
            form = ChecksForm(self, path)
            form.exec()
            if form.result:
                status = form.result["status"]
                self._message(f"Last reference checks    ·    {Path(path).name}    ·    {status.capitalize()}",
                              "ok" if status == "passed" else "error")
        except ERRORS as exc:
            self._message(str(exc), "error")
