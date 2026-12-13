"""Offscreen interaction and layout checks for the optional Studio graph."""

import json
import os
import shutil
from copy import deepcopy
from itertools import combinations
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QPainterPathStroker, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from praxic._workflow_graph import WorkflowGraph
from praxic.authoring import WorkflowDraft
from praxic.starters import EXPERIMENTS, create_project

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "modules"


@pytest.fixture
def graph():
    app = QApplication.instance() or QApplication([])
    graph = WorkflowGraph()
    graph.resize(880, 480)
    graph.show()
    app.processEvents()
    yield graph
    graph.close()


def point(graph, name):
    return ((graph._cards[name].rect.center() - graph._view().topLeft()) * graph._scale).toPoint()


def check_fit(graph):
    assert graph._view().contains(graph._bounds)
    for a, b in combinations(graph._cards.values(), 2):
        assert not a.rect.intersects(b.rect)
    for source, dest, path, tip in graph._edges:
        assert path.pointAtPercent(0).x() == graph._cards[source].rect.right()
        assert tip.x() == graph._cards[dest].rect.left() - 7
        stroke = QPainterPathStroker().createStroke(path)
        for card in graph._cards.values():
            assert not stroke.intersects(card.rect.adjusted(1, 1, -1, -1))
    assert not graph.grab().isNull()


def test_selection_and_keyboard(graph):
    draft = WorkflowDraft.open(EXAMPLE)
    before = deepcopy(draft.data)
    events = []
    graph.nodeSelected.connect(events.append)
    graph.set_draft(draft)
    check_fit(graph)
    graph.select("score")
    assert "1 artifact" in graph.accessibleName() and "2 metrics" in graph.accessibleName()
    graph.select("")
    QTest.mouseClick(graph, Qt.LeftButton, pos=point(graph, "inputs.signal"))
    QTest.keyClick(graph, Qt.Key_Right)
    assert "Sweep" in graph.accessibleName()
    assert "table/csv/series" in graph.accessibleName()
    QTest.keyClick(graph, Qt.Key_Down)
    QTest.keyClick(graph, Qt.Key_End)
    QTest.keyClick(graph, Qt.Key_Escape)
    QTest.mouseClick(graph, Qt.LeftButton, pos=point(graph, "smooth"))
    QTest.mouseClick(graph, Qt.LeftButton, pos=QPoint(10, 10))
    assert events == ["inputs.signal", "smooth", "inputs.clean", "score", "", "smooth", ""]
    assert draft.data == before


def test_pan_zoom_and_refresh(graph):
    draft = WorkflowDraft.open(EXAMPLE)
    graph.set_draft(draft)
    graph.select("smooth")
    events = []
    graph.nodeSelected.connect(events.append)
    fit = graph._scale
    graph.zoom_in()
    assert graph._scale > fit
    graph.zoom_out()
    assert graph._scale == pytest.approx(fit)
    anchor = point(graph, "smooth")
    scene_anchor = graph._view().topLeft() + QPointF(anchor) / graph._scale
    wheel = QWheelEvent(QPointF(anchor), QPointF(graph.mapToGlobal(anchor)), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.NoModifier, Qt.ScrollPhase.ScrollUpdate, False)
    QApplication.sendEvent(graph, wheel)
    assert graph._scale > fit
    assert graph._view().topLeft() + QPointF(anchor) / graph._scale == scene_anchor
    anchor = point(graph, "smooth")
    end = anchor + QPoint(67, -32)
    QTest.mousePress(graph, Qt.LeftButton, pos=anchor)
    QTest.mouseMove(graph, end)
    QTest.mouseRelease(graph, Qt.LeftButton, pos=end)
    draft.clear_setting("smooth", "method")
    graph.set_draft(draft)
    assert graph._selected == "smooth" and point(graph, "smooth") == end
    assert not events
    graph.fit_graph()
    assert graph._scale == pytest.approx(fit)
    check_fit(graph)


def test_empty_and_disconnected(graph):
    draft = WorkflowDraft(EXAMPLE)
    graph.set_draft(draft)
    graph.zoom_in()
    graph.fit_graph()
    QTest.keyClick(graph, Qt.Key_Down)
    assert not graph.grab().isNull()
    draft.add_node("first", "smooth")
    draft.add_node("second", "score")
    graph.set_draft(draft)
    graph.select("first")
    assert "unbound" in graph.accessibleName()
    assert not graph._edges
    check_fit(graph)
    draft.remove_node("first")
    graph.set_draft(draft)
    assert not graph._selected


def test_multiple_sources_and_optional_input(graph, tmp_path):
    shutil.copytree(EXAMPLE / "score", tmp_path / "score")
    shutil.copytree(EXAMPLE / "data", tmp_path / "data")
    manifest = tmp_path / "score/module.json"
    data = json.loads(manifest.read_text())
    data["inputs"]["estimate"]["multiple"] = True
    data["inputs"]["reference"]["optional"] = True
    manifest.write_text(json.dumps(data))
    draft = WorkflowDraft(tmp_path)
    draft.add_node("compare", "score")
    for name in ("signal", "clean"):
        draft.add_input(name, f"data/{name}.csv", "table/csv/series")
        draft.connect("compare", "estimate", f"inputs.{name}")
    graph.set_draft(draft)
    graph.select("compare")
    assert "optional" in graph.accessibleName()
    assert len(graph._edges) == 2
    assert graph._edges[0][-1] == graph._edges[1][-1]
    check_fit(graph)


def test_long_chain_with_shared_file(graph):
    draft = WorkflowDraft.open(EXAMPLE)
    draft.connect("score", "reference", "inputs.signal")
    ref = "smooth.smoothed"
    for i in range(24):
        name = f"step_{i}"
        draft.add_node(name, "smooth")
        draft.connect(name, "signal", ref)
        ref = name + ".smoothed"
    draft.connect("score", "estimate", ref)
    graph.set_draft(draft)
    check_fit(graph)
    for _ in range(20):
        graph.zoom_in()
    QTest.keyClick(graph, Qt.Key_End)
    assert graph.rect().contains(point(graph, "score"))
    QTest.keyClick(graph, Qt.Key_0)
    check_fit(graph)


@pytest.mark.parametrize("preset", EXPERIMENTS)
def test_starters(graph, tmp_path, preset):
    root = tmp_path / preset
    create_project(root, preset=preset)
    graph.set_draft(WorkflowDraft.open(root))
    assert len(graph._edges) == 1
    for width, height in ((360, 240), (1200, 700)):
        graph.resize(width, height)
        check_fit(graph)
        QTest.mouseClick(graph, Qt.LeftButton, pos=point(graph, "experiment"))
        assert "Sweep" in graph.accessibleName()
