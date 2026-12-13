"""Offscreen interaction checks using the scientific figure exporter."""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from praxic._figure_view import FigureView
from praxic.figures import FIGURE_FILE, PROVENANCE_FILE, export_figure
from test_figures import CONVERGENCE, quadrature as quadrature, synthetic


@pytest.fixture
def view():
    app = QApplication.instance() or QApplication([])
    widget = FigureView()
    widget.show()
    app.processEvents()
    yield widget
    widget.close()


def exported(tmp_path, source, **options):
    dest = tmp_path / "figure"
    assert export_figure(*source, dest, **options)["status"] == "exported"
    return (dest / FIGURE_FILE).read_bytes(), json.loads((dest / PROVENANCE_FILE).read_bytes())


def position(view, provenance, row):
    figure = provenance["figure"]
    pos = provenance["points"][row]["position"]
    scale = min(view.width() / figure["width"], view.height() / figure["height"])
    return QPoint(round(view.width() / 2 + scale * (pos["x"] - figure["width"] / 2)),
                  round(view.height() / 2 + scale * (pos["y"] - figure["height"] / 2)))


def test_quadrature_methods(view, quadrature, tmp_path):
    svg, data = exported(tmp_path, quadrature, **CONVERGENCE)
    selected, activated = [], []
    view.branchSelected.connect(selected.append)
    view.branchActivated.connect(activated.append)
    view.set_figure(svg, data)
    assert view.current_branch is None
    assert view.accessibleName() == CONVERGENCE["title"]
    for size, row in [((1100, 420), 5), ((650, 720), 10)]:
        view.resize(*size)
        before = view.grab().toImage()
        point = position(view, data, row)
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=point)
        branch = data["points"][row]["branch"]
        assert view.current_branch == selected[-1] == branch
        assert f"Branch {branch}," in view.accessibleDescription()
        assert "Absolute error" in view.accessibleDescription()
        assert before != view.grab().toImage()
        QTest.mouseDClick(view, Qt.MouseButton.LeftButton, pos=point)
        assert activated[-1] == branch
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(12, 12))
    assert selected == activated and len(selected) == 2


def test_keyboard_and_reset(view, quadrature, tmp_path):
    svg, data = exported(tmp_path, quadrature, **CONVERGENCE)
    view.set_figure(svg, data)
    selected, activated = [], []
    view.branchSelected.connect(selected.append)
    view.branchActivated.connect(activated.append)
    branches = [p["branch"] for p in data["points"]]
    view.select_branch(branches[2])
    assert view.current_branch == branches[2] and not selected
    for key in (Qt.Key.Key_Left, Qt.Key.Key_End, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_Right):
        QTest.keyClick(view, key)
    assert selected == [branches[1], branches[-1], branches[0], branches[1]]
    QTest.keyClick(view, Qt.Key.Key_Return)
    assert activated == [branches[1]]
    view.select_branch(-1)
    assert view.current_branch is None
    view.select_branch(branches[0])
    view.set_figure(svg, data)
    assert view.current_branch is None
    QTest.keyClick(view, Qt.Key.Key_Right)
    assert view.current_branch == branches[0]
    view.clear()
    QTest.keyClick(view, Qt.Key.Key_End)
    QTest.keyClick(view, Qt.Key.Key_Enter)
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=position(view, data, 0))
    assert view.current_branch is None and activated == [branches[1]]
    assert "Branch" not in view.accessibleDescription()


def test_overlap_cycles_and_nearby_marker_is_distinct(view, tmp_path):
    source = synthetic(tmp_path, [{"x": x, "y": 2} for x in (0, 1, 0, 0, 100)])
    svg, data = exported(tmp_path, source, x="x", y="y")
    view.set_figure(svg, data)
    selected, activated = [], []
    view.branchSelected.connect(selected.append)
    view.branchActivated.connect(activated.append)
    point = position(view, data, 0)
    for _ in range(4):
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=point)
    assert selected == [0, 2, 3, 0]
    QTest.mouseDClick(view, Qt.MouseButton.LeftButton, pos=point)
    assert activated == [0]
    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=position(view, data, 1))
    assert view.current_branch == 1
