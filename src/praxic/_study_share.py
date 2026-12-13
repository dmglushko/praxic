"""Review offline study handoffs before writing a new destination."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QFileDialog, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
)

from . import study_exchange as exchange
from ._studio_task import perform
from ._studio_widgets import button, layout, text
from ._workflow_forms import ERRORS, FD, Form, choice, count_text
from ._files import directory as _directory
from .study_merge import merge_studies, preview_study_merge


EXCERPT_NOTICE = "Study excerpt. Incoming notes, including contradictory observations, may be missing."


def _restore_checked(archive, directory, expected):
    # restore_study reopens its input. Verify and restore the same private copy
    # so replacing the original after inspection cannot change the output.
    limit = max(map(len, exchange._MAGIC.values())) + 32 + exchange._METADATA + exchange._EVIDENCE
    with TemporaryDirectory() as folder:
        copy = Path(folder) / "review.pack"
        with _directory(archive.parent) as root:
            copy.write_bytes(exchange._bounded(root, archive.name, limit))
        if exchange.inspect_study_pack(copy) != expected:
            raise ValueError("The archive changed. Preview it again before restoring.")
        return exchange.restore_study(copy, directory)


def _inventory_details(index):
    book = index["notebook"]
    lines = [json.dumps(book["title"], ensure_ascii=False), "", "Evidence at the source"]
    for file in index["files"]:
        state = "Included" if file["included"] else "Omitted"
        size = file["size"]
        detail = "missing" if size is None else f"{size:,} bytes"
        if file["valid_run"] is not None:
            detail += " · valid run" if file["valid_run"] else " · invalid run"
        lines.append(f'{state}   {file["path"]}   ·   {detail}')
        if file["sha256"]:
            lines.append(f'  SHA-256   {file["sha256"]}')
    if not index["files"]:
        lines.append("No files cited")
    for entry in book["entries"]:
        key = entry["id"]
        status = index["source_status"][key]
        lines.extend(["", f'{key}   ·   {entry["kind"]}   ·   {status["status"]}',
                      json.dumps(entry["text"], ensure_ascii=False)])
        for link in ("supports", "contradicts", "depends_on"):
            if entry[link]:
                lines.append(f'{link.replace("_", " ").capitalize()}   {", ".join(entry[link])}')
        for item in entry["files"]:
            lines.append(f'{item["kind"]}   {item["path"]}   ·   recorded SHA-256   {item["sha256"]}')
        for change in status["changes"]:
            lines.append(f'{change["reason"]}   {change["path"]}')
        if status["stale_dependencies"]:
            lines.append("Stale dependencies   " + ", ".join(status["stale_dependencies"]))
    lines.extend(["", "Source notebook SHA-256", index["source_sha256"],
                  "Selected IDs   " + ", ".join(index["selected"])])
    return "\n".join(lines)


class _ShareForm(Form):
    directory = False
    height_hint = 540

    def __init__(self, owner, title, action, advice):
        super().__init__(owner, title, action)
        self.destination = self.result_data = self.preview = None
        self.scroll_body()
        self.body.addWidget(text(advice, "warning", wrap=True))
        self.scope = text(EXCERPT_NOTICE, "warning", wrap=True)
        self.summary = text("", "emphasis", wrap=True)
        self.review = QPlainTextEdit()
        self.review.setReadOnly(True)
        self.review.setTabChangesFocus(True)
        self.review.setAccessibleName("Preview details")
        self.review.setMinimumHeight(155)
        self.refresh = button("&Preview", action=self.refresh_preview)
        self.refresh.setAutoDefault(False)
        self.actions.insertWidget(0, self.refresh)

    def finish(self, suggested, label):
        self.body.addWidget(self.scope)
        self.body.addWidget(self.summary)
        self.body.addWidget(self.review, 1)
        self.output = QLineEdit()
        self.output.setMaxLength(2**31 - 1)
        self.output.setText(str(suggested))
        self.output.setAccessibleName(label)
        heading = text(label, "label")
        heading.setBuddy(self.output)
        self.body.addWidget(heading)
        row = layout(horizontal=True, gap=8)
        row.addWidget(self.output, 1)
        browse = button("Parent folder…" if self.directory else "Browse…", action=self.browse)
        browse.setAutoDefault(False)
        row.addWidget(browse)
        self.body.addLayout(row)
        screen = self.screen().availableGeometry()
        self.resize(min(710, screen.width() - 40), min(self.height_hint, screen.height() - 70))
        self.refresh_preview()
        self.review.setFocus()
        self.scroll.verticalScrollBar().setValue(0)

    def browse(self):
        path = str(self.source.parent / Path(self.output.text()).expanduser())
        if self.directory:
            folder = QFileDialog.getExistingDirectory(self, "Choose parent folder", str(Path(path).parent),
                                                      options=FD)
            if folder:
                self.output.setText(str(Path(folder) / (Path(path).name or "received")))
        else:
            name, _ = QFileDialog.getSaveFileName(self, "Choose a new file", path,
                                                  options=FD | QFileDialog.Option.DontConfirmOverwrite)
            if name:
                self.output.setText(name)

    def invalidate(self):
        self.preview = None
        self.submit.setEnabled(False)
        self.problem.hide()
        self.scope.hide()
        self.summary.setText("Preview again to review your selection.")
        self.review.clear()

    def error(self, exc):
        message = str(exc)
        self.problem.setText(message[:180] + ("…" if len(message) > 180 else ""))
        self.problem.show()

    def refresh_preview(self):
        self.invalidate()
        try:
            data = self.inspect()
            self.display(data)
        except ERRORS as exc:
            self.summary.setText("Preview unavailable")
            self.error(exc)
            return
        self.preview = data
        self.submit.setEnabled(not data.get("conflicts"))

    def display(self, data):
        self.scope.setVisible(data["notebook"].get("scope") == "excerpt")
        stale = sum(s["status"] == "stale" for s in data["source_status"].values())
        files = [f for f in data["files"] if f["included"]]
        self.summary.setText("   ·   ".join((
            count_text(len(data["notebook"]["entries"]), "note"), f"{stale} stale at source",
            count_text(len(files), "file") + " included", f'{sum(f["size"] for f in files):,} bytes',
        )))
        self.review.setPlainText(f"{self.source}\n{_inventory_details(data)}")

    def check_revision(self, revision):
        if self.owner.path != self.source or self.owner.revision != revision:
            raise ValueError("The open notebook changed. Reload it before continuing.")

    def apply(self):
        if not self.preview or not self.submit.isEnabled():
            return
        name = self.output.text()
        if not name.strip() or Path(name).name in ("", ".."):
            self.error("Enter a new destination name.")
            return
        try:
            path = self.source.parent / Path(name).expanduser()
            self.result_data = self.write(path, self.preview)
        except ERRORS as exc:
            self.error(exc)
            return
        self.destination = path / "study.json" if self.directory else path
        self.accept()


class StudyPackForm(_ShareForm):
    height_hint = 710

    def __init__(self, owner):
        super().__init__(owner, "Pack study", "Save archive",
                         "Shared notes include their links, file paths, sizes and hashes. "
                         "Check the preview for private information.")
        self.source = owner.path
        options = [("All notes", None)]
        key = getattr(owner, "current", None)
        if key and key in owner.entries:
            incoming = {item for group in owner.entries[key]["incoming"].values() for item in group}
            options.append((f"{key} and its references", [key]))
            if incoming:
                options.append((f"{key}, notes linking to it and their references", sorted({key, *incoming})))
        self.selector = choice(options)
        self.selector.setAccessibleName("Notes to share")
        self.selector.setVisible(len(options) > 1)
        self.body.addWidget(self.selector)
        self.selector.currentIndexChanged.connect(self.change_notes)
        self.evidence_label = text("Include evidence   ·   Space toggles a file", "label")
        self.body.addWidget(self.evidence_label)
        self.files = QListWidget()
        self.files.setAccessibleName("Evidence to include")
        self.files.setMinimumHeight(85)
        self.files.setMaximumHeight(145)
        self.files.setHorizontalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.files.setStyleSheet("QListWidget::item {padding: 5px;}")
        self.files.itemChanged.connect(self.invalidate)
        self.body.addWidget(self.files)
        self.finish(self.source.with_suffix(".pack"), "New archive")

    def change_notes(self):
        # Consent to include evidence applies to just the reviewed selection.
        self.files.clear()
        self.refresh_preview()

    def inspect(self):
        selected = self.selector.currentData()
        include = [self.files.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.files.count())
                   if self.files.item(i).checkState() == Qt.CheckState.Checked]
        data = perform(self, "Checking notes and evidence…",
                       lambda: exchange.study_inventory(self.source, entry_ids=selected, include=include))
        self.check_revision(data["source_sha256"])
        with QSignalBlocker(self.files):
            self.files.clear()
            for file in data["files"]:
                size = file["size"]
                detail = "missing" if size is None else f"{size:,} bytes"
                item = QListWidgetItem(f'{file["path"]}   ·   {detail}', self.files)
                item.setData(Qt.ItemDataRole.UserRole, file["path"])
                item.setCheckState(Qt.CheckState.Checked if file["included"] else Qt.CheckState.Unchecked)
                if size is None:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.files.setMaximumHeight(min(145, max(85, self.files.sizeHintForRow(0) * self.files.count() + 6)))
            self.evidence_label.setVisible(bool(data["files"]))
            self.files.setVisible(bool(data["files"]))
        return data

    def write(self, path, preview):
        self.check_revision(preview["source_sha256"])
        include = [f["path"] for f in preview["files"] if f["included"]]
        return perform(self, "Saving the reviewed archive…",
                       lambda: exchange.pack_study(self.source, path, entry_ids=preview["selected"],
                                                   include=include, expected=preview))


class StudyRestoreForm(_ShareForm):
    directory = True

    def __init__(self, owner, archive_path):
        super().__init__(owner, "Restore study", "Restore",
                         "Only included files will be restored. Source status reflects packing time. "
                         "Keep untrusted files outside application and Python search paths.")
        self.source = Path(archive_path)
        self.finish(self.source.with_name(self.source.stem + "-restored"), "New folder for study.json and evidence")

    def inspect(self):
        return perform(self, "Verifying archive and evidence…", lambda: exchange.inspect_study_pack(self.source))

    def write(self, path, preview):
        return perform(self, "Verifying and restoring the archive…",
                       lambda: _restore_checked(self.source, path, preview))


class StudyMergeForm(_ShareForm):
    def __init__(self, owner, other_path):
        super().__init__(owner, "Merge studies", "Save merged study",
                         "Both notebooks stay unchanged. Evidence stays in place. Relative paths are checked "
                         "beside the new notebook, so some notes may be stale.")
        self.source = owner.path
        self.other = Path(other_path)
        self.finish(self.source.with_name(self.source.stem + "-merged.json"), "New notebook")

    def inspect(self):
        data = perform(self, "Comparing notebooks…", lambda: preview_study_merge(self.source, self.other))
        self.check_revision(data["left_sha256"])
        return data

    def display(self, data):
        self.scope.setVisible(data.get("scope") == "excerpt")
        conflicts = data["conflicts"]
        self.summary.setText(count_text(data["entry_count"], "distinct ID") + "   ·   " +
                             (count_text(len(conflicts), "conflict") if conflicts else "Ready to merge"))
        if conflicts:
            self.error("Resolve conflicts in the source notebooks before merging.")
        lines = [*conflicts, json.dumps(data["title"], ensure_ascii=False),
                 f"Open notebook   {self.source}", f"Other notebook   {self.other}"]
        for key, title in (("left_only", "Open only"), ("right_only", "Other only"), ("identical", "Identical")):
            lines.extend(["", f'{title}   ·   {len(data[key])}', ", ".join(data[key]) or "None"])
        self.review.setPlainText("\n".join(lines))

    def write(self, path, preview):
        self.check_revision(preview["left_sha256"])
        return perform(self, "Merging notes and checking local evidence…",
                       lambda: merge_studies(self.source, self.other, path, expected=preview["token"]))
