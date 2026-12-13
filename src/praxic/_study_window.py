"""A local research notebook. Opening it does not read the cited files."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFrame, QHeaderView, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMenu, QScrollArea, QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem, QWidget,
)

from ._studio import show_window
from ._studio_style import ACCENT, AMBER, BLUE, ERROR, INK, MUTED
from ._studio_task import perform
from ._studio_widgets import button, divider, layout, symbol, text
from ._study_forms import INCOMING, RELATIONS, CheckCitationForm, NewStudyForm, NoteForm
from ._study_share import EXCERPT_NOTICE, StudyMergeForm, StudyPackForm, StudyRestoreForm
from ._workflow_forms import ERRORS, FD, choice, count_text
from ._workflow_inspector import field_text, tool
from .study import KINDS, _open_revision, study_status

_ROLE = Qt.ItemDataRole.UserRole
_COLORS = {"question": BLUE, "hypothesis": "#c5a6fa", "observation": ACCENT, "claim": "#f8c685"}
_LINK_COLOR = {"supports": ACCENT, "contradicts": ERROR, "depends_on": BLUE}


def open_study(owner, kind, root):
    if kind == "new":
        form = NewStudyForm(owner, root)
        if form.exec():
            return show_window(StudyWindow.from_path(form.destination))
        return None
    if kind == "restore":
        archive, _ = QFileDialog.getOpenFileName(owner, "Restore study", str(root), "Study packs (*)", options=FD)
        if archive:
            form = StudyRestoreForm(owner, archive)
            if form.exec():
                result = show_window(StudyWindow.from_path(form.destination))
                result.check()
                return result
        return None
    name, _ = QFileDialog.getOpenFileName(owner, "Open study", str(root), "Notebooks (*.json)", options=FD)
    if name:
        return show_window(StudyWindow.from_path(name))
    return None


class _NotePreview(QStyledItemDelegate):
    """Fit long note IDs and statements into a compact keyboard-navigable list."""

    def sizeHint(self, option, index):
        return QSize(230, 72)

    def paint(self, painter, option, index):
        rect = option.rect.adjusted(0, 1, -3, -1)
        key, kind, message, stale = index.data(_ROLE)
        painter.save()
        painter.setClipRect(rect)
        flags = QStyle.StateFlag
        selected = option.state & flags.State_Selected
        painter.setPen(Qt.PenStyle.NoPen)
        if selected or option.state & flags.State_MouseOver:
            painter.setBrush(QColor("#1c3634" if selected else "#1d252a"))
            painter.drawRoundedRect(rect, 6, 6)
        if option.state & flags.State_HasFocus:
            painter.setPen(QColor(BLUE))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), 6, 6)
        content = rect.adjusted(13, 9, -13, -9)
        font = QFont(option.font)
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = QFontMetrics(font)
        heading = content.adjusted(0, 0, 0, -32)
        mark = heading.width() - 52 if stale else heading.width()
        painter.setPen(QColor(_COLORS[kind]))
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.drawText(heading, left, fm.elidedText(f"{kind.capitalize()}   ·   {key}", Qt.ElideRight, mark))
        if stale:
            painter.setPen(QColor(AMBER))
            painter.drawText(heading, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, "Stale")
        painter.setPen(QColor(INK if selected else "#ced9df"))
        painter.setFont(option.font)
        metrics = QFontMetrics(option.font)
        painter.drawText(content.adjusted(0, 24, 0, 0), left,
                         metrics.elidedText(message, Qt.ElideRight, content.width()))
        painter.restore()


def _grid(names, title, *, stretch):
    view = QTableWidget(0, len(names))
    view.setAccessibleName(title)
    view.setHorizontalHeaderLabels(names)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(38)
    view.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    view.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    view.setShowGrid(False)
    view.setWordWrap(False)
    view.setAlternatingRowColors(True)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    return view


def _fill(view, rows):
    view.clearContents()
    view.setRowCount(len(rows))
    view.setVisible(bool(rows))
    view.setFixedHeight(40 + 38 * min(len(rows), 5))
    for row, (fields, color) in enumerate(rows):
        for col, value in enumerate(fields):
            cell = QTableWidgetItem(value)
            if color and col == 0:
                cell.setForeground(QColor(color))
            view.setItem(row, col, cell)


class StudyWindow(QMainWindow):
    @classmethod
    def from_path(cls, path):
        path = Path(path).absolute()
        if path.is_dir():
            path = path / "study.json"
        return cls(path, *_open_revision(path))

    def __init__(self, path, notebook, revision):
        super().__init__()
        self.path, self.revision = path, revision
        self.current, self.entries, self.history = None, {}, []
        self.resize(1190, 748)
        self.setMinimumSize(870, 520)
        page = QWidget()
        self.setCentralWidget(page)
        outer = layout(page)
        outer.addWidget(self._header())
        self.scope = text(EXCERPT_NOTICE, "warning", wrap=True)
        self.scope.setContentsMargins(20, 7, 20, 7)
        outer.addWidget(self.scope)
        split = layout(horizontal=True)
        outer.addLayout(split, 1)
        split.addWidget(self._sidebar())
        split.addWidget(self._reader(), 1)
        bottom = QFrame()
        bottom.setObjectName("bottom")
        row = layout(bottom, horizontal=True, margins=(18, 8, 20, 8), gap=10)
        row.addWidget(tool("reset", "Reload from disk (F5)", self.reload))
        self.notice = field_text("", "notice")
        self.notice.setMaximumHeight(54)
        row.addWidget(self.notice, 1)
        self.filename = text(self.path.name[:40], "caption")
        row.addWidget(self.filename)
        outer.addWidget(bottom)
        QShortcut(QKeySequence.StandardKey.Find, self, activated=self.search.setFocus)
        QShortcut(QKeySequence.StandardKey.Refresh, self, activated=self.reload)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.add_note)
        QShortcut(QKeySequence("Alt+Left"), self, activated=self.back)
        self._display(notebook, revision)
        self._message("Open a note to follow its links. Check evidence to compare the recorded files with this machine.")

    def _header(self):
        frame = QFrame()
        frame.setObjectName("top")
        frame.setFixedHeight(64)
        bar = layout(frame, horizontal=True, margins=(20, 0, 20, 0), gap=10)
        bar.addWidget(symbol("logo", size=28))
        bar.addWidget(text("Praxic", "brand"))
        bar.addWidget(text("Studio", "studio"))
        self.menu_button = button(" Studies", image="folder", role="quiet")
        menu = QMenu(self.menu_button)
        for key, title in (("new", "New study…"), ("open", "Open study…"), ("restore", "Restore study…")):
            menu.addAction(title, lambda checked=False, k=key: self.browse(k))
        menu.addSeparator()
        menu.addAction("Merge with another study…", self.merge)
        menu.addAction("Check citation…", lambda: CheckCitationForm(self).exec())
        menu.addAction("Reload", self.reload)
        self.menu_button.setMenu(menu)
        bar.addWidget(self.menu_button)
        bar.addStretch()
        self.pack_button = button(" Share…", image="export", action=self.pack)
        self.check_button = button(" Check evidence", image="quality", action=self.check)
        self.add_button = button("Add note", role="primary", action=self.add_note)
        for control in (self.pack_button, self.check_button, self.add_button):
            bar.addWidget(control)
        return frame

    def _sidebar(self):
        frame = QFrame()
        frame.setObjectName("sidebar")
        frame.setFixedWidth(312)
        column = layout(frame, margins=(15, 20, 13, 12), gap=10)
        row = layout(horizontal=True, gap=8)
        row.addWidget(text("Notebook", "section"), 1)
        self.count = text("", "caption")
        row.addWidget(self.count)
        column.addLayout(row)
        self.search = QLineEdit()
        self.search.setAccessibleName("Find notes")
        self.search.setPlaceholderText("Search notes and files")
        self.search.setClearButtonEnabled(True)
        categories = [("Hypotheses" if k == "hypothesis" else k.capitalize() + "s", k) for k in KINDS]
        self.category = choice([("All notes", None), *categories, ("Stale notes", "stale")])
        self.category.setAccessibleName("Filter notes")
        self.notes = QListWidget()
        self.notes.setAccessibleName("Study notes")
        self.notes.setItemDelegate(_NotePreview(self.notes))
        self.notes.setMouseTracking(True)
        self.notes.setUniformItemSizes(True)
        self.notes.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.notes.setStyleSheet("QListWidget{background:transparent; border:0;outline:0;}")
        self.notes.currentRowChanged.connect(self._view)
        self.category.currentIndexChanged.connect(self.filter_notes)
        self.search.textChanged.connect(self.filter_notes)
        column.addWidget(self.search)
        column.addWidget(self.category)
        column.addWidget(self.notes, 1)
        return frame

    def _reader(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        page = QWidget()
        page.setObjectName("page")
        scroll.setWidget(page)
        self.scroll = scroll
        outer = layout(page, margins=(26, 19, 26, 24), gap=16)
        self.title = field_text("", "title")
        outer.addWidget(self.title)
        outer.addWidget(divider())
        self.empty = text("", "muted", wrap=True)
        outer.addWidget(self.empty)
        self.reader = QWidget()
        outer.addWidget(self.reader)
        outer.addStretch()
        column = layout(self.reader, gap=10)
        row = layout(horizontal=True, gap=9)
        self.previous = tool("undo", "Previous note (Alt+Left)", self.back)
        row.addWidget(self.previous)
        self.entry_id = field_text("", "mono")
        row.addWidget(self.entry_id, 1)
        self.state = text("", "caption")
        row.addWidget(self.state)
        column.addLayout(row)
        self.statement = field_text("", "resource")
        column.addWidget(self.statement)
        column.addSpacing(3)
        column.addWidget(divider())
        row = layout(horizontal=True, gap=8)
        row.addWidget(text("Related notes", "section"), 1)
        self.add_related = button(" Link a new note", image="plus", role="link")
        menu = QMenu(self.add_related)
        for key, label in RELATIONS.items():
            menu.addAction(label + " this note…", lambda checked=False, k=key: self.add_note(link=k))
        self.add_related.setMenu(menu)
        row.addWidget(self.add_related)
        column.addLayout(row)
        self.links = _grid(["Relationship", "Note ID", "Text"], "Related notes", stretch=2)
        self.links.setColumnWidth(0, 151)
        self.links.setColumnWidth(1, 120)
        self.links.cellActivated.connect(self._follow)
        self.links.currentCellChanged.connect(self._related)
        column.addWidget(self.links)
        self.link_tip = text("", "caption", wrap=True)
        column.addWidget(self.link_tip)
        column.addSpacing(6)
        column.addWidget(text("Evidence", "section"))
        self.files = _grid(["Check", "File", "Note ID", "Recorded SHA-256"], "Recorded evidence", stretch=1)
        self.files.setColumnWidth(0, 106)
        self.files.setColumnWidth(2, 114)
        self.files.setColumnWidth(3, 164)
        self.files.currentCellChanged.connect(self._file_info)
        column.addWidget(self.files)
        self.file_info = field_text("", "caption")
        column.addWidget(self.file_info)
        return scroll

    def _message(self, message, severity=""):
        self.notice.setText(message)
        self.notice.setProperty("severity", severity)
        self.notice.style().polish(self.notice)

    def _display(self, book, revision, select=None):
        self.revision = revision
        self.scope.setVisible(book.get("scope") == "excerpt")
        self.setWindowTitle(f"{book['title']}  |  Study  |  Praxic Studio")
        self.title.setText(book["title"])
        self.filename.setToolTip(f"{self.path}\nSHA-256 {revision}")
        self.entries = {item["id"]: item for item in book["entries"]}
        self.changes = book.get("changes", [])
        self.checked = "status" in book
        self.history = [key for key in self.history if key in self.entries]
        if select:
            self._clear_filters()
        self.current = select or self.current
        self.filter_notes()

    def _clear_filters(self):
        with QSignalBlocker(self.search), QSignalBlocker(self.category):
            self.search.clear()
            self.category.setCurrentIndex(0)

    def filter_notes(self):
        kind = self.category.currentData()
        query = self.search.text().casefold().strip()
        match = 0
        with QSignalBlocker(self.notes):
            self.notes.clear()
            for key, entry in self.entries.items():
                stale = entry.get("status") == "stale"
                if kind and not (kind == entry["kind"] or kind == "stale" and stale):
                    continue
                message = " ".join(entry["text"].split())
                if query and not any(query in value.casefold() for value in
                                     (key, message, *(f["path"] for f in entry["files"]))):
                    continue
                if key == self.current:
                    match = self.notes.count()
                item = QListWidgetItem(f"{entry['kind']} {key}. {message}" + (" (stale)" if stale else ""), self.notes)
                item.setData(_ROLE, (key, entry["kind"], message, stale))
            self.notes.setCurrentRow(match if self.notes.count() else -1)
        self.count.setText(f"{self.notes.count()} of {len(self.entries)}")
        self._view()

    def _view(self):
        item = self.notes.currentItem()
        self.reader.setVisible(bool(item))
        self.empty.setVisible(not item)
        if not item:
            self.current = None
            self.empty.setText("Start with a question or an observation. Select Add note to write it."
                               if not self.entries else "Check evidence to find stale notes."
                               if self.category.currentData() == "stale" and not self.checked
                               else "No matching notes. Try another filter.")
            return
        self.current = key = item.data(_ROLE)[0]
        self.previous.setEnabled(bool(self.history))
        entry = self.entries[key]
        self.statement.setText(entry["text"])
        self.entry_id.setText(entry["kind"].upper() + "   /   " + key)
        self.entry_id.setStyleSheet("color:" + _COLORS[entry["kind"]])
        stale = entry.get("status") == "stale"
        if stale:
            self.state.setText("Stale evidence")
        elif not entry["files"] and not entry["depends_on"]:
            self.state.setText("No files to check")
        else:
            self.state.setText("No changes detected" if self.checked else "Unchecked evidence")
        self.state.setStyleSheet("color:" + (AMBER if stale else MUTED))

        self.related = []
        rows = []
        for source, labels in ((entry["incoming"], INCOMING), (entry, RELATIONS)):
            for relation, label in labels.items():
                for other in source[relation]:
                    target = self.entries[other]
                    self.related.append(other)
                    rows.append(((label, other, " ".join(target["text"].split())), _LINK_COLOR[relation]))
        _fill(self.links, rows)
        self._related(-1)
        changes = [self.changes[i] for i in entry.get("changes", [])]
        direct = {change["path"]: change for change in changes if change["entry_id"] == key}
        self.evidence = []
        rows = []
        for file in entry["files"]:
            change = direct.get(file["path"])
            status = change["reason"] if change else "Matches" if self.checked else "Unchecked"
            rows.append(((status.capitalize(), file["path"], key, file["sha256"][:14] + "…"),
                         AMBER if change else ACCENT if self.checked else MUTED))
            self.evidence.append((file, change))
        for change in changes:
            if change["entry_id"] != key:
                rows.append((("Upstream", change["path"], change["entry_id"], change["sha256"][:14] + "…"), AMBER))
                self.evidence.append((change, change))
        _fill(self.files, rows)
        self._file_info(-1)
        self.scroll.verticalScrollBar().setValue(0)

    def _related(self, row, *_):
        if 0 <= row < len(self.related):
            self.link_tip.setText("Enter to open   ·   " + self.entries[self.related[row]]["text"][:256])
        elif self.related:
            self.link_tip.setText("Double-click a row or press Enter to open a related note.")
        else:
            self.link_tip.setText("No links yet. Add a note to record support, a contradiction or a dependency.")

    def _file_info(self, row, *_):
        if 0 <= row < len(self.evidence):
            file, change = self.evidence[row]
            info = f"{file['kind'].capitalize()}   ·   {file['path']}\nRecorded   {file['sha256']}"
            if change:
                info += "\n" + change["reason"].capitalize()
                if change["actual_sha256"]:
                    info += "   " + change["actual_sha256"]
            self.file_info.setText(info)
        elif self.evidence:
            self.file_info.setText("Select a file to see its recorded digest." if not any(c for _, c in self.evidence)
                                   else "Check the flagged files and dependent notes before using this result.")
        else:
            self.file_info.setText("No files attached to this note.")

    def _follow(self, row, _column):
        if 0 <= row < len(self.related):
            self.history.append(self.current)
            self.select(self.related[row])

    def select(self, key):
        self.current = key
        self._clear_filters()
        self.filter_notes()

    def back(self):
        if self.history:
            self.select(self.history.pop())

    def browse(self, kind):
        try:
            return open_study(self, kind, self.path.parent)
        except ERRORS as exc:
            self._message(str(exc), "error")

    def reload(self):
        try:
            self._display(*_open_revision(self.path))
            self._message("Reloaded the notebook. Run Check evidence to compare the files again.")
        except ERRORS as exc:
            self._message(str(exc), "error")

    def check(self):
        try:
            report = perform(self, "Checking all cited files…",
                             lambda: study_status(self.path, expected_notebook=self.revision))
        except ERRORS as exc:
            # Do not let a previous successful check survive a failed refresh.
            for item in self.entries.values():
                for field in ("status", "changes", "stale_dependencies"):
                    item.pop(field, None)
            self.checked = False
            self.changes = []
            self.filter_notes()
            self._message(str(exc), "error")
            return
        self._display(report, self.revision)
        affected = sum(entry["status"] == "stale" for entry in self.entries.values())
        if affected:
            message = f"{count_text(affected, 'stale note')}   ·   {count_text(len(self.changes), 'changed or unavailable citation')}"
            self._message(message, "warn")
        else:
            count = len({item["path"] for entry in self.entries.values() for item in entry["files"]})
            self._message(count_text(count, "distinct file") + " checked   ·   No changes detected"
                          if count else "This notebook contains no file references.", "ok" if count else "")

    def append(self, dialog):
        if dialog.exec():
            key = dialog.entry["id"]
            self._display(*_open_revision(self.path), select=key)
            self._message(f"Added {key}. Earlier notes and their evidence are unchanged.", "ok")
            return True
        return False

    def add_note(self, checked=False, *, link=None):
        try:
            return self.append(NoteForm(self, kind="question" if not self.entries else "observation", link=link))
        except ERRORS as exc:
            self._message(str(exc), "error")

    def pack(self):
        try:
            form = StudyPackForm(self)
            if form.exec():
                self._message(f"Saved {form.destination.name}. Check its contents before sharing.", "ok")
        except ERRORS as exc:
            self._message(str(exc), "error")

    def merge(self):
        path, _ = QFileDialog.getOpenFileName(self, "Merge with another study", str(self.path.parent),
                                               "Notebooks (*.json)", options=FD)
        if not path:
            return
        try:
            form = StudyMergeForm(self, path)
            if form.exec():
                self._message(f"Saved {form.destination.name}. Local evidence is {form.result_data['evidence_status']}.")
                result = show_window(StudyWindow.from_path(form.destination))
                result.check()
                return result
        except ERRORS as exc:
            self._message(str(exc), "error")
