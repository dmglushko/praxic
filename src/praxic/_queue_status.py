"""Resource reservations and bounded readers for a queue's local files."""

from __future__ import annotations

import os
import time
import re

from PySide6.QtCore import QAbstractTableModel, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QPlainTextEdit, QSizePolicy, QWidget

from ._evidence import load_json
from ._studio_style import ACCENT, AMBER, BLUE, ERROR, INK, LINE, MUTED
from ._studio_widgets import layout, symbol, text
from ._workflow_forms import ERRORS, Form, choice
from ._files import directory as _directory, read_file as _read

LIVE = {"running", "paused", "cancelling"}
DONE = {"succeeded", "failed", "cancelled", "interrupted"}
STATES = LIVE | DONE | {"planned", "pending", "blocked"}
COLORS = {"running": BLUE, "succeeded": ACCENT, "failed": ERROR, "cancelled": ERROR, "cancelling": AMBER,
          "paused": AMBER, "interrupted": ERROR, "blocked": AMBER, "reused": ACCENT}


def _integer(n):
    return type(n) is int and n >= 0


def check_rows(jobs):
    """Reject malformed values before handing them to the item view."""
    seen = set()
    for item in jobs:
        if not isinstance(item, dict):
            raise ValueError("Invalid job in queue.")
        name = item.get("id")
        if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w.-]*", name) or name in seen:
            raise ValueError("Each job needs a valid and unique ID.")
        seen.add(name)
        if (("script" in item) == ("workflow" in item)
                or not isinstance(item.get("script", item.get("workflow")), str)
                or any(not isinstance(item.get(k, []), list)
                       or not all(isinstance(v, str) for v in item[k]) for k in ("inputs", "depends_on") if k in item)
                or any(not isinstance(item.get(k, []), list) or not all(isinstance(v, (str, int)) for v in item[k])
                       for k in ("cpu_ids", "gpu_ids") if k in item)
                or not isinstance(item.get("state", "planned"), str) or item.get("state", "planned") not in STATES
                or not isinstance(item.get("reason", ""), str)
                or not all(_integer(item.get(k, 0)) for k in ("cores", "memory_mb", "gpus", "attempts", "retries"))):
            raise ValueError(f"Malformed job {name!r}.")


def read_status(directory):
    with _directory(directory) as root, _read(root, "status.json") as source:
        status = load_json(source.read())
    if (not isinstance(status, dict) or type(status.get("version")) is not int or status["version"] != 1
            or not isinstance(status.get("state"), str) or status["state"] not in LIVE | DONE
            or not isinstance(status.get("jobs"), list) or not status["jobs"]):
        raise ValueError("Expected a version 1 queue status with jobs.")
    check_rows(status["jobs"])
    limits = status.get("limits")
    events = status.get("events", [])
    if not isinstance(events, list) or not all(
        isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("reason"), str)
        and isinstance(e.get("state"), str) and type(e.get("time")) in (float, int)
        and 0 <= e["time"] <= 253402300799 for e in events
    ):
        raise ValueError("Invalid queue event history.")
    if (not isinstance(limits, dict) or not all(_integer(limits.get(k)) for k in ("cores", "memory_mb"))
            or not isinstance(limits.get("gpu_ids"), list)):
        raise ValueError("Invalid queue allocation.")
    return status


def _attempt(job):
    return f"jobs/{job['id']}/{job['attempts']}"


def report_dir(directory, job):
    if not job.get("attempts"):
        return None
    path = _attempt(job) + "/run"
    try:
        # Never use the absolute path recorded by another machine.
        with _directory(directory) as root, _read(root, path + "/report.json"):
            return directory / path
    except (OSError, ValueError):
        return None


def _tail(directory, job, channel, limit=65536):
    if channel not in ("stdout", "stderr") or not job.get("attempts"):
        raise ValueError("No current attempt.")
    name = _attempt(job) + "/" + channel + ".log"
    with _directory(directory) as root, _read(root, name) as source:
        size = os.fstat(source.fileno()).st_size
        source.seek(max(0, size - limit))
        raw = source.read(limit)
    prefix = "Showing the last 64 KiB.\n" if size > limit else ""
    return prefix + raw.decode("utf-8", "replace")


class LogForm(Form):
    def __init__(self, owner, job):
        super().__init__(owner, f"{job['id']}    /    Attempt {job['attempts']}", "Close")
        self.cancel.hide()
        self.resize(820, 520)
        self.directory, self.job = owner.directory, job
        self.stream = choice([("Standard output", "stdout"), ("Standard error", "stderr")],
                             "stderr" if job.get("state") == "failed" else "stdout")
        self.stream.setAccessibleName("Log stream")
        self.body.addWidget(self.stream)
        self.viewer = QPlainTextEdit()
        self.viewer.setReadOnly(True)
        self.viewer.setObjectName("code")
        self.viewer.setAccessibleName("Latest attempt log")
        self.body.addWidget(self.viewer, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(650)
        self.timer.timeout.connect(self.refresh)
        self.finished.connect(self.timer.stop)
        self.stream.currentIndexChanged.connect(self.refresh)
        self.refresh()
        self.timer.start()

    def refresh(self):
        try:
            content = _tail(self.directory, self.job, self.stream.currentData()) or "No output yet."
        except ERRORS as exc:
            content = f"Log unavailable. {exc}"
        if self.viewer.toPlainText() != content:
            self.viewer.setPlainText(content)
            bar = self.viewer.verticalScrollBar()
            bar.setValue(bar.maximum())

    def commit(self):
        pass


class _Track(QWidget):
    def __init__(self, color):
        super().__init__()
        self.setFixedHeight(6)
        self.color = QColor(color)
        self.fraction = 0

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QPen(Qt.PenStyle.NoPen))
            p.setBrush(QColor(LINE))
            p.drawRoundedRect(self.rect(), 3, 3)
            if self.fraction:
                p.setBrush(self.color)
                p.drawRoundedRect(0, 0, max(2, round(self.width() * self.fraction)), self.height(), 3, 3)


class Capacity(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("panel")
        self.controls = {}
        row = layout(self, horizontal=True, gap=26, margins=(19, 14, 19, 16))
        for key, title, image, color in (("cores", "CPU cores", "machine", ACCENT),
                                         ("memory_mb", "Memory", "memory", BLUE),
                                         ("gpus", "GPUs", "gpu", AMBER)):
            cell = layout(gap=10)
            bar = layout(horizontal=True, gap=8)
            bar.addWidget(symbol(image, color, 17))
            bar.addWidget(text(title, "muted"))
            bar.addStretch()
            value = text("", "label")
            bar.addWidget(value)
            cell.addLayout(bar)
            track = _Track(color)
            cell.addWidget(track)
            self.controls[key] = (value, track)
            row.addLayout(cell, 1)
        self.setToolTip("Reserved for active jobs. Actual memory and CPU usage may differ.")

    def update_usage(self, limits, jobs):
        for key, (label, track) in self.controls.items():
            total = len(limits["gpu_ids"]) if key == "gpus" else limits[key]
            used = sum(j.get(key, 0) for j in jobs if j.get("state") == "running")
            suffix = " MiB" if key == "memory_mb" else ""
            label.setText(f"{used:,} / {total:,}{suffix}" if total or used else "Off")
            track.fraction = min(1.0, used / total) if total else 0
            track.update()


class JobList(QAbstractTableModel):
    headers = ("Job", "State", "Cores", "MiB", "GPUs", "Attempts")

    def __init__(self, parent):
        super().__init__(parent)
        self.jobs = []

    def update_jobs(self, jobs):
        self.beginResetModel()
        self.jobs = jobs
        self.endResetModel()

    def rowCount(self, parent=None):
        return len(self.jobs)

    def columnCount(self, parent=None):
        return len(self.headers)

    def headerData(self, section, orientation, role):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return self.headers[section]

    def data(self, index, role):
        if not index.isValid():
            return None
        job, col = self.jobs[index.row()], index.column()
        state = job.get("state", "planned")
        if job.get("reason") == "reused previous success":
            state = "reused"
        if role == Qt.ItemDataRole.DisplayRole:
            return (job["id"], state.capitalize(), job.get("cores", 1), f'{job.get("memory_mb", 0):,}',
                    job.get("gpus", 0), job.get("attempts", 0))[col]
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor(COLORS.get(state, MUTED) if col == 1 else INK if col == 0 else MUTED)
        if role == Qt.ItemDataRole.FontRole and col == 0:
            font = QFont(QApplication.font())
            font.setWeight(QFont.Weight.DemiBold)
            return font
        if role == Qt.ItemDataRole.TextAlignmentRole and col > 1:
            return Qt.AlignmentFlag.AlignCenter
        return None


def state_detail(job):
    reason = job.get("reason", "")
    if reason.startswith("started pid "):
        return "Started local process"
    if reason == "exit 0":
        return "Completed successfully"
    return reason


class History(QWidget):
    """Show the most recent changes without replacing the selected job."""

    def __init__(self):
        super().__init__()
        column = layout(self, gap=6)
        column.addWidget(text("Recent events", "label"))
        self.rows = []
        for _ in range(3):
            block = QWidget()
            row = layout(block, horizontal=True, gap=14)
            clock = text("", "mono")
            name = text("", "label")
            detail = text("", "caption")
            for control in (name, detail):
                control.setMinimumWidth(0)
                control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            row.addWidget(clock)
            row.addWidget(name, 2)
            row.addWidget(detail, 5)
            self.rows.append((block, clock, name, detail))
            column.addWidget(block)

    def update_events(self, events):
        for i, (row, clock, name, detail) in enumerate(self.rows):
            row.setVisible(i < len(events))
            if i < len(events):
                event = events[-i - 1]
                clock.setText(time.strftime("%H:%M:%S", time.localtime(event["time"])))
                name.setText(event["id"])
                detail.setText(event["state"].capitalize() + "  ·  " + state_detail(event))
                detail.setToolTip(detail.text())
        self.setVisible(bool(events))
