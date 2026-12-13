"""Browse a folder without opening references or starting work on selection."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QAbstractListModel, QModelIndex, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QFileDialog, QFrame, QLineEdit, QListView, QMainWindow,
    QPlainTextEdit, QScrollArea, QSizePolicy, QStyle, QStyledItemDelegate, QWidget,
)

from ._studio import StudioWindow, show_window
from ._studio_style import ACCENT, AMBER, BLUE, INK, LINE, MUTED, PANEL, RAISED, icon
from ._studio_task import perform
from ._studio_widgets import button, divider, layout, symbol, text
from ._workflow_forms import ERRORS, FD, Form, count_text, identifier
from .config import _directory_env, config_path
from .workspace import _read_current, _resolve_root, _scan_resolved, read_item

# Keep uncommon document kinds discoverable without a long list of individual filters.
_GROUPS = (
    ("All documents", "workspace", MUTED, ()),
    ("Workflows", "workflow", ACCENT, ("workflow",)),
    ("Modules", "cache", BLUE, ("module", "module-lock", "conformance")),
    ("Studies", "notebook", AMBER, ("study",)),
    ("Queues", "queue", BLUE, ("queue-plan", "queue-status")),
    ("Results", "review", ACCENT, ("run", "citation", "table-provenance", "figure-provenance",
                                  "verification-evidence", "impact-snapshot")),
    ("Protocols", "effective", AMBER, ("review-protocol", "verification-protocol", "preset")),
    ("Settings", "setup", MUTED, ("config",)),
)
_GROUP = {kind: i for i, (_, _, _, kinds) in enumerate(_GROUPS) for kind in kinds}
_LABELS = {
    "config": "Project settings", "run": "Saved run", "queue-status": "Queue status",
    "figure-provenance": "Figure", "table-provenance": "Table", "verification-evidence": "Verification",
    "review-protocol": "Review protocol", "verification-protocol": "Verification protocol",
}
_OPEN = {
    "impact-snapshot": "Check changes…",
    "workflow": "Open workflow", "study": "Open study", "module": "Open module",
    "queue-plan": "Open queue", "queue-status": "Monitor queue", "config": "Open settings", "run": "View results",
}
_CANONICAL = {"module": "module.json", "queue-status": "status.json", "run": "report.json"}


def _label(kind):
    return _LABELS.get(kind, kind.replace("-", " ").capitalize())


def _action(doc):
    kind = doc["kind"]
    if kind in _CANONICAL and Path(doc["path"]).name != _CANONICAL[kind]:
        return None
    return _OPEN.get(kind)


def _limited(value, role="body"):
    label = text(value, role)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class _Documents(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role):
        if not index.isValid():
            return None
        doc = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{doc['title']}  ·  {_label(doc['kind'])}  ·  {doc['path']}"
        if role == Qt.ItemDataRole.ToolTipRole:
            return doc["path"]

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class _Row(QStyledItemDelegate):
    def __init__(self, parent):
        super().__init__(parent)
        self.icons = [icon(image, color, 19) for _, image, color, _ in _GROUPS]

    def sizeHint(self, option, index):
        return QSize(240, 65)

    def paint(self, painter, option, index):
        doc = index.model().rows[index.row()]
        group = _GROUP[doc["kind"]]
        rect = option.rect
        painter.save()
        painter.setClipRect(rect)
        flags = QStyle.StateFlag
        selected = option.state & flags.State_Selected
        bg = "#1c3634" if selected else RAISED if option.state & flags.State_MouseOver else PANEL
        painter.fillRect(rect, QColor(bg))
        painter.setPen(QColor(LINE))
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        if selected:
            painter.fillRect(rect.left(), rect.top(), 3, rect.height(), QColor(ACCENT))
        if option.state & flags.State_HasFocus:
            painter.setPen(QColor(BLUE))
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
        self.icons[group].paint(painter, rect.left() + 16, rect.center().y() - 9, 19, 19)
        content = rect.adjusted(49, 9, -15, -9)
        font = QFont(option.font)
        font.setPixelSize(13)
        painter.setFont(font)
        fm = QFontMetrics(font)
        heading = content.adjusted(0, 0, 0, -23)
        tint = _GROUPS[group][2]
        kind = _label(doc["kind"])
        painter.setPen(QColor(tint))
        painter.drawText(heading, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, kind)
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.setPen(QColor(MUTED))
        painter.drawText(content.adjusted(0, 23, 0, 0), left,
                         fm.elidedText(doc["path"], Qt.TextElideMode.ElideMiddle, content.width()))
        space = content.width() - fm.horizontalAdvance(kind) - 16
        font.setPixelSize(15)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(INK))
        painter.drawText(heading, left, QFontMetrics(font).elidedText(doc["title"], Qt.TextElideMode.ElideRight, space))
        painter.restore()


class WorkspaceWindow(QMainWindow):
    """Scan on demand. Only explicit actions read more than the index."""

    def __init__(self, root):
        super().__init__()
        self.setWindowTitle("Workspace · Praxic Studio")
        self.setMinimumSize(902, 550)
        self.resize(1240, 762)
        self.root = _resolve_root(root)
        self.group = 0
        self.index = None
        container = QWidget()
        self.setCentralWidget(container)
        outer = layout(container)
        outer.addWidget(self._header())
        split = layout(horizontal=True)
        outer.addLayout(split, 1)
        split.addWidget(self._sidebar())
        main = layout(margins=(24, 21, 24, 18), gap=15)
        split.addLayout(main, 1)
        heading = layout(horizontal=True, gap=12)
        self.heading = text("Workspace", "title")
        heading.addWidget(self.heading)
        heading.addStretch()
        self.count = text("", "muted")
        heading.addWidget(self.count)
        main.addLayout(heading)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by name, type or path")
        self.search.setAccessibleName("Search workspace")
        self.search.setStyleSheet("QToolButton {background:transparent; padding:0; border:0; min-height:0;}")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self.filter)
        main.addWidget(self.search)
        self.listing = QListView()
        self.listing.setAccessibleName("Workspace documents")
        self.listing.setStyleSheet("QListView {background:#171d21; border:1px solid #2c373e;}")
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.listing.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.listing.setUniformItemSizes(True)
        self.listing.setMouseTracking(True)
        self.model = _Documents(self)
        self.listing.setModel(self.model)
        self.listing.setItemDelegate(_Row(self.listing))
        self.listing.selectionModel().currentChanged.connect(self._details)
        self.listing.activated.connect(self.open_selected)
        main.addWidget(self.listing, 1)
        self.empty = text("", "muted", wrap=True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main.addWidget(self.empty, 1)
        split.addWidget(self._inspector())
        outer.addWidget(self._footer())
        for key, action in ((QKeySequence.StandardKey.Find, self.search.setFocus),
                            (QKeySequence.StandardKey.Refresh, self.refresh),
                            (QKeySequence.StandardKey.Open, self.browse)):
            QShortcut(key, self, activated=action)
        self._scan(self.root)
        self.search.setFocus()

    def _header(self):
        top = QFrame()
        top.setObjectName("top")
        top.setFixedHeight(64)
        row = layout(top, horizontal=True, margins=(22, 0, 22, 0), gap=10)
        row.addWidget(symbol("logo", size=28))
        row.addWidget(text("Praxic", "brand"))
        row.addWidget(text("Studio", "studio"))
        row.addSpacing(14)
        line = divider(vertical=True)
        line.setFixedHeight(22)
        row.addWidget(line)
        row.addSpacing(8)
        row.addWidget(symbol("folder"))
        self.folder = _limited("", "muted")
        row.addWidget(self.folder, 1)
        self.reload = button(" Refresh", image="replay", role="quiet", action=self.refresh)
        row.addWidget(self.reload)
        row.addWidget(button(" Open folder…", image="folder", action=self.browse))
        return top

    def _sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(194)
        column = layout(sidebar, margins=(13, 23, 13, 21), gap=4)
        label = text("BROWSE", "kicker")
        label.setContentsMargins(12, 0, 0, 10)
        column.addWidget(label)
        self.filters = QButtonGroup(self)
        for i, (name, image, _, _) in enumerate(_GROUPS):
            ctrl = button(" " + name, image=image, role="nav")
            ctrl.setCheckable(True)
            self.filters.addButton(ctrl, i)
            column.addWidget(ctrl)
        self.filters.button(0).setChecked(True)
        self.filters.idClicked.connect(self.set_group)
        column.addStretch()
        return sidebar

    def _inspector(self):
        inspector = QFrame()
        inspector.setObjectName("inspector")
        inspector.setFixedWidth(302)
        column = layout(inspector, margins=(19, 23, 19, 20), gap=10)
        column.addWidget(text("DOCUMENT", "kicker"))
        self.inspector = QScrollArea()
        self.inspector.setWidgetResizable(True)
        self.inspector.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inspector.setStyleSheet("QScrollArea, QWidget#description {background:#13191d;}")
        column.addWidget(self.inspector, 1)
        self.open_button = button("Open", role="primary", action=self.open_selected)
        self.changes_button = button(" Check changes…", image="diagnostics", action=self.check_changes)
        self.queue_button = button(" New queue from workflow…", image="queue", action=self.queue_workflow)
        self.raw_button = button(" View JSON", image="file", role="quiet", action=self.show_json)
        for ctrl in (self.open_button, self.changes_button, self.queue_button, self.raw_button):
            column.addWidget(ctrl)
        return inspector

    def _footer(self):
        bottom = QFrame()
        bottom.setObjectName("bottom")
        row = layout(bottom, horizontal=True, margins=(21, 7, 18, 7), gap=12)
        self.notice = _limited("", "notice")
        row.addWidget(self.notice, 1)
        self.total = text("", "caption")
        row.addWidget(self.total)
        self.details = button("Scan details", role="link", action=self.scan_details)
        row.addWidget(self.details)
        return bottom

    def _message(self, value, severity=""):
        self.notice.setToolTip(value)
        self.notice.setText(value)
        self.notice.setProperty("severity", severity)
        self.notice.style().unpolish(self.notice)
        self.notice.style().polish(self.notice)

    def browse(self):
        choice = QFileDialog.getExistingDirectory(self, "Browse workspace", str(self.root),
                                                   options=FD | QFileDialog.Option.DontResolveSymlinks)
        if choice:
            self.refresh(root=Path(choice))

    def refresh(self, checked=False, *, root=None):
        try:
            self._scan(_resolve_root(root) if root is not None else self.root)
        except ERRORS as exc:
            self._message(str(exc), "error")

    def _scan(self, root, *, max_files=None):
        if max_files is None and self.index and self.root == root:
            max_files = self.index["limits"]["max_files"]
        data = perform(self, "Finding Praxic documents…",
                       lambda: _scan_resolved(root) if max_files is None else _scan_resolved(root, max_files=max_files))
        new_root = self.root != root
        self.root, self.index = root, data
        self.folder.setText(root.name or str(root))
        self.folder.setToolTip(str(root))
        self.total.setText(f"{data['scanned']:,} / {data['limits']['max_files']:,} JSON files")
        warnings = len(data["diagnostics"]) + data["diagnostics_omitted"]
        suffix = f"  ({warnings})" if warnings else ""
        if data["skipped_count"]:
            suffix += f"  ·  {data['skipped_count']:,} skipped"
        self.details.setText("Scan details" + suffix)
        if data["truncated"]:
            self._message("Scan limit reached. See details or open a smaller folder.", "warn")
        elif warnings:
            self._message("Some files could not be read. See scan details.", "warn")
        else:
            self._message("Browsing reads documents only. No jobs have been started.")
        if new_root:
            self.search.clear()
            self.set_group(0)
        else:
            self.filter()

    def scan_details(self):
        data = self.index
        limits = data["limits"]
        dialog = Form(self, "Workspace scan", "Close")
        dialog.cancel.hide()
        dialog.resize(640, 430)
        dialog.body.addWidget(text(
            f"{count_text(len(data['items']), 'document')} found in {count_text(data['scanned'], 'JSON file')}. "
            f"Limits are {limits['max_files']:,} JSON files, {limits['max_depth']} levels, "
            f"{limits['file_bytes'] >> 20} MiB per file and {limits['total_bytes'] >> 20} MiB in total. "
            f"At most {limits['directory_entries']:,} folder, link and JSON candidates per directory and "
            f"{limits['total_entries']:,} overall. Up to {limits['directory_names']:,} file names per directory "
            f"and {limits['total_names']:,} overall.", wrap=True))
        dialog.body.addWidget(text(
            "Hidden files, links, environments, caches and build folders are skipped. "
            "Discovery does not resolve references or validate results.", "muted", wrap=True))
        lines = [f"{d['path']}   ·   {d['message']}" for d in data["diagnostics"]]
        if data["diagnostics_omitted"]:
            lines.append(f"{data['diagnostics_omitted']} additional warnings omitted")
        if data["skipped_count"]:
            lines.append(f"Skipped entries  ·  Showing {len(data['skipped'])} of {data['skipped_count']}")
            lines.extend(f"{d['path']}   ·   {d['reason']}" for d in data["skipped"])
        listing = QPlainTextEdit("\n".join(lines) or "No scan warnings.")
        listing.setAccessibleName("Scan warnings")
        listing.setReadOnly(True)
        dialog.body.addWidget(listing, 1)
        if data["scanned"] == limits["max_files"] < limits["total_entries"] and data["truncated"]:
            expand = button(f"Scan up to {limits['total_entries']:,} files", action=lambda: dialog.done(2))
            dialog.actions.insertWidget(0, expand)
        if dialog.exec() == 2:
            try:
                self._scan(self.root, max_files=limits["total_entries"])
            except ERRORS as exc:
                self._message(str(exc), "error")
        dialog.deleteLater()

    def set_group(self, group):
        self.group = group
        self.filters.button(group).setChecked(True)
        self.heading.setText(_GROUPS[group][0] if group else "Workspace")
        self.filter()

    def current(self):
        row = self.listing.currentIndex().row()
        return self.model.rows[row] if 0 <= row < len(self.model.rows) else None

    def filter(self):
        selected = self.current()
        query = self.search.text().casefold().split()
        rows = []
        for doc in self.index["items"]:
            if self.group and _GROUP[doc["kind"]] != self.group:
                continue
            haystack = " ".join((doc["title"], doc["path"], doc["kind"], _label(doc["kind"]))).casefold()
            if all(word in haystack for word in query):
                rows.append(doc)
        rows.sort(key=lambda d: (_GROUP[d["kind"]], d["path"]))
        self.model.replace(rows)
        self.count.setText(count_text(len(rows), "document"))
        self.listing.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        self.empty.setText("No matches. Change the search or choose another category." if self.index["items"] else
                           "No Praxic documents found. Choose another folder or check the scan details.")
        if rows:
            row = next((i for i, d in enumerate(rows) if selected and d["path"] == selected["path"]), 0)
            self.listing.setCurrentIndex(self.model.index(row))
        else:
            self._details()

    def _details(self, *_):
        doc = self.current()
        page = QWidget()
        page.setObjectName("description")
        card = layout(page, margins=(0, 5, 6, 8), gap=10)
        self.sources = {}
        self.check_action = None
        self.open_button.setVisible(bool(doc))
        self.raw_button.hide()
        self.queue_button.hide()
        self.changes_button.hide()
        if not doc:
            card.addWidget(text("Select a document to see its details.", "muted", wrap=True))
        else:
            kind = doc["kind"]
            _, image, color, _ = _GROUPS[_GROUP[kind]]
            row = layout(horizontal=True, gap=9)
            row.addWidget(symbol(image, color, 19))
            row.addWidget(text(_label(kind), "label"), 1)
            card.addLayout(row)
            title = text(doc["title"], "resource", wrap=True)
            title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            card.addWidget(title)
            path = text(doc["path"], "mono", wrap=True)
            path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            card.addWidget(path)
            if doc.get("scope") == "excerpt":
                card.addWidget(text("Study excerpt. Some observations or contradictions may be missing.",
                                    "warning", wrap=True))
            card.addSpacing(7)
            for key, n in doc["summary"].items():
                card.addWidget(divider())
                row = layout(horizontal=True)
                row.addWidget(text(key.replace("_", " ").capitalize(), "muted"), 1)
                row.addWidget(text(f"{n:,}", "label"))
                card.addLayout(row)
            card.addWidget(divider())
            self._links(doc, card)
            action = self.check_action or _action(doc)
            self.open_button.setText(action or "View JSON")
            self.open_button.setAccessibleName(self.open_button.text())
            self.raw_button.setVisible(bool(action))
            self.queue_button.setVisible(kind == "workflow")
            if kind == "workflow" or (kind == "run" and doc.get("snapshot_id")):
                snapshots = [item for item in self.index["items"] if item["kind"] == "impact-snapshot"
                             and (kind == "workflow" or item.get("snapshot_id") == doc["snapshot_id"])]
                self.changes_button.setVisible(bool(snapshots))
                if kind == "run" and not snapshots:
                    card.addWidget(text("No matching workflow snapshot in this scan.", "muted", wrap=True))
            if kind == "workflow":
                card.addWidget(text("Start a queue draft to review resources and dependencies before launch.",
                                    "caption", wrap=True))
        card.addStretch()
        if old := self.inspector.takeWidget():
            old.deleteLater()
        self.inspector.setWidget(page)

    def _links(self, doc, card):
        for key, kind, name in (("report_sha256", "run", "source run"),
                                ("table_provenance_sha256", "table-provenance", "source table")):
            if key not in doc:
                continue
            matches = [d for d in self.index["items"] if d["kind"] == kind and d["sha256"] == doc[key]]
            if not matches:
                card.addWidget(text(f"No matching {name}. It may have changed or be outside this scan.",
                                    "muted", wrap=True))
                continue
            self.sources[kind] = matches[0]
            link = button(f" Show {name}", image="right", role="link",
                          action=lambda checked=False, item=matches[0]: self.reveal(item))
            link.setToolTip(matches[0]["path"])
            card.addWidget(link)
        if "run" in self.sources and (doc["kind"] != "figure-provenance" or "table-provenance" in self.sources):
            kind = doc["kind"].split("-")[0]
            self.check_action = f"Check {kind}…"
            card.addWidget(text(f"Check the {kind} against the saved evidence before relying on it.",
                                "caption", wrap=True))

    def reveal(self, item):
        self.search.clear()
        self.set_group(0)
        self.listing.setCurrentIndex(self.model.index(self.model.rows.index(item)))

    def check_changes(self):
        from ._workspace_changes import WorkspaceChangesForm

        try:
            form = WorkspaceChangesForm(self, self.current())
            try:
                if form.exec() and form.target:
                    item, entry = form.target
                    self.reveal(item)
                    return self.open_selected(entry_id=entry)
            finally:
                form.deleteLater()
        except ERRORS as exc:
            self._message(str(exc), "error")

    def open_selected(self, *_, entry_id=None):
        doc = self.current()
        if not doc:
            return
        if doc["kind"] == "impact-snapshot":
            return self.check_changes()
        if not self.check_action and not _action(doc):
            return self.show_json()
        try:
            if self.check_action:
                from ._workspace_evidence import EvidenceForm

                form = EvidenceForm(self, doc, self.sources)
                try:
                    return form.exec()
                finally:
                    form.deleteLater()
            path = self.root / doc["path"]
            kind = doc["kind"]
            if kind == "queue-status" and doc.get("queue_fingerprint"):
                from ._queue_status import parse_status
                from ._queue_window import QueueWindow

                # A running queue publishes new status on every event. Bind to the
                # same plan while opening the current snapshot from the selected folder.
                status = parse_status(_read_current(self.root, doc["path"]))
                if status.get("fingerprint") != doc["queue_fingerprint"]:
                    raise ValueError("The queue changed after scanning. Refresh the workspace and select it again.")
                return show_window(QueueWindow(directory=path.parent, snapshot=status))
            read_item(self.root, doc)
            if kind == "workflow":
                from ._workflow_window import WorkflowWindow
                window = WorkflowWindow.from_path(path)
            elif kind == "module":
                from ._module_window import ModuleWindow
                window = ModuleWindow.from_path(path)
            elif kind == "study":
                from ._study_window import StudyWindow
                window = StudyWindow.from_path(path)
                if entry_id is not None:
                    if window.revision != doc["sha256"]:
                        window.deleteLater()
                        raise ValueError("This notebook changed. Refresh the workspace.")
                    window.select(entry_id)
            elif kind in ("queue-plan", "queue-status"):
                from ._queue_window import QueueWindow
                window = (QueueWindow.from_path(path) if kind == "queue-plan"
                          else QueueWindow.from_path(path.parent, kind="monitor"))
            elif kind == "config":
                env = _directory_env(path.parent)
                paths = {"project": path, "machine": config_path("machine", env=env)}
                window = StudioWindow(paths=paths, env=env)
            else:
                from ._workflow_results import ResultsForm
                return ResultsForm(self, path.parent, workflow=False).exec()
            return show_window(window)
        except ERRORS as exc:
            self._message(str(exc), "error")

    def queue_workflow(self):
        from ._queue_window import QueueWindow
        from .authoring import WorkflowDraft

        doc = self.current()
        if not doc or doc["kind"] != "workflow":
            return
        path = self.root / doc["path"]
        destination, _ = QFileDialog.getSaveFileName(
            self, "New queue plan", str(path.parent / "queue.json"), "Queue plan (*.json)",
            options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if not destination:
            return
        try:
            read_item(self.root, doc)
            WorkflowDraft.open(path)
            window = QueueWindow.from_path(destination, kind="new")
            job = {"id": identifier(doc["title"]), "workflow": os.path.relpath(path, window.draft.path.parent)}
            window.update_draft("set_job", job, selected=job["id"])
            return show_window(window)
        except ERRORS as exc:
            self._message(str(exc), "error")

    def show_json(self):
        doc = self.current()
        if not doc:
            return
        try:
            raw = read_item(self.root, doc)
        except ERRORS as exc:
            self._message(str(exc), "error")
            return
        dialog = Form(self, "Document contents", "Close")
        dialog.cancel.hide()
        dialog.resize(min(self.width() - 50, 900), min(self.height() - 50, 650))
        dialog.body.addWidget(text(doc["path"], "muted", wrap=True))
        content = QPlainTextEdit()
        content.setAccessibleName("Read-only JSON")
        content.setObjectName("code")
        content.setReadOnly(True)
        content.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        preview = raw.decode("utf-8-sig")
        limit = 128 * 1024
        if len(preview) > limit:
            dialog.body.addWidget(text(f"Preview limited to the first {limit:,} characters.", "warning"))
        content.setPlainText(preview[:limit])
        dialog.body.addWidget(content, 1)
        dialog.exec()
