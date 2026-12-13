"""Resource reservations and bounded readers for a queue's local files."""

from __future__ import annotations

import os
import time
import re

from PySide6.QtCore import QAbstractTableModel, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHeaderView, QLineEdit, QPlainTextEdit, QSizePolicy,
    QTableWidget, QTableWidgetItem, QWidget,
)

from ._evidence import load_json
from ._studio_style import ACCENT, AMBER, BLUE, ERROR, INK, LINE, MUTED
from ._studio_task import perform
from ._studio_widgets import button, layout, symbol, text
from .queue_resources import pool_path, pool_status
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
        return parse_status(source.read())


def parse_status(raw):
    status = load_json(raw)
    if (not isinstance(status, dict) or type(status.get("version")) is not int or status["version"] != 1
            or not isinstance(status.get("state"), str) or status["state"] not in LIVE | DONE
            or not isinstance(status.get("jobs"), list) or not status["jobs"]):
        raise ValueError("Expected a version 1 queue status with jobs.")
    check_rows(status["jobs"])
    if "resource_pool" in status:
        path = status["resource_pool"]
        if not isinstance(path, str) or not os.path.isabs(path) or str(pool_path(path)) != path:
            raise ValueError("Invalid resource pool path in queue status.")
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


class PoolForm(Form):
    """Show current leases. An imported queue status cannot open a path on its own."""

    def __init__(self, owner, path, *, confirmed=False):
        super().__init__(owner, "Shared resource pool", "Close")
        self.resize(820, 492)
        self.cancel.hide()
        self.path = path
        address = QLineEdit(path)
        address.setAccessibleName("Resource pool directory")
        address.setReadOnly(True)
        address.setCursorPosition(0)
        self.body.addWidget(address)
        self.note = text("This path comes from a saved queue. Inspect it only if you trust the directory.",
                         "muted", wrap=True)
        self.body.addWidget(self.note)
        self.capacity = Capacity()
        self.body.addWidget(self.capacity)
        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName("Active reservations across queues")
        self.table.setHorizontalHeaderLabels(("Queue directory", "Job", "Attempt", "CPU IDs", "MiB", "GPU IDs"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setTextElideMode(Qt.TextElideMode.ElideLeft)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(39)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((136, 86, 97, 82, 102), 1):
            self.table.setColumnWidth(column, width)
        self.body.addWidget(self.table, 1)
        self.free = text("", "caption", wrap=True)
        self.body.addWidget(self.free)
        self.read = button("Inspect pool", action=self.refresh)
        self.read.setAutoDefault(False)
        self.actions.insertWidget(0, self.read)
        self.timer = QTimer(self)
        self.timer.setInterval(1400)
        self.timer.timeout.connect(self.refresh)
        self.finished.connect(self.timer.stop)
        self.previous = None
        self.capacity.hide()
        self.table.hide()
        self.free.hide()
        if confirmed:
            self.refresh()
        else:
            self.resize(660, 0)

    def refresh(self):
        self.timer.stop()
        try:
            snapshot = perform(self, "Reading active reservations…", lambda: pool_status(self.path))
        except ERRORS as exc:
            self.problem.setText(f"Could not inspect the pool. {exc}")
            self.problem.show()
            self.previous = None
            self.capacity.hide()
            self.table.hide()
            self.free.hide()
            self.note.setText("No current reservations available.")
            return
        self.problem.hide()
        self.read.setText("Refresh")
        self.timer.start()
        if snapshot == self.previous:
            return
        if self.previous is None:
            self.resize(820, 492)
            self.table.show()
            self.capacity.show()
            self.free.show()
        self.previous = snapshot
        capacity, free, rows = snapshot["capacity"], snapshot["available"], snapshot["allocations"]
        self.capacity.update_usage(
            {**capacity, "cores": len(capacity["cpu_ids"])},
            [dict(state="running", cores=len(r["cpu_ids"]), gpus=len(r["gpu_ids"]), memory_mb=r["memory_mb"])
             for r in rows],
        )
        self.note.setText("Reserved across all participating queues. Updates automatically." if rows else
                          "No active reservations. Updates automatically.")
        self.free.setText(f"Available    {len(free['cpu_ids'])} CPU cores    ·    {free['memory_mb']:,} MiB"
                          f"    ·    {len(free['gpu_ids'])} GPUs")
        self.table.setRowCount(len(rows))
        base = os.path.commonpath([os.path.dirname(row["out"]) for row in rows]) if rows else "/"
        for index, row in enumerate(rows):
            label = os.path.relpath(row["out"], base)
            cells = (label, row["id"], str(row["attempt"]), ", ".join(map(str, row["cpu_ids"])),
                     f"{row['memory_mb']:,}", ", ".join(row["gpu_ids"]) or "None")
            for column, value in enumerate(cells):
                cell = QTableWidgetItem(value)
                cell.setToolTip(row["out"] if column == 0 else value)
                if column == 0 and row["out"] == str(self.owner.directory):
                    cell.setForeground(QColor(ACCENT))
                self.table.setItem(index, column, cell)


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
