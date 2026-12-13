"""Compare a declared workflow to one snapshot and follow the recorded evidence."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QHeaderView, QPlainTextEdit, QWidget

from ._evidence import load_json
from ._studio_task import perform
from ._studio_widgets import button, layout, text
from ._workflow_forms import ERRORS, Form, choice, count_text
from ._workflow_results import _impact_rows, _table
from ._workspace_impact import describe, scan_summary, trace
from .impact import compare_workflow
from .workspace import read_item


def _compare(root, index, workflow, snapshot, run):
    if run:
        read_item(root, run)
    read_item(root, workflow)
    previous = load_json(read_item(root, snapshot))
    data = compare_workflow(root / workflow["path"], previous)
    read_item(root, workflow)
    data["workspace"] = trace(data, root, index)
    return data


def _picker(label, items, selected, row):
    paths = [item["path"] for item in items]
    if not paths:
        raise ValueError(f"No {label.lower()} found. Open a folder containing the workflow and snapshot.")
    values = [(path, path) for path in paths]
    if len(paths) > 1 and not selected:
        values.insert(0, (f"Choose a {label.lower()}…", None))
    control = choice(values, selected)
    control.setAccessibleName(label)
    heading = text(label, "label")
    heading.setBuddy(control)
    column = layout(gap=5)
    column.addWidget(heading)
    column.addWidget(control)
    row.addLayout(column, 1)
    return control


class WorkspaceChangesForm(Form):
    def __init__(self, owner, selected):
        super().__init__(owner, "Check workflow changes", "Compare")
        self.target = self.report = self.results = None
        self.root, self.index = owner.root, owner.index
        self.items = {item["path"]: item for item in self.index["items"]}
        workflows = [d for d in self.items.values() if d["kind"] == "workflow"]
        snapshots = [d for d in self.items.values() if d["kind"] == "impact-snapshot"]
        kind, path = selected["kind"], selected["path"]
        self.run = selected if kind == "run" else None
        if self.run:
            snapshots = [s for s in snapshots if s.get("snapshot_id") == self.run.get("snapshot_id")]
            snapshots.sort(key=lambda s: Path(s["path"]).parent != Path(path).parent)
        row = layout(horizontal=True, gap=14)
        self.body.addLayout(row)
        self.workflow = _picker("Workflow", workflows, path if kind == "workflow" else None, row)
        default = path if kind == "impact-snapshot" else None
        if self.run and snapshots:
            default = snapshots[0]["path"]
        self.snapshot = _picker("Snapshot", snapshots, default, row)
        self.hint = text("Compare reads the workflow’s declared files and traces links in this scan. "
                         "It does not run code or write results.", "muted", wrap=True)
        self.body.addWidget(self.hint)
        self.warnings = button("View warnings…", action=self.show_warnings)
        self.actions.insertWidget(0, self.warnings)
        for picker in (self.workflow, self.snapshot):
            picker.currentIndexChanged.connect(self.invalidate)
        self.invalidate()

    def invalidate(self):
        self.report = self.target = None
        if self.results:
            self.body.removeWidget(self.results)
            self.results.hide()
            self.results.deleteLater()
            self.results = None
        self.hint.show()
        self.problem.hide()
        self.warnings.hide()
        self.submit.setEnabled(bool(self.workflow.currentData() and self.snapshot.currentData()))
        self.submit.setText("Compare")
        self.cancel.show()
        self.cancel.setText("Cancel")
        self.resize(min(860, self.screen().availableGeometry().width() - 40), 220)

    def apply(self):
        if self.report:
            index = self.review.currentIndex()
            if index.isValid():
                row = self.report["workspace"]["review"][index.row()]
                self.target = self.items[row["path"]], row.get("entry_id")
            self.accept()
            return
        workflow = self.items[self.workflow.currentData()]
        snapshot = self.items[self.snapshot.currentData()]
        try:
            data = perform(self, "Checking declared files and tracing evidence…",
                           lambda: _compare(self.root, self.index, workflow, snapshot, self.run))
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        self.display(data)

    def display(self, data):
        self.report = data
        self.problem.hide()
        self.hint.hide()
        self.results = QWidget()
        self.body.addWidget(self.results, 1)
        column = layout(self.results, gap=9)
        summary = (count_text(len(data["direct"]), "direct change") + "  ·  "
                   + count_text(len(data["downstream"]), "downstream module")
                   if data["changed"] else "No tracked changes")
        column.addWidget(text(summary, "label"))
        self.changes = _table(["Scope", "Name", "Finding"], _impact_rows(data), "Workflow changes", self)
        column.addWidget(self.changes, 2)
        evidence = data["workspace"]
        review = evidence["review"]
        issues = bool(evidence["diagnostics"] or evidence["diagnostics_omitted"] or evidence["truncated"])
        self.warnings.setVisible(issues)
        column.addWidget(text(scan_summary(evidence), "warning" if issues else "label", wrap=True))
        rows = [(f"{i}   {kind}", path, reason)
                for i, (kind, path, reason) in enumerate((describe(r, review) for r in review), 1)]
        self.review = _table(["Item", "Document", "Linked through"], rows, "Evidence to review", self)
        for view in (self.changes, self.review):
            view.verticalHeader().setDefaultSectionSize(32)
        self.review.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.review.setColumnWidth(2, 220)
        self.review.activated.connect(self.apply)
        column.addWidget(self.review, 3)
        column.addWidget(text("These links suggest what to review. They do not verify a result or prove a claim wrong.",
                              "muted", wrap=True))
        if rows:
            self.review.selectRow(0)
            self.review.setFocus()
        self.submit.setText("Open selected" if rows else "Close")
        self.cancel.setVisible(bool(rows))
        self.cancel.setText("Close")
        screen = self.screen().availableGeometry()
        self.resize(min(960, screen.width() - 40), min(812, screen.height() - 70))
        origin = self.owner.geometry().center() - self.rect().center()
        self.move(max(screen.left(), min(origin.x(), screen.right() - self.width())),
                  max(screen.top(), min(origin.y(), screen.bottom() - self.height())))

    def show_warnings(self):
        evidence = self.report["workspace"]
        form = Form(self, "Review warnings", "Close")
        form.cancel.hide()
        form.resize(650, 400)
        form.body.addWidget(text(scan_summary(evidence), "warning", wrap=True))
        lines = [f"{d['path']}   ·   {d['message']}" for d in evidence["diagnostics"]]
        if evidence["diagnostics_omitted"]:
            lines.append(f"{evidence['diagnostics_omitted']} additional warnings omitted")
        listing = QPlainTextEdit("\n".join(lines))
        listing.setReadOnly(True)
        listing.setAccessibleName("Review warnings")
        form.body.addWidget(listing, 1)
        form.exec()
        form.deleteLater()
