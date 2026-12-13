"""Read-only views of saved evidence and workflow impact, with offline HTML export."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QAbstractItemView, QFileDialog, QLineEdit, QMenu, QPlainTextEdit, QTableView

from ._evidence import load_json, workflow_issue
from ._studio_task import perform
from ._studio_widgets import button, layout, text
from ._workflow_forms import ERRORS, FD, Form, compact, count_text
from .citations import cite_result
from .impact import compare_workflow, snapshot_workflow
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
        if role == Qt.ItemDataRole.ToolTipRole:
            from html import escape
            return "<qt>" + escape(_display(value)) + "</qt>"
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


class CitationForm(Form):
    """Preview exactly what a reader will receive, including the choice labels."""

    def __init__(self, owner, branch, output):
        super().__init__(owner, "Cite a saved result", "Save citation")
        screen = self.screen().availableGeometry()
        self.resize(min(728, screen.width() - 48), min(680, screen.height() - 70))
        self.item = item = perform(owner, "Checking the selected observation…",
                                   lambda: cite_result(owner.directory, branch=branch, output=output))
        if item["report_sha256"] != owner.summary["report_sha256"]:
            raise ValueError("The report changed. Open the saved run again.")
        self.body.addWidget(text(f"Branch {branch}   ·   {output}   ·   {item['coverage'].replace('_', ' ')} coverage",
                                 "label", wrap=True))
        self.body.addWidget(text("Review the choice labels and value before sharing. A reader needs the exact "
                                 "saved report to check this citation.", "muted", wrap=True))
        self.data = json.dumps(item, allow_nan=False, indent=2) + "\n"
        preview = QPlainTextEdit(self.data)
        preview.setObjectName("code")
        preview.setReadOnly(True)
        preview.setAccessibleName("Citation file content")
        self.body.addWidget(preview, 1)
        self.body.addWidget(text("New citation file", "label"))
        row = layout(horizontal=True, gap=8)
        self.path = QLineEdit(str(owner.directory / f"branch-{branch}-{output[:60]}.json"))
        self.path.setAccessibleName("New citation file")
        row.addWidget(self.path, 1)
        row.addWidget(button("Browse…", action=self.browse))
        self.body.addLayout(row)

    def browse(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save citation", self.path.text(), "JSON (*.json)",
                                              options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if path:
            self.path.setText(path)

    def commit(self):
        self.destination = self.owner.directory / Path(self.path.text()).expanduser()
        self.owner.check_report()
        with self.destination.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(self.data)


class ResultsForm(Form):
    def __init__(self, owner, directory, *, workflow=None):
        super().__init__(owner, f"Saved results   /   {directory.name}", "Close")
        self.directory = directory
        self.cancel.hide()
        self.plot = button(" Figure…", image="review", action=self.open_plot)
        self.actions.insertWidget(0, self.plot)
        self.resize(min(owner.width() - 60, 1100), min(owner.height() - 30, 660))
        self.review = None
        self.destination = None
        self.summary = inspect_run(directory)
        raw = (directory / "report.json").read_bytes()
        if self.summary["report_sha256"] != hashlib.sha256(raw).hexdigest():
            raise ValueError("The report changed while opening. Open it again.")
        if not self.summary["branches"]:
            raise ValueError("Cannot display this run. " + " ".join(self.summary["issues"][:2]))
        report = load_json(raw)
        names, rows = _columns(report)
        self.choices = {b["index"]: b.get("choices") for b in report["branches"]
                        if isinstance(b, dict) and type(b.get("index")) is int}
        evidence = report.get("workflow_evidence")
        self.snapshot_id = evidence["snapshot_id"] if evidence and not workflow_issue(report) else None
        counts = self.summary["counts"]
        self.body.addWidget(text(
            f"{count_text(len(rows), 'branch', 'es')}   ·   {counts['fresh']} fresh   ·   {counts['hit']} cached   ·   "
            f"{counts['reused']} shared   ·   {count_text(self.summary['warning_count'] or 0, 'warning')}",
            "muted", wrap=True))
        if self.summary["issues"]:
            self.plot.setEnabled(False)
            self.plot.setToolTip("Figures need a complete run.")
            issues = self.summary["issues"]
            if issues == ["partial run (selection)"]:
                message = "Selected points only. Branch numbers refer to the full run."
            else:
                message = "Incomplete evidence. " + "  ·  ".join(issues[:3])
            self.body.addWidget(text(message, "warning", wrap=True))
        self.table = _table(names, rows, "Recorded branch outputs", self)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.body.addWidget(self.table, 1)
        self.detail = text("Select a result to inspect its value.", "caption", wrap=True)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.table.selectionModel().currentChanged.connect(self._details)
        point = layout(horizontal=True, gap=8)
        point.addWidget(self.detail, 1)
        self.cite = button("Cite result…", action=self.save_citation)
        self.cite.setEnabled(False)
        point.addWidget(self.cite)
        self.note = button("Add to study")
        self.note.setEnabled(False)
        menu = QMenu(self.note)
        menu.addAction("Choose notebook…", self.add_observation)
        menu.addAction("New notebook…", lambda: self.add_observation(new=True))
        self.note.setMenu(menu)
        point.addWidget(self.note)
        self.rerun = button("Rerun point…", action=self.rerun_point)
        self.rerun.setEnabled(False)
        self.rerun.setVisible(bool(self.snapshot_id and workflow is None and any(self.choices.values())))
        point.addWidget(self.rerun)
        self.body.addLayout(point)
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
        if not index.isValid():
            self.cite.setEnabled(False)
            self.note.setEnabled(False)
            self.rerun.setEnabled(False)
            return
        branch, _, values = self.table.model().rows[index.row()]
        self.cite.setEnabled(index.column() >= 2 and self.table.model().names[index.column()] in values)
        self.note.setEnabled(self.cite.isEnabled())
        self.rerun.setEnabled(bool(self.choices.get(branch)))
        self.detail.setText(f"{self.table.model().names[index.column()]}   ·   {index.data(Qt.ItemDataRole.UserRole)}"[:512])

    def open_plot(self):
        from ._workflow_plot import PlotForm
        self.problem.hide()
        try:
            PlotForm(self).exec()
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()

    def check_report(self):
        if hashlib.sha256((self.directory / "report.json").read_bytes()).hexdigest() != self.summary["report_sha256"]:
            raise ValueError("The report changed. Open the saved run again.")

    def save_citation(self):
        index = self.table.currentIndex()
        if not index.isValid() or index.column() < 2:
            return
        model = self.table.model()
        self.problem.hide()
        try:
            form = CitationForm(self, model.rows[index.row()][0], model.names[index.column()])
            if form.exec():
                self.detail.setText(f"Saved citation   ·   {form.destination.name}")
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()

    def add_observation(self, *, new=False):
        from ._studio import show_window
        from ._study_forms import NewStudyForm, NoteForm
        from ._study_window import StudyWindow

        index = self.table.currentIndex()
        if not index.isValid() or index.column() < 2:
            return
        model = self.table.model()
        branch, output = model.rows[index.row()][0], model.names[index.column()]
        self.problem.hide()
        try:
            item = perform(self, "Checking the saved result…",
                           lambda: cite_result(self.directory, branch=branch, output=output))
            if item["report_sha256"] != self.summary["report_sha256"]:
                raise ValueError("The report changed. Open the saved run again.")
            if new:
                form = NewStudyForm(self, self.root)
                if not form.exec():
                    return
                path = form.destination
            else:
                path, _ = QFileDialog.getOpenFileName(self, "Choose a study notebook", str(self.root / "study.json"),
                                                       "Notebooks (*.json)", options=FD)
                if not path:
                    return
            window = StudyWindow.from_path(path)
            choices = ", ".join(f"{key}={value}" for key, value in item["choices"].items())
            result = item["result"]
            value = (json.dumps(result["value"], ensure_ascii=False) if result["kind"] == "scalar"
                     else "content ID " + result["content_id"])
            statement = (f"Branch {branch}" + (f" ({choices})" if choices else "") +
                         f" returned {output} = {value}. Report coverage: {item['coverage'].replace('_', ' ')}.")
            note = NoteForm(window, statement=statement, report=self.directory / "report.json",
                            report_id=item["report_sha256"], parent=self)
            if window.append(note):
                self.accept()
                return show_window(window)
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()

    def rerun_point(self):
        from ._workflow_run import RunForm

        index = self.table.currentIndex()
        if not index.isValid() or not self.snapshot_id:
            return
        self.problem.hide()
        try:
            self.check_report()
            workflow = self.owner._saved_workflow()
            snapshot = perform(self, "Checking declared inputs and modules…", lambda: snapshot_workflow(workflow))
            if snapshot["id"] != self.snapshot_id:
                raise ValueError("The workflow or its files have changed. Check changes before running a new study.")
            branch = self.table.model().rows[index.row()][0]
            select = self.choices[branch]
            if not isinstance(select, dict) or set(select) != set(workflow.sweeps) or not select:
                raise ValueError("This branch does not specify every workflow choice.")
            position = 0
            for axis, options in workflow.sweeps.items():
                labels = list(map(str, options))
                if select[axis] not in labels:
                    raise ValueError("A recorded choice is missing from the workflow.")
                position = position * len(options) + labels.index(select[axis])
            if position != branch:
                raise ValueError("Branch index and recorded choices disagree.")
            if RunForm(self.owner, workflow, select=select, branch=branch, snapshot_id=self.snapshot_id).exec():
                self.accept()
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()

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
            self.check_report()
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


def _impact_rows(data):
    rows = [("Module", node, ", ".join(why)) for node, why in data["direct"].items()]
    for key, values in data["changes"].items():
        if key == "inputs":
            for name in values:
                before = data["original"]["inputs"].get(name)
                after = data["current"]["inputs"].get(name)
                if before is None or after is None:
                    reason = "Added" if before is None else "Removed"
                elif before["sha256"] != after["sha256"]:
                    reason = "File contents changed"
                else:
                    reason = "Input declaration changed"
                rows.append(("Input", name, reason))
        elif values:
            rows.append((key.replace("_", " ").title(), ", ".join(values), "Declaration changed"))
    if data["downstream"]:
        rows.append(("Downstream", ", ".join(data["downstream"]), "Consumes affected results"))
    for key in ("artifacts", "metrics"):
        for name in ("affected", "unaffected"):
            if data[name][key]:
                rows.append((key.title(), ", ".join(data[name][key]),
                             "Potentially affected" if name == "affected" else "No tracked dependency changed"))
    return rows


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
        rows = _impact_rows(data)
        self.table = _table(["Scope", "Name", "Finding"], rows, "Workflow changes", self)
        self.body.addWidget(self.table, 1)
        self.body.addWidget(text("Only declared dependencies are considered. Affected modules may still reuse "
                                 "cached results when the bytes reaching them are unchanged.", "muted", wrap=True))
        self.body.addWidget(text(f"Snapshot {old['id'][:16]}   ·   Current {new['id'][:16]}", "mono"))

    def commit(self):
        pass
