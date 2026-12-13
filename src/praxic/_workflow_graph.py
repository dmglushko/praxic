"""Read-only, zoomable view of an in-memory workflow draft."""

from __future__ import annotations

from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from html import escape

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QApplication, QToolTip, QWidget

from ._studio_style import ACCENT, AMBER, BLUE, INK, LINE, MUTED, PANEL, PAPER, RAISED, icon
from .authoring import WorkflowDraft

_WIDTH = 224
_GAP = 76
_HEADER = 46
_ROW = 48


@dataclass
class _Card:
    name: str
    title: str
    file: bool = False
    # Each row has a label, detail, and socket color.
    inputs: list[tuple[str, str, str]] = field(default_factory=list)
    outputs: list[tuple[str, str, str]] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)
    rect: QRectF = field(default_factory=QRectF)

    def socket(self, index, output):
        row = index + len(self.inputs) if output else index
        return QPointF(_WIDTH if output else 0, _HEADER + (row + .5) * _ROW)

    def description(self):
        lines = [self.name]
        for side, rows in (("Input", self.inputs), ("Output", self.outputs)):
            lines.extend(f"{side} {label} ({kind})" for label, kind, _ in rows)
        lines.extend(text for text, _ in self.notes)
        return "\n".join(lines)


def _layout(draft):
    data = draft.data
    cards = {}
    sources = {}
    for name, spec in data.get("inputs", {}).items():
        ref = f"inputs.{name}"
        cards[ref] = _Card(ref, name, True, outputs=[(spec["path"], spec["type"], BLUE)])
        sources[ref] = (ref, 0)
    for name, module in draft.modules.items():
        card = cards[name] = _Card(name, name)
        for key, port in module.outputs.items():
            sources[f"{name}.{key}"] = (name, len(card.outputs))
            card.outputs.append((key, port.type, ACCENT))

    parents = {name: set() for name in cards}
    edges = []
    for name, module in draft.modules.items():
        spec = data["nodes"][name]
        card = cards[name]
        for key, port in module.inputs.items():
            refs = spec.get("inputs", {}).get(key, [])
            if isinstance(refs, str):
                refs = [refs]
            for ref in refs:
                source, index = sources[ref]
                parents[name].add(source)
                edges.append((source, index, name, len(card.inputs)))
            label = key + (" []" if port.multiple else "")
            if not refs:
                label += " (optional)" if port.optional else " (unbound)"
            card.inputs.append((label, port.type, ACCENT if refs else MUTED if port.optional else AMBER))
        axes = dict.fromkeys(v["sweep"] for v in spec.get("settings", {}).values() if isinstance(v, dict))
        if axes:
            card.notes.append(("Sweep  " + ", ".join(axes), AMBER))
        results = []
        for section in ("artifacts", "metrics"):
            count = sum(ref.startswith(name + ".") for ref in data.get(section, {}).values())
            if count:
                results.append(f"{count} {section if count > 1 else section[:-1]}")
        if results:
            card.notes.append(("  ·  ".join(results), ACCENT))

    # Longest dependency depth, with files tucked beside their first consumer.
    depth = {}
    for name in TopologicalSorter(parents).static_order():
        depth[name] = max((depth[p] + 1 for p in parents[name]), default=0)
    consumers = {}
    for source, _, dest, _ in edges:
        if cards[source].file:
            consumers.setdefault(source, []).append(depth[dest])
    for name, layers in consumers.items():
        depth[name] = min(layers) - 1
    columns = {}
    for card in sorted(cards.values(), key=lambda c: (depth[c.name], c.file)):
        columns.setdefault(depth[card.name], []).append(card)
    for layer, column in columns.items():
        y = 0
        for card in column:
            rows = len(card.inputs) + len(card.outputs)
            height = _HEADER + rows * _ROW + (10 + 22 * len(card.notes) if card.notes else 0)
            card.rect = QRectF(layer * (_WIDTH + _GAP), y, _WIDTH, height)
            y += height + 32
        for card in column:
            card.rect.translate(0, -(y - 32) / 2)
    return {c.name: c for column in columns.values() for c in column}, edges


def _curve(start, end):
    path = QPainterPath(start)
    dx = QPointF((end.x() - start.x()) * .52, 0)
    path.cubicTo(start + dx, end - dx, end)
    return path


class WorkflowGraph(QWidget):
    """Select with a click or arrows, drag to pan, scroll to zoom, press 0 to fit."""

    nodeSelected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Workflow graph")
        self.setAccessibleDescription(self.__doc__)
        self.setMouseTracking(True)
        self._icons = {name: icon(name, color, 20) for name, color in (("file", BLUE), ("cache", ACCENT))}
        self._cards = {}
        self._edges = []
        self._bounds = QRectF()
        self._selected = self._hover = ""
        self._press = None
        self._scale = 1.
        self._center = QPointF()
        self._fitting = True

    def sizeHint(self):
        return QSize(860, 500)

    def set_draft(self, draft: WorkflowDraft):
        was_empty = not self._cards
        self._cards, edges = _layout(draft)
        self._hover = ""
        self.setToolTip("")
        self._bounds = QRectF()
        for card in self._cards.values():
            self._bounds |= card.rect
        self._edges = []
        for source, out_idx, dest, in_idx in edges:
            card = self._cards[source]
            target = self._cards[dest]
            start = card.rect.topLeft() + card.socket(out_idx, True)
            end = target.rect.topLeft() + target.socket(in_idx, False)
            tip = end - QPointF(7, 0)
            base = tip - QPointF(8, 0)
            if end.x() - start.x() > _GAP:
                # Reserve a lane below intervening columns for a long dependency.
                y = self._bounds.bottom() + 24
                path = _curve(start, QPointF(start.x() + _GAP * .8, y))
                corner = QPointF(end.x() - _GAP * .8, y)
                path.lineTo(corner)
                path.connectPath(_curve(corner, base))
                self._bounds.setBottom(y)
            else:
                path = _curve(start, base)
            self._edges.append((source, dest, path, tip))
        if self._fitting or was_empty:
            self.fit_graph()
        self._mark(self._selected)

    def select(self, name: str):
        self._mark(name)
        card = self._cards.get(name)
        if card and not self._view().contains(card.rect):
            self._center = card.rect.center()

    def _mark(self, name):
        self._selected = name if name in self._cards else ""
        card = self._cards.get(name)
        self.setAccessibleName("Workflow graph" + (", " + card.description() if card else ""))
        self.update()

    def _choose(self, name):
        self.select(name)
        self.nodeSelected.emit(name)

    def _view(self):
        size = QRectF(self.rect())
        size.setSize(size.size() / self._scale)
        size.moveCenter(self._center)
        return size

    def fit_graph(self):
        self._fitting = True
        self._center = self._bounds.center()
        self._scale = min(1.15, max(1, self.width()) / (self._bounds.width() + 48),
                          max(1, self.height()) / (self._bounds.height() + 48))
        self.update()

    def resizeEvent(self, event):
        if self._fitting:
            self.fit_graph()

    def _zoom(self, factor, anchor):
        self._fitting = False
        scale = max(min(.15, self._scale), min(3., self._scale * factor))
        self._center += (anchor - QRectF(self.rect()).center()) * (1 / self._scale - 1 / scale)
        self._scale = scale
        self.update()

    def zoom_in(self):
        self._zoom(1.2, QRectF(self.rect()).center())

    def zoom_out(self):
        self._zoom(1 / 1.2, QRectF(self.rect()).center())

    def wheelEvent(self, event):
        self._zoom(1.2 ** (event.angleDelta().y() / 120), event.position())
        event.accept()

    def _hit(self, pos):
        point = self._view().topLeft() + pos / self._scale
        return next((name for name, card in self._cards.items()
                     if card.rect.adjusted(-5, 0, 5, 0).contains(point)), "")

    def mousePressEvent(self, event):
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self._press = event.position()
            self._origin = self._center
            self._drag = False
            QToolTip.hideText()

    def mouseMoveEvent(self, event):
        if self._press is not None:
            delta = event.position() - self._press
            if self._drag or delta.manhattanLength() >= QApplication.startDragDistance():
                self._drag = True
                self._fitting = False
                self._center = self._origin - delta / self._scale
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
        else:
            name = self._hit(event.position())
            if name == self._hover and self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
                return
            self._hover = name
            card = self._cards.get(name)
            self.setToolTip("<pre>" + escape(card.description()) + "</pre>" if card else "")
            self.setCursor(Qt.CursorShape.PointingHandCursor if card else Qt.CursorShape.OpenHandCursor)
            self.update()

    def mouseReleaseEvent(self, event):
        if self._press is not None:
            self._press = None
            self.unsetCursor()
            if not self._drag and event.button() == Qt.MouseButton.LeftButton:
                self._choose(self._hit(event.position()))

    def leaveEvent(self, event):
        self._hover = ""
        self.setToolTip("")
        self.unsetCursor()
        self.update()

    def keyPressEvent(self, event):
        key = event.key()
        keys = Qt.Key
        if key in (keys.Key_Plus, keys.Key_Equal):
            self.zoom_in()
        elif key == keys.Key_Minus:
            self.zoom_out()
        elif key == keys.Key_0:
            self.fit_graph()
        elif key == keys.Key_Escape:
            self._choose("")
        elif self._cards and key in (keys.Key_Left, keys.Key_Right, keys.Key_Up, keys.Key_Down,
                                     keys.Key_Home, keys.Key_End):
            names = list(self._cards)
            if key in (keys.Key_Home, keys.Key_End) or not self._selected:
                self._choose(names[-1 if key == keys.Key_End else 0])
            else:
                step = 1 if key in (keys.Key_Right, keys.Key_Down) else -1
                index = names.index(self._selected)
                target = names[(index + step) % len(names)]
                if key in (keys.Key_Left, keys.Key_Right):
                    here = self._cards[self._selected].rect.center()
                    candidates = [c for c in self._cards.values() if (c.rect.center().x() - here.x()) * step > 0]
                    if candidates:
                        target = min(candidates, key=lambda c: (abs(c.rect.center().x() - here.x()),
                                                               abs(c.rect.center().y() - here.y()))).name
                self._choose(target)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor(PAPER))
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.hasFocus():
                p.setPen(QColor("#407368"))
                p.drawRect(self.rect().adjusted(0, 0, -1, -1))
            if not self._cards:
                p.setPen(QColor(MUTED))
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Add a file or module to start a workflow")
                return
            p.scale(self._scale, self._scale)
            view = self._view()
            p.translate(-view.topLeft())
            step = 24
            while step * self._scale < 14:
                step *= 2
            p.setPen(QPen(QColor("#283136"), 1.5 / self._scale))
            p.drawPoints([QPointF(x, y)
                          for x in range(int(view.left() // step) * step, int(view.right()) + 1, step)
                          for y in range(int(view.top() // step) * step, int(view.bottom()) + 1, step)])
            for source, dest, path, tip in self._edges:
                active = self._selected in (source, dest)
                color = QColor(ACCENT if active else "#7c949f")
                p.setPen(QPen(color, 2.5 if active else 2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(path)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawPolygon(QPolygonF([tip, tip - QPointF(9, 5), tip - QPointF(9, -5)]))
            for card in self._cards.values():
                if view.intersects(card.rect.adjusted(-6, -6, 6, 6)):
                    self._paint_card(p, card)

    def _paint_card(self, p, card):
        p.save()
        p.translate(card.rect.topLeft())
        box = QRectF(0, 0, _WIDTH, card.rect.height())
        selected = card.name == self._selected
        border = ACCENT if selected else MUTED if card.name == self._hover else "#3a484f"
        p.setPen(QPen(QColor(border), 2 if selected else 1))
        p.setBrush(QColor(RAISED if selected else PANEL))
        p.drawRoundedRect(box, 10, 10)

        def text(value, x, y, width, size, color, bold=False, right=False):
            font = QFont(self.font())
            font.setPixelSize(size)
            font.setBold(bold)
            p.setFont(font)
            p.setPen(QColor(color))
            align = Qt.AlignmentFlag.AlignRight if right else Qt.AlignmentFlag.AlignLeft
            label = QFontMetricsF(font).elidedText(value, Qt.TextElideMode.ElideRight, width)
            p.drawText(QRectF(x, y - 11, width, 22), align | Qt.AlignmentFlag.AlignVCenter, label)

        self._icons["file" if card.file else "cache"].paint(p, 12, 13, 20, 20)
        text(card.title, 40, 23, _WIDTH - 116, 16, INK, True)
        text("FILE" if card.file else "MODULE", _WIDTH - 72, 23, 58, 11, BLUE if card.file else ACCENT, True, True)
        y = _HEADER
        p.setPen(QColor(LINE))
        p.drawLine(1, y, _WIDTH - 1, y)
        for output, rows in ((False, card.inputs), (True, card.outputs)):
            for index, (label, kind, color) in enumerate(rows):
                text(label, 16, y + 15, _WIDTH - 32, 14, AMBER if color == AMBER else INK, right=output)
                text(kind, 16, y + 33, _WIDTH - 32, 12, MUTED, right=output)
                p.setBrush(QColor(color))
                p.setPen(QPen(QColor(PAPER), 1.5))
                p.drawEllipse(card.socket(index, output), 5, 5)
                y += _ROW
        if card.notes:
            p.setPen(QColor(LINE))
            p.drawLine(13, y, _WIDTH - 13, y)
            for note, color in card.notes:
                text(note, 16, y + 16, _WIDTH - 32, 13, color)
                y += 22
        p.restore()
