"""Browse an explicit starter library and create editable local copies."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QLineEdit

from ._studio_task import perform
from ._studio_widgets import Picker, button, layout, text
from ._workflow_forms import ERRORS, FD, Form
from ._workflow_handoff import _Handoff
from .starter_library import add_starter, list_starters, show_starter
from .starters import create_project


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class AddStarter(Form):
    def __init__(self, owner, archive, library):
        super().__init__(owner, "Add this archive to the library", "Add version")
        self.resize(675, 0)
        self.archive = archive
        self.library = library
        self.body.addWidget(text(archive.name, "mono", wrap=True))
        self.body.addWidget(text("Use a complete project with a preset, review protocol and all input bytes. "
                                 "The archive and data become available to anyone who can read this library.",
                                 "warning", wrap=True))
        self.starter = QLineEdit()
        self.starter.setPlaceholderText("e.g. heat-flow@1.0.0")
        self.field("Starter ID and version", self.starter, "Use a new version for each change.")
        self.pin = perform(owner, "Reading archive contents…", lambda: _hash(archive))
        digest = QLineEdit(self.pin)
        digest.setReadOnly(True)
        self.field("Local SHA-256", digest, "Verify this digest independently before sharing the archive.")

    def commit(self):
        name = self.starter.text().strip()
        self.receipt = perform(self, "Checking the starter and adding a version…",
                               lambda: add_starter(self.library, name, self.archive, sha256=self.pin))


class LibraryForm(_Handoff):
    def __init__(self, owner, directory):
        super().__init__(owner, "Starter library", "Create and open")
        self.library = Path(directory)
        self.resize(810, 670)
        self.library_path = text(self.library.name, "mono", wrap=True)
        self.library_path.setToolTip(str(self.library))
        self.body.insertWidget(0, self.library_path)
        top = layout(horizontal=True, gap=9)
        self.starters = Picker()
        self.starters.setAccessibleName("Starter version")
        top.addWidget(self.starters, 1)
        self.add = button(" Add archive…", image="plus", action=self.add_archive)
        self.add.setAutoDefault(False)
        top.addWidget(self.add)
        self.body.insertLayout(1, top)
        self.summary = text("", "label", wrap=True)
        self.body.insertWidget(2, self.summary)
        self.pin = QLineEdit()
        self.pin.setReadOnly(True)
        self.pin.setAccessibleName("Local SHA-256")
        hashes = layout(horizontal=True, gap=10)
        hashes.addWidget(text("Local SHA-256", "caption"))
        hashes.addWidget(self.pin, 1)
        self.body.addLayout(hashes)
        self.expected = QLineEdit()
        self.expected.setPlaceholderText("Expected SHA-256 from the contributor")
        self.expected.setAccessibleName("Expected SHA-256")
        row = layout(horizontal=True, gap=9)
        row.addWidget(self.expected, 1)
        self.local = button("Use local digest", action=lambda: self.expected.setText(self.pin.text()))
        self.local.setToolTip("Use only for an archive you have checked yourself")
        self.local.setAutoDefault(False)
        row.addWidget(self.local)
        self.body.addLayout(row)
        self.body.addWidget(text("A local digest cannot identify the publisher. Review the code before running it.",
                                 "warning", wrap=True))
        self.destination("New project directory", "", "Folder name (*)")
        self.starters.activated.connect(self.select)
        self.reload()

    def reload(self, selected=None):
        self.items = perform(self, "Checking starter archives…", lambda: list_starters(self.library))
        self.starters.clear()
        for item in self.items:
            label = f"{item['id']}@{item['version']}"
            self.starters.addItem(f"{item['title']}    /    {label}", label)
        if selected:
            self.starters.setCurrentIndex(self.starters.findData(selected))
        self.select()

    def add_archive(self):
        path, _ = QFileDialog.getOpenFileName(self, "Add a complete starter archive", str(self.library.parent),
                                               "Praxic project (*.praxic);;All files (*)", options=FD)
        if not path:
            return
        try:
            dialog = AddStarter(self, Path(path), self.library)
            if dialog.exec():
                self.reload(dialog.starter.text().strip())
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()

    def select(self, *_):
        self.expected.clear()
        self.pin.clear()
        self.problem.hide()
        self.submit.setEnabled(False)
        self.local.setEnabled(False)
        self.inventory = None
        if self.table:
            self.table.hide()
        if not self.items:
            self.summary.setText("This library is empty. Add a complete project archive to get started.")
            self.overview.setText("")
            return
        item = self.items[self.starters.currentIndex()]
        name, digest = self.starters.currentData(), item["sha256"]
        self.pin.setText(digest)
        self.pin.setCursorPosition(0)
        self.path.setText(str(self.library.parent / (item["id"] + "-study")))
        try:
            info = perform(self, "Reading the selected project…",
                           lambda: show_starter(self.library, name, sha256=digest))
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            self.summary.clear()
            self.overview.clear()
            return
        self.display(info)
        review = info["protocol"]["review"]
        self.summary.setText(f"{review['baseline']} and {review['candidate']}   ·   "
                             f"{review['quality']} by {review['cost']}")
        self.submit.setEnabled(True)
        self.local.setEnabled(True)

    def commit(self):
        name = self.starters.currentData()
        digest = self.expected.text().strip()
        if not self.inventory or digest != self.pin.text():
            raise ValueError("Check that the expected digest matches this version of the starter.")
        destination = self.output()
        perform(self, "Creating a checked local copy…",
                lambda: create_project(destination, library=self.library, starter=name, sha256=digest))
        self.project = destination
