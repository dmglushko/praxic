"""Interactive Studio canvas for figures rendered in memory by praxic.figures."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget


class FigureView(QWidget):
    """Navigate markers in table order, reporting the corresponding branch indices."""

    branchSelected = Signal(int)
    branchActivated = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._points: list[dict] = []
        self._selected: int | None = None
        self.clear()

    def sizeHint(self):
        return QSize(800, 480)

    def clear(self) -> None:
        self._renderer = QSvgRenderer()
        self._axes = {}
        self._series = []
        self._points = []
        self._selected = None
        self.setAccessibleName("Scientific figure")
        self.setAccessibleDescription("No figure displayed.")
        self.update()

    def set_figure(self, svg: bytes, provenance: dict) -> None:
        """Accept only the trusted SVG bytes and matching provenance from our renderer."""
        self.clear()
        if not self._renderer.load(QByteArray(svg)):
            return
        figure = provenance["figure"]
        self._width, self._height = figure["width"], figure["height"]
        self._axes = figure["axes"]
        self._series = figure["series"]
        self._points = provenance["points"]
        self.setAccessibleName(figure["title"])
        self._describe()

    @property
    def current_branch(self) -> int | None:
        return None if self._selected is None else self._points[self._selected]["branch"]

    def select_branch(self, index: int) -> None:
        """Select silently, clearing the highlight if the branch is absent."""
        self._select(next((i for i, p in enumerate(self._points) if p["branch"] == index), None))

    def _select(self, row: int | None, *, notify: bool = False) -> None:
        if row == self._selected:
            return
        self._selected = row
        self._describe()
        self.update()
        if notify and row is not None:
            self.branchSelected.emit(self._points[row]["branch"])

    def _describe(self) -> None:
        description = f"{len(self._points)} points."
        if self._selected is not None:
            point = self._points[self._selected]
            series = self._series[point["series"]]["label"]
            values = ", ".join(
                f"{self._axes[k]['label']} {point[k]['text']} {self._axes[k]['unit'] or ''}".rstrip()
                for k in ("x", "y")
            )
            description += f" Branch {point['branch']}, {series}, {values}."
        self.setAccessibleDescription(
            description + " Use Left, Right, Home or End to select a point and Enter to activate it."
            " Click again to cycle through overlapping points."
        )

    def _bounds(self) -> QRectF:
        # Keep painting and hit testing in the same logical (device-independent) pixels.
        scale = min(self.width() / self._width, self.height() / self._height)
        bounds = QRectF(0, 0, self._width * scale, self._height * scale)
        bounds.moveCenter(QRectF(self.rect()).center())
        return bounds

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#0d1117"))
        if not self._renderer.isValid():
            return
        bounds = self._bounds()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._renderer.render(painter, bounds)
        if self._selected is not None:
            scale = bounds.width() / self._width
            pos = self._points[self._selected]["position"]
            center = bounds.topLeft() + QPointF(pos["x"], pos["y"]) * scale
            radius = max(8, 6 * scale + 3)
            for color, width in (("#0d1117", 5), ("#f0f6fc", 2)):
                painter.setPen(QPen(QColor(color), width))
                painter.drawEllipse(center, radius, radius)
        if self.hasFocus():
            painter.setPen(QColor("#58a6ff"))
            painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def _hit(self, click: QPointF) -> list[int]:
        if not self._points:
            return []
        bounds = self._bounds()
        if not bounds.contains(click) or bounds.isEmpty():
            return []
        scale = bounds.width() / self._width
        target = (click - bounds.topLeft()) / scale
        nearest = (max(10, 6 * scale) / scale) ** 2
        hits = []
        for i, point in enumerate(self._points):
            pos = point["position"]
            distance = (pos["x"] - target.x()) ** 2 + (pos["y"] - target.y()) ** 2
            if distance < nearest:
                nearest = distance
                hits = [i]
            elif distance == nearest:
                hits.append(i)
        return hits

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and (hits := self._hit(event.position())):
            row = hits[0]
            if self._selected in hits:
                row = hits[(hits.index(self._selected) + 1) % len(hits)]
            self._select(row, notify=True)
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and (hits := self._hit(event.position())):
            # The preceding press has already chosen a member of an overlapping group.
            if self._selected not in hits:
                self._select(hits[0], notify=True)
            if self.current_branch is not None:
                self.branchActivated.emit(self.current_branch)
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        last = len(self._points) - 1
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.current_branch is not None:
            self.branchActivated.emit(self.current_branch)
            return
        if self._points and key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Home, Qt.Key.Key_End):
            row = self._selected
            if key == Qt.Key.Key_Home:
                row = 0
            elif key == Qt.Key.Key_End:
                row = last
            elif key == Qt.Key.Key_Left:
                row = last if row is None else max(0, row - 1)
            else:
                row = 0 if row is None else min(last, row + 1)
            self._select(row, notify=True)
            return
        super().keyPressEvent(event)
