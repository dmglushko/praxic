"""Read-only views of saved evidence and workflow impact, with offline HTML export."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QAbstractItemView, QFileDialog, QLineEdit, QTableView

from ._evidence import load_json
from ._studio_task import perform
from ._studio_widgets import button, layout, text
from ._workflow_forms import ERRORS, FD, Form, compact, count_text
from .impact import compare_workflow
from .inspection import inspect_run
from .visual_review import write_review_html


def _display(value):
    if isinstance(value, dict):
        artifact = value.get("$artifact")
        if isinstance(artifact, dict) and isinstance(artifact.get("content_id"), str):
            return "ID " + artifact["content_id"]
        return "(structured value)"
    if isinstance(value, list):
        return f"List of {len(value)}"
    return compact(value) if value is not None else ""


class _Rows(QAbstractTableModel):
    """Format only visible cells. Never open an artifact referenced by a report."""

    def __init__(self, names, rows, parent):
        super().__init__(parent)
        self.names = names
        self.rows = rows

    def rowCount(self, parent=None):
        return len(self.rows)

    def columnCount(self, parent=None):
        return len(self.names)

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.names[section]

    def data(self, index, role):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        column = index.column()
        value = (row[2].get(self.names[column]) if column >= 2 and isinstance(row[2], dict) else row[column])
        if role == Qt.ItemDataRole.UserRole:
            return _display(value)
        if role == Qt.ItemDataRole.DisplayRole:
            if isinstance(value, float):
                return format(value, ".8g")
            result = _display(value)
            if isinstance(value, dict) and result.startswith("ID "):
                return result[3:13] + "…"
            return result
        if role == Qt.ItemDataRole.TextAlignmentRole and type(value) in (float, int):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None


def _table(names, rows, title, owner):
    view = QTableView(owner)
    view.setAccessibleName(title)
    view.setModel(_Rows(names, rows, view))
    view.setShowGrid(False)
    view.setAlternatingRowColors(True)
    view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    view.verticalHeader().hide()
    view.verticalHeader().setDefaultSectionSize(36)
    head = view.horizontalHeader()
    head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    head.setStretchLastSection(True)
    head.setResizeContentsPrecision(60)
    view.resizeColumnsToContents()
    for i in range(len(names)):
        view.setColumnWidth(i, min(242, max(view.columnWidth(i) + 10, 78 if not i else 106)))
    return view


def _columns(report):
    aliases = {}
    records = []
    for branch in report["branches"]:
        if not isinstance(branch, dict) or type(branch.get("index")) is not int:
            continue
        outputs = branch.get("outputs")
        if isinstance(outputs, dict) and outputs.keys() == {"$map"}:
            outputs = outputs["$map"]
        if not isinstance(outputs, dict):
            outputs = {}
        for key, value in outputs.items():
            aliases.setdefault(key, isinstance(value, (dict, list)))
        records.append((branch["index"], branch.get("error"), outputs))
    keys = sorted(aliases, key=aliases.get)
    names = ["Branch", "Status", *keys]
    rows = [(i, f"Failed · {error}" if error is not None else "Recorded", outputs)
            for i, error, outputs in records]
    return names, rows


def review_file(path):
    for name in ("review.json", f"{path.stem}-review.json", "workflow-review.json"):
        candidate = path.parent / name
        if candidate.is_file():
            return candidate
    return None


class ResultsForm(Form):
    def __init__(self, owner, directory, *, workflow=None):
        super().__init__(owner, f"Saved results   /   {directory.name}", "Close")
        self.directory = directory
        self.cancel.hide()
        self.resize(min(owner.width() - 60, 1100), min(owner.height() - 30, 660))
        self.review = None
        self.destination = None
        self.summary = inspect_run(directory)
        raw = (directory / "report.json").read_bytes()
        if self.summary["report_sha256"] != hashlib.sha256(raw).hexdigest():
            raise ValueError("The report changed while opening. Open it again.")
        if not self.summary["branches"]:
            raise ValueError("Cannot display this run. " + " ".join(self.summary["issues"][:2]))
        names, rows = _columns(load_json(raw))
        counts = self.summary["counts"]
        self.body.addWidget(text(
            f"{count_text(len(rows), 'branch', 'es')}   ·   {counts['fresh']} fresh   ·   {counts['hit']} cached   ·   "
            f"{counts['reused']} shared   ·   {count_text(self.summary['warning_count'] or 0, 'warning')}",
            "muted", wrap=True))
        if self.summary["issues"]:
            self.body.addWidget(text("Incomplete evidence. " + "  ·  ".join(self.summary["issues"][:3]),
                                     "warning", wrap=True))
        self.table = _table(names, rows, "Recorded branch outputs", self)
        self.body.addWidget(self.table, 1)
        self.detail = text("Select a cell to see its full value.", "caption", wrap=True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.table.selectionModel().currentChanged.connect(self._details)
        self.body.addWidget(self.detail)
        self.body.addWidget(text("Compare methods with a review protocol", "label"))
        bar = layout(horizontal=True, gap=8)
        self.protocol = QLineEdit()
        self.protocol.setPlaceholderText("Select review.json")
        self.protocol.setAccessibleName("Review protocol")
        if workflow is None:
            workflow = owner.draft.path
        self.root = workflow.parent if workflow else directory
        source = review_file(workflow) if workflow else None
        if source:
            self.protocol.setText(str(source))
        self.protocol.textChanged.connect(self._reset)
        bar.addWidget(self.protocol, 1)
        bar.addWidget(button("Browse…", action=self.browse))
        self.export = button("Create HTML…", action=self.create)
        bar.addWidget(self.export)
        self.body.addLayout(bar)
        result = layout(horizontal=True, gap=8)
        self.outcome = text("", "caption", wrap=True)
        result.addWidget(self.outcome, 1)
        self.open_file = button("Open review", role="link", action=self.open_review)
        result.addWidget(self.open_file)
        self.body.addLayout(result)
        self._reset()

    def _details(self, index):
        self.detail.setText(f"{self.table.model().names[index.column()]}   ·   {index.data(Qt.ItemDataRole.UserRole)}"[:512])

    def _reset(self):
        self.review = None
        self.destination = None
        self.open_file.hide()
        self.outcome.setText("Report SHA-256   " + self.summary["report_sha256"])
        self.export.setEnabled(bool(self.protocol.text().strip()))
        self.problem.hide()

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose review protocol", str(self.root),
                                               "Protocol (*.json)", options=FD)
        if path:
            self.protocol.setText(path)

    def create(self):
        path, _ = QFileDialog.getSaveFileName(self, "Create an offline review", str(self.directory / "review.html"),
                                               "HTML (*.html)", options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if not path:
            return
        self._reset()
        try:
            target = Path(path)
            if target.suffix.lower() not in (".html", ".htm"):
                target = Path(path + ".html")
            current = (self.directory / "report.json").read_bytes()
            if hashlib.sha256(current).hexdigest() != self.summary["report_sha256"]:
                raise ValueError("The report has changed. Open the saved run again.")
            protocol = self.root / self.protocol.text()
            self.review = perform(self, "Preparing offline review…",
                                  lambda: write_review_html(self.directory, protocol, target))
            if self.review["source_sha256"] != self.summary["report_sha256"]:
                raise ValueError("The report changed during export. Check the files before using this HTML.")
            self.destination = target
            self.outcome.setText(f"{self.review['status'].capitalize()}   ·   {count_text(len(self.review['pairs']), 'pair')}"
                                 f"   ·   {target.name}")
            self.open_file.show()
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()

    def open_review(self):
        if self.destination and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.destination.absolute()))):
            self.problem.setText("Open the HTML file in a browser on this machine.")
            self.problem.show()

    def commit(self):
        pass


class ImpactForm(Form):
    def __init__(self, owner, snapshot):
        super().__init__(owner, "Changes since the snapshot", "Close")
        self.cancel.hide()
        self.resize(710, 510)
        path = owner.draft.path
        self.report = data = perform(owner, "Comparing workflow files…", lambda: compare_workflow(path, snapshot))
        old, new = data["original"], data["current"]
        self.body.addWidget(text(
            ("Declared files and workflow unchanged" if not data["changed"] else
             f"{count_text(len(data['direct']), 'direct change')}  ·  {count_text(len(data['downstream']), 'downstream module')}")
            + f"  ·  {old['branches']} → {new['branches']} branches", "label", wrap=True))
        rows = [("Module", node, ", ".join(why)) for node, why in data["direct"].items()]
        for key, values in data["changes"].items():
            if values:
                rows.append((key.replace("_", " ").title(), ", ".join(values), "Declaration changed"))
        if data["downstream"]:
            rows.append(("Downstream", ", ".join(data["downstream"]), "Consumes affected results"))
        for key in ("artifacts", "metrics"):
            for name in ("affected", "unaffected"):
                if data[name][key]:
                    rows.append((key.title(), ", ".join(data[name][key]),
                                 "Potentially affected" if name == "affected" else "No tracked dependency changed"))
        self.table = _table(["Scope", "Name", "Finding"], rows, "Workflow changes", self)
        self.body.addWidget(self.table, 1)
        self.body.addWidget(text("Only declared dependencies are considered. Affected modules may still reuse "
                                 "cached results when the bytes reaching them are unchanged.", "muted", wrap=True))
        self.body.addWidget(text(f"Snapshot {old['id'][:16]}   ·   Current {new['id'][:16]}", "mono"))

    def commit(self):
        pass
