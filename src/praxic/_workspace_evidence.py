"""Check indexed evidence in memory and trace verified values to saved branches."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QPlainTextEdit

from ._evidence import load_json
from ._figure_view import FigureView
from ._studio_task import perform
from ._studio_widgets import button, divider, layout, text
from ._workflow_forms import ERRORS, Form, count_text
from ._workflow_inspector import field_text
from ._workflow_results import ResultsForm, _table
from .citations import _check_citation
from .figures import FIGURE_FILE, _check_figure_bytes
from .tables import TABLE_FILE, _check_table_bytes
from .workspace import _read_current, read_item


def _check(root, item, sources):
    """Use only the indexed paths and fixed adjacent filenames. Ignore paths from the JSON."""
    raw = read_item(root, item)
    report = read_item(root, sources["run"])
    document = load_json(raw)
    if item["kind"] == "citation":
        return _check_citation(report, document), document, None, {}

    def companion(entry, name):
        path = Path(entry["path"]).with_name(name)
        return _read_current(root, path.as_posix(), limit=16 * 1024 * 1024)

    svg = None
    if item["kind"] == "table-provenance":
        provenance = raw
        result = _check_table_bytes(report, companion(item, TABLE_FILE), raw)
    else:
        provenance = read_item(root, sources["table-provenance"])
        table = companion(sources["table-provenance"], TABLE_FILE)
        svg = companion(item, FIGURE_FILE)
        result = _check_figure_bytes(report, table, provenance, svg, raw)
    # Only hand Qt an exact match for our renderer's output. Do not reopen the file.
    if result["status"] != "verified":
        return result, document, None, {}
    outputs = {}
    for column in load_json(provenance)["transformation"]["columns"]:
        source = column["source"]
        route = source.get("output") or source.get("artifact")
        if route:
            outputs[column["name"]] = route[0]
    return result, document, svg, outputs


class EvidenceForm(Form):
    def __init__(self, owner, item, sources):
        self.root, self.source = owner.root, sources["run"]
        result, record, svg, self.outputs = perform(
            owner, "Checking the saved evidence…", lambda: _check(self.root, item, sources)
        )
        kind = item["kind"].split("-")[0]
        super().__init__(owner, f"{kind.capitalize()} check", "Close")
        self.cancel.hide()
        self.result = result
        self.branch = self.output = None
        self.resize(min(1020, owner.width() - 48), min(722, owner.height() - 30))
        status = result["status"]
        row = layout(horizontal=True, gap=12)
        row.addWidget(text(status.capitalize(), "emphasis" if status == "verified" else "invalid"))
        row.addWidget(field_text(item["path"], "muted"), 1)
        self.body.addLayout(row)
        if status != "verified":
            self.resize(680, 350)
            reasons = result.get("mismatches", []) + result["issues"]
            details = QPlainTextEdit()
            details.setReadOnly(True)
            details.setAccessibleName("Evidence issues")
            details.setPlainText("\n".join(str(reason)[:512] for reason in reasons[:128]))
            self.body.addWidget(details, 1)
        elif kind == "figure":
            self._figure(record, svg)
        elif kind == "table":
            self._table(record)
        else:
            self._citation(record)
        self.body.addWidget(divider())
        self.body.addWidget(field_text("Report   ·   " + self.source["path"], "caption"))
        if "table-provenance" in sources:
            self.body.addWidget(field_text("Table   ·   " + sources["table-provenance"]["path"], "caption"))
        if status == "verified" and Path(self.source["path"]).name == "report.json":
            self.open_branch = button("Open branch…", role="link", image="right", action=self.show_branch)
            self.open_branch.setAutoDefault(False)
            self.actions.insertWidget(0, self.open_branch)

    def _figure(self, record, svg):
        self.points = {point["branch"]: point for point in record["points"]}
        self.canvas = FigureView()
        self.canvas.set_figure(svg, record)
        self.body.addWidget(self.canvas, 1)
        self.point = field_text("")
        self.body.addWidget(self.point)
        self.body.addWidget(text("Click a point or use the arrow keys. Click again to cycle overlapping points.",
                                 "caption", wrap=True))
        self.canvas.branchSelected.connect(self.describe)
        self.canvas.branchActivated.connect(self.activate)
        first = record["points"][0]["branch"]
        self.canvas.select_branch(first)
        self.describe(first)
        self.canvas.setFocus()

    def describe(self, branch):
        self.branch = branch
        point = self.points[branch]
        self.output = self.outputs.get(point["y"]["column"])
        values = [point["x"], point["y"], *point["series_cells"]]
        label = "   ·   ".join(f"{cell['column']} = {cell['text']}" for cell in values)
        self.point.setText(f"Branch {branch}   ·   {label[:360]}")
        self.point.setToolTip(label)

    def activate(self, branch):
        self.describe(branch)
        if hasattr(self, "open_branch"):
            self.show_branch()

    def _table(self, record):
        columns = record["table"]["columns"]
        rows = [(row["branch"], *(cell.get("value", cell.get("content_id")) for cell in row["cells"]))
                for row in record["rows"]]
        self.body.addWidget(text(f"{count_text(len(rows), 'row')} checked against the report. "
                                 "Select a cell for its recorded value.", "muted", wrap=True))
        self.table = _table(["Branch", *columns], rows, "Verified table", self)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.body.addWidget(self.table, 1)
        self.point = field_text("")
        self.body.addWidget(self.point)
        self.table.selectionModel().currentChanged.connect(self._select_cell)
        self.table.setCurrentIndex(self.table.model().index(0, 1))

    def _select_cell(self, index):
        if index.isValid():
            model = self.table.model()
            self.branch = model.rows[index.row()][0]
            key = model.names[index.column()]
            self.output = self.outputs.get(key) if index.column() else None
            value = index.data(Qt.ItemDataRole.UserRole)
            self.point.setText(f"Branch {self.branch}   ·   {key} = {value[:360]}")

    def _citation(self, record):
        self.resize(620, 0)
        self.branch = record["branch"]
        self.output = record["output"][0]
        value = record["result"]
        name = " / ".join(map(str, record["output"]))
        self.body.addWidget(field_text(f"Branch {self.branch}   ·   {name}"[:360], "section"))
        self.body.addWidget(field_text(str(value.get("value", value.get("content_id"))), "resource"))
        labels = "   ·   ".join(f"{key} = {v}" for key, v in record["choices"].items())
        if labels:
            self.body.addWidget(field_text(labels[:360], "muted"))
        self.body.addWidget(text(f"Source coverage   ·   {record['coverage']}", "caption"))
        if value["kind"] == "artifact":
            self.body.addWidget(text("The recorded ID and size match. The artifact itself was not opened.",
                                     "caption", wrap=True))

    def show_branch(self):
        try:
            self.problem.hide()
            read_item(self.root, self.source)
            source = self.root / self.source["path"]
            form = ResultsForm(self, source.parent, workflow=False)
            try:
                if form.summary["report_sha256"] != self.source["sha256"]:
                    raise ValueError("The source report changed. Refresh the workspace.")
                form.resize(min(1080, self.owner.width() - 48), min(660, self.owner.height() - 32))
                model = form.table.model()
                row = next(i for i, record in enumerate(model.rows) if record[0] == self.branch)
                column = model.names.index(self.output, 2) if self.output in model.names[2:] else 0
                form.table.setCurrentIndex(model.index(row, column))
                form.table.setFocus()
                form.exec()
            finally:
                form.deleteLater()
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
