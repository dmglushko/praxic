"""Append individual observations, evidence and links to a research notebook."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
)

from ._studio_task import perform
from ._studio_widgets import button, layout, text
from ._workflow_forms import ERRORS, FD, Form, choice
from .study import FILE_KINDS, KINDS, _open_revision, _study_file, add_study_entry, create_study
from .study_exchange import _home_path

RELATIONS = {"supports": "Supports", "contradicts": "Contradicts", "depends_on": "Depends on"}
INCOMING = {"supports": "Supported by", "contradicts": "Contradicted by", "depends_on": "Used by"}


class NewStudyForm(Form):
    def __init__(self, owner, root):
        super().__init__(owner, "New study", "Create study")
        self.resize(550, 0)
        self.root = Path(root).absolute()
        self.title = QLineEdit()
        self.title.setPlaceholderText("What are you investigating?")
        self.field("Title", self.title)
        warning = text("A home directory in the title will prevent archive sharing.", "warning", wrap=True)
        self.body.addWidget(warning)
        warning.hide()
        self.title.textChanged.connect(lambda value: warning.setVisible(_home_path(value)))
        self.body.addWidget(text("New notebook", "label"))
        row = layout(horizontal=True, gap=8)
        self.path = QLineEdit(str(self.root / "study.json"))
        self.path.setAccessibleName("New notebook")
        row.addWidget(self.path, 1)
        row.addWidget(button("Browse…", action=self.browse))
        self.body.addLayout(row)
        self.body.addWidget(text("Save the notebook at the project root. Evidence must be in this folder "
                                 "or one of its subfolders.", "muted", wrap=True))

    def browse(self):
        path, _ = QFileDialog.getSaveFileName(self, "New study notebook", self.path.text(), "Notebook (*.json)",
                                              options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if path:
            self.path.setText(path)

    def commit(self):
        self.destination = self.root / Path(self.path.text()).expanduser()
        if not self.path.text().strip() or not self.destination.name:
            raise ValueError("Choose a filename for the study.")
        create_study(self.destination, self.title.text().strip())


class NoteForm(Form):
    def __init__(self, owner, *, kind="observation", statement="", link=None, report=None,
                 report_id=None, parent=None):
        super().__init__(parent or owner, "Add a note", "Append note")
        self.path, self.revision = owner.path, owner.revision
        self.entry = None
        self.links = {key: [] for key in RELATIONS}
        self.targets = owner.entries
        self.invalid_links = set()
        self.files = {}
        self.initial = statement
        screen = self.screen().availableGeometry()
        self.resize(min(710, screen.width() - 34), min(700, screen.height() - 66))
        self.scroll_body()
        identity = layout(horizontal=True, gap=10)
        identity.addWidget(text("Type", "label"))
        self.kind = choice([(name.capitalize(), name) for name in KINDS], kind)
        self.kind.setAccessibleName("Type of note")
        self.kind.setMinimumWidth(166)
        identity.addWidget(self.kind)
        identity.addWidget(text("Note ID", "label"))
        number = len(owner.entries) + 1
        while f"note-{number}" in owner.entries:
            number += 1
        self.key = QLineEdit(f"note-{number}")
        self.key.setAccessibleName("Note ID")
        self.key.setToolTip("Start with a letter or digit. Dots, hyphens and underscores are allowed.")
        identity.addWidget(self.key, 1)
        self.body.addLayout(identity)
        self.message = QPlainTextEdit(statement)
        self.message.setPlaceholderText("Write what you expect, what happened, or what you concluded.")
        self.message.setTabChangesFocus(True)
        self.message.setAccessibleName("Note text")
        self.message.setMinimumHeight(78)
        self.body.addWidget(self.message, 1)
        warning = text("Home directory detected. A pack cannot include this note.", "warning", wrap=True)
        self.body.addWidget(warning)
        warning.setVisible(_home_path(statement))
        self.message.textChanged.connect(lambda: warning.setVisible(_home_path(self.message.toPlainText())))
        self.body.addWidget(text("Links to earlier notes", "label"))
        line = layout(horizontal=True, gap=8)
        self.relation = choice([(label, name) for name, label in RELATIONS.items()])
        self.relation.setAccessibleName("Relationship")
        self.relation.setMinimumWidth(155)
        self.target = choice([(key + "   " + " ".join(entry["text"].split())[:52], key)
                              for key, entry in owner.entries.items()], owner.current)
        self.target.setAccessibleName("Related note")
        self.link_button = button("Link", action=self.link)
        for ctrl in (self.relation, self.target, self.link_button):
            ctrl.setEnabled(bool(owner.entries))
            line.addWidget(ctrl, int(ctrl is self.target))
        self.body.addLayout(line)
        self.body.addWidget(text("Attach evidence", "label"))
        line = layout(horizontal=True, gap=8)
        self.file_kind = choice([("Run report" if name == "run" else name.capitalize(), name) for name in FILE_KINDS])
        self.file_kind.setAccessibleName("Evidence type")
        self.file_kind.setMinimumWidth(155)
        line.addWidget(self.file_kind)
        self.attach_button = button("Attach file…", image="file", action=self.browse)
        line.addWidget(self.attach_button)
        line.addStretch()
        self.remove = button("Remove selected", role="quiet", action=self.drop)
        line.addWidget(self.remove)
        self.body.addLayout(line)
        self.items = QListWidget()
        self.items.setAccessibleName("Attached files and linked notes")
        self.items.setStyleSheet("QListWidget {border:1px solid #39474f;border-radius:6px;padding:4px;}"
                                 "QListWidget::item {padding: 5px;}")
        self.items.setMinimumHeight(76)
        self.items.setMaximumHeight(130)
        self.items.currentRowChanged.connect(lambda row: self.remove.setEnabled(row >= 0))
        self.remove.setEnabled(False)
        self.body.addWidget(self.items)
        self.body.addWidget(text("Appending keeps earlier notes intact. Praxic records each file’s SHA-256 "
                                 "without copying its contents.", "muted", wrap=True))
        if link:
            self.relation.setCurrentIndex(self.relation.findData(link))
            self.link()
        if report is not None:
            self.attach(report, "run", expected=report_id)
        self.initial_items = self._items()
        self.reload_button = button("Reload and keep draft", role="link", action=self.refresh)
        self.actions.insertWidget(0, self.reload_button)
        self.submit.setDefault(False)
        for ctrl in (self.link_button, self.attach_button, self.remove, self.submit, self.reload_button):
            ctrl.setAutoDefault(False)
        self.message.setFocus()

    def _item(self, label, what, key):
        item = QListWidgetItem(label, self.items)
        item.setData(Qt.ItemDataRole.UserRole, (what, key))
        self.items.setCurrentItem(item)

    def _items(self):
        return [self.items.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.items.count())]

    def refresh(self):
        """Retain the typed note and each reviewed file digest, even across a conflicting append."""
        try:
            data, revision = _open_revision(self.path)
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        entries = {item["id"]: item for item in data["entries"]}
        for i, (relation, key) in enumerate(self._items()):
            if relation == "file":
                continue
            old = self.targets.get(key)
            # An incoming link from a newly appended note leaves its target intact.
            if not old or key not in entries or any(old[k] != entries[key][k]
                    for k in ("kind", "text", "files", *RELATIONS)):
                self.invalid_links.add((relation, key))
                self.items.item(i).setText(f"Review   ·   {RELATIONS[relation]}   ·   {key}")
        self.targets, self.revision = entries, revision
        target = self.target.currentData()
        self.target.clear()
        for key, entry in entries.items():
            self.target.addItem(key + "   " + " ".join(entry["text"].split())[:52], key)
        self.target.setCurrentIndex(max(0, self.target.findData(target)))
        for control in (self.target, self.relation, self.link_button):
            control.setEnabled(bool(entries))
        messages = [f"Reloaded {data['title'][:80]}. Review your draft before appending."]
        if self.invalid_links:
            messages.append("Remove flagged links to changed or missing notes before linking again.")
        if self.key.text().strip() in entries:
            messages.append("Choose a new note ID. Another note now uses this one.")
        self.problem.setText(" ".join(messages))
        self.problem.show()

    def link(self):
        relation, key = self.relation.currentData(), self.target.currentData()
        if key is None:
            return
        self.problem.hide()
        if key in self.links[relation]:
            return
        if relation in ("supports", "contradicts") and (key in self.links["supports"] or key in self.links["contradicts"]):
            self.problem.setText("Use separate observations to support and contradict the same note.")
            self.problem.show()
            return
        self.links[relation].append(key)
        self._item(f"{RELATIONS[relation]}   ·   {key}", relation, key)

    def browse(self):
        kind = self.file_kind.currentData()
        name, _ = QFileDialog.getOpenFileName(self, "Attach report.json" if kind == "run" else "Attach evidence",
                                               str(self.path.parent), options=FD)
        if name:
            try:
                self.attach(Path(name), kind)
            except ERRORS as exc:
                self.problem.setText(str(exc))
                self.problem.show()

    def attach(self, path, kind, *, expected=None):
        try:
            name = Path(path).absolute().relative_to(self.path.parent).as_posix()
        except ValueError:
            raise ValueError("Choose evidence under the notebook’s folder.") from None
        if name in self.files:
            raise ValueError("This file is already attached.")
        digest = perform(self, "Checking evidence…", lambda: _study_file(self.path, name, kind))
        if expected is not None and digest != expected:
            raise ValueError("The report changed. Open the saved run again.")
        self.files[name] = (kind, digest)
        self._item(f"{kind.capitalize()}   ·   {name}   ·   {digest[:14]}…", "file", name)
        self.items.currentItem().setToolTip(digest)
        self.problem.hide()

    def drop(self):
        row = self.items.currentRow()
        if row >= 0:
            what, key = self.items.takeItem(row).data(Qt.ItemDataRole.UserRole)
            if what == "file":
                del self.files[key]
            else:
                self.links[what].remove(key)
                self.invalid_links.discard((what, key))
            self.problem.hide()

    def reject(self):
        if self.message.toPlainText() != self.initial or self.key.isModified() or self._items() != self.initial_items:
            answer = QMessageBox.question(self, "Discard note?", "Discard the draft and its attachments?",
                                          QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                          QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Discard:
                return
        super().reject()

    def commit(self):
        if self.invalid_links:
            raise ValueError("Remove flagged links to changed or missing notes before linking again.")
        entry_id, kind = self.key.text().strip(), self.kind.currentData()
        note = self.message.toPlainText().strip()
        files = [(value[0], name) for name, value in self.files.items()]
        expected = {name: value[1] for name, value in self.files.items()}
        self.entry = perform(self, "Checking files and saving the note…", lambda: add_study_entry(
            self.path, entry_id, kind, note, files=files, **self.links,
            expected_notebook=self.revision, expected_files=expected,
        ))


class CheckCitationForm(Form):
    """Check user-selected files independently of any links in the notebook."""

    def __init__(self, owner):
        super().__init__(owner, "Check a saved citation", "Check citation")
        self.resize(582, 0)
        self.body.addWidget(text("Choose the citation and the original report. Only those two files are read. "
                                 "No study entries will change.", "muted", wrap=True))
        self.result_data = None
        self.status = text("", "label", wrap=True)
        self.citation = self._selector("Citation file")
        self.report = self._selector("Saved report.json")
        self.body.addWidget(self.status)
        self.cancel.setText("Close")

    def _selector(self, label):
        self.body.addWidget(text(label, "label"))
        row = layout(horizontal=True, gap=8)
        entry = QLineEdit()
        entry.setAccessibleName(label)
        entry.textChanged.connect(self._reset)
        row.addWidget(entry, 1)
        row.addWidget(button("Browse…", action=lambda: self.browse(entry, label)))
        self.body.addLayout(row)
        return entry

    def _reset(self):
        self.result_data = None
        self.status.clear()
        self.problem.hide()

    def browse(self, entry, label):
        path, _ = QFileDialog.getOpenFileName(self, label, str(self.owner.path.parent),
                                              "JSON (*.json)", options=FD)
        if path:
            entry.setText(path)

    def apply(self):
        from .citations import check_citation
        self._reset()
        try:
            citation, run = [self.owner.path.parent / Path(field.text()).expanduser()
                             for field in (self.citation, self.report)]
            if not citation.is_file() or not run.is_file():
                raise ValueError("Select two regular JSON files to check.")
            self.result_data = result = perform(self, "Checking the citation…", lambda: check_citation(run, citation))
            if result["status"] == "verified":
                coverage = result["coverage"].replace("_", " ")
                self.status.setText(f"Verified   ·   {coverage.capitalize()} coverage. "
                                    "The report digest and cited result match.")
            else:
                self.problem.setText(result["status"].capitalize() + "   ·   " + " ".join(result["issues"]))
                self.problem.show()
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
