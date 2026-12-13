"""Draw from saved results and take a marker back to its original branch."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QFrame, QLineEdit, QListWidget, QListWidgetItem, QScrollArea, QWidget

from ._evidence import is_number
from ._figure_view import FigureView
from ._studio_task import perform
from ._studio_widgets import button, divider, layout, text
from ._workflow_forms import ERRORS, FD, Form, choice, count_text
from ._workflow_inspector import field_text
from .figures import MAX_POINTS, _destination, _plot
from .tables import _Incomplete, _publish, _read_regular


def _render(report, digest, declaration):
    raw = _read_regular(report)
    if sha256(raw).hexdigest() != digest:
        raise ValueError("The report changed. Reopen the saved results.")
    try:
        return _plot(raw, declaration)
    except _Incomplete as exc:
        raise ValueError(" ".join(str(issue) for issue in exc.args[:2])[:240]) from None


def _eligible(model):
    """Offer only scalar columns that exist in every branch."""
    if len(model.rows) > MAX_POINTS:
        raise ValueError(f"A plot can show up to {MAX_POINTS:,} observations.")
    numbers, groups = [], []
    for key in model.names[2:]:
        values = [row[2].get(key) for row in model.rows]
        if all(is_number(v) for v in values):
            numbers.append(key)
        if all(is_number(v) or type(v) in (str, bool) for v in values):
            groups.append(key)
    if len(numbers) < 2:
        raise ValueError("A figure needs two numeric outputs recorded for every branch.")
    return numbers, groups


class PlotForm(Form):
    def __init__(self, owner):
        model = owner.table.model()
        numbers, groups = _eligible(model)
        super().__init__(owner, "Explore a figure", "Go to result")
        self.directory = owner.directory
        self.digest = owner.summary["report_sha256"]
        self.cancel.setText("Close")
        self.submit.setEnabled(False)
        self.submit.setDefault(False)
        self.submit.setAutoDefault(False)
        screen = owner.screen().availableGeometry()
        self.resize(min(1260, max(850, screen.width() - 42)), min(778, screen.height() - 64))
        self.files = self.metadata = self.destination = None
        self.branch = None
        self.rows = {b[0]: i for i, b in enumerate(model.rows)}
        self.points = {}
        here = owner.table.currentIndex()
        focus = model.names[here.column()] if here.isValid() and here.column() >= 2 else None
        self.branch = model.rows[here.row()][0] if here.isValid() else None
        axes = next(iter(owner.choices.values()), {}) or {}
        x = next((name for name in numbers if name in axes and name != focus), None)
        x = x or next(name for name in numbers if name != focus)
        y = focus if focus in numbers else next(name for name in numbers if name != x)
        main = layout(horizontal=True, gap=17)
        self.body.addLayout(main, 1)
        sidebar = QScrollArea()
        sidebar.setFixedWidth(260)
        sidebar.setWidgetResizable(True)
        form = QWidget()
        form.setObjectName("page")
        sidebar.setWidget(form)
        controls = layout(form, margins=(1, 0, 11, 0), gap=10)
        main.addWidget(sidebar)
        controls.addWidget(text("Plot title", "label"))
        self.title = QLineEdit()
        self.title.setAccessibleName("Plot title")
        self.title.setPlaceholderText("Use output names")
        controls.addWidget(self.title)
        self.style = choice([("Markers", "scatter"), ("Connect in x order", "line")])
        self.style.setAccessibleName("Plot style")
        controls.addWidget(self.style)
        for key, initial in (("x", x), ("y", y)):
            controls.addWidget(divider())
            name = key.upper() + " axis"
            controls.addWidget(text(name, "label"))
            control = choice([(key, key) for key in numbers], initial)
            control.setAccessibleName(name)
            setattr(self, key, control)
            controls.addWidget(control)
            line = layout(horizontal=True, gap=7)
            scale = choice([("Linear", "linear"), ("Log", "log")])
            scale.setMinimumWidth(103)
            scale.setAccessibleName(name + " scale")
            setattr(self, key + "_scale", scale)
            line.addWidget(scale)
            unit = QLineEdit()
            unit.setPlaceholderText("Unit")
            unit.setAccessibleName(name + " unit")
            setattr(self, key + "_unit", unit)
            line.addWidget(unit, 1)
            controls.addLayout(line)
        controls.addWidget(divider())
        controls.addWidget(text("Group by", "label"))
        self.series = QListWidget()
        self.series.setAccessibleName("Series columns, select up to four")
        self.series.setStyleSheet("QListWidget{border:1px solid #39474f;border-radius:6px;padding:4px;}"
                                  "QListWidget::item{padding:3px;}")
        self.series.setMinimumHeight(78)
        self.series.setMaximumHeight(142)
        for key in groups:
            item = QListWidgetItem(key, self.series)
            item.setCheckState(Qt.Checked if key == "method" else Qt.Unchecked)
        controls.addWidget(self.series, 1)
        self.redraw = button("Update plot", image="review", action=self.refresh)
        self.redraw.setAutoDefault(False)
        controls.addWidget(self.redraw)
        display = layout(gap=11)
        main.addLayout(display, 1)
        self.canvas = FigureView()
        self.canvas.setMinimumSize(360, 230)
        display.addWidget(self.canvas, 1)
        strip = QFrame()
        strip.setObjectName("panel")
        row = layout(strip, horizontal=True, margins=(14, 11, 14, 11), gap=14)
        self.point = field_text("", "label")
        row.addWidget(self.point, 1)
        self.count = text("", "caption")
        row.addWidget(self.count)
        display.addWidget(strip)
        self.hint = field_text("Click a point or move with the arrow keys. Press Enter to open its result.", "caption")
        display.addWidget(self.hint)
        self.save = button(" Save table and figure…", image="export", action=self.publish)
        self.save.setAutoDefault(False)
        self.actions.insertWidget(0, self.save)
        for item in (self.x, self.y, self.x_scale, self.y_scale, self.style):
            item.currentIndexChanged.connect(self.invalidate)
        for item in (self.title, self.x_unit, self.y_unit):
            item.textChanged.connect(self.invalidate)
        self.series.itemChanged.connect(self.invalidate)
        self.canvas.branchSelected.connect(self.describe)
        self.canvas.branchActivated.connect(self.activate)
        self.refresh()

    def invalidate(self):
        self.files = self.metadata = self.destination = None
        self.canvas.clear()
        self.points.clear()
        self.point.setText("Update the plot to apply your changes.")
        self.count.clear()
        self.hint.setText("Each marker uses one row of the saved report.")
        self.save.setEnabled(False)
        self.submit.setEnabled(False)
        self.problem.hide()

    def declaration(self):
        return {
            "x": self.x.currentData(), "y": self.y.currentData(),
            "x_scale": self.x_scale.currentData(), "y_scale": self.y_scale.currentData(),
            "x_unit": self.x_unit.text().strip() or None, "y_unit": self.y_unit.text().strip() or None,
            "series": [self.series.item(i).text() for i in range(self.series.count())
                       if self.series.item(i).checkState() == Qt.Checked],
            "style": self.style.currentData(), "title": self.title.text().strip() or None,
        }

    def refresh(self):
        self.invalidate()
        spec = self.declaration()
        try:
            self.files, self.metadata = perform(self, "Drawing saved observations…",
                lambda: _render(self.directory / "report.json", self.digest, spec))
            self.points = {item["branch"]: item for item in self.metadata["points"]}
            self.canvas.set_figure(self.files["figure/figure.svg"], self.metadata)
            self.canvas.select_branch(self.branch)
            if self.branch is not None:
                self.describe(self.branch)
            else:
                self.point.setText("Select a marker to see its exact values.")
            self.count.setText(count_text(len(self.rows), "point"))
            self.save.setEnabled(True)
            self.hint.setText("Use arrow keys or click a marker. Repeat a click to cycle coincident points. "
                              "Press Enter to open its result.")
            self.canvas.setFocus()
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()

    def describe(self, branch):
        self.branch = branch
        point = self.points[branch]
        values = [point["x"], point["y"], *point["series_cells"]]
        self.point.setText(f"Branch {branch}   ·   " +
                           "   ·   ".join(f"{cell['column']} = {cell['text']}" for cell in values)[:320])
        self.submit.setEnabled(True)

    def activate(self, branch):
        self.describe(branch)
        self.apply()

    def commit(self):
        if self.metadata is None or self.branch is None:
            raise ValueError("Draw the plot and select a marker first.")
        self.owner.check_report()
        table = self.owner.table
        column = table.model().names.index(self.y.currentData(), 2)
        table.setCurrentIndex(table.model().index(self.rows[self.branch], column))
        table.setFocus()

    def publish(self):
        if self.files is None:
            return
        output, _ = QFileDialog.getSaveFileName(self, "New folder for table and figure",
                                                str(self.directory.parent / (self.directory.name + "-plot")),
                                                "Folder name (*)", options=FD | QFileDialog.Option.DontConfirmOverwrite)
        if not output:
            return
        try:
            folder = _destination(self.directory.parent / Path(output).expanduser(), self.directory)
            self.owner.check_report()
            payload = self.files
            perform(self, "Saving the plotted values and provenance…", lambda: _publish(folder, payload))
            self.destination = folder
            self.problem.hide()
            self.hint.setText(f"Saved {folder.name}/table and {folder.name}/figure. "
                              "Check the choice labels in both provenance files before sharing.")
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
