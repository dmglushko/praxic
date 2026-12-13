"""Small reusable controls for the optional PySide6 desktop."""

from __future__ import annotations

import json

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListView, QPushButton, QSizePolicy,
    QToolButton, QVBoxLayout, QWidget,
)

from ._studio_style import ACCENT, MUTED, icon
from .config import FIELDS, PROFILES, parse_setting
from .presets import preset_catalog

TITLES = {
    "profile": {key: title for key, (title, _, _) in PROFILES.items()},
    "preset": {key: doc["title"] for key, doc in preset_catalog().items()},
    "cache.mode": {"use": "Read and write", "refresh": "Run and replace", "off": "Bypass cache",
                   "read_only": "Read only"},
    "cache.bundle": {"link": "Link final outputs", "outputs": "Keep final outputs", "stages": "Keep all stages"},
    "machine.lock_mode": {"flock": "Local file locks", "lockfile": "Shared lock file", "none": "No locking"},
}
HELP = {
    "preset": "Sets the starting measurements for a new study.",
    "execution.cores": "Shared by branches and their stage processes.",
    "execution.lazy": "Schedule independent steps within each branch together.",
    "execution.repeats": "How often to measure each newly executed stage.",
    "execution.warmup": "Unmeasured steps before the first timed repetition.",
    "execution.max_branches": "A capped report counts as partial evidence.",
    "execution.continue_on_error": "Keep results from other branches if a step fails.",
    "launch.max_new_stage_executions": "Zero permits cached requests only. Repeats count together.",
    "launch.timeout_s": "Stop a trusted script after this many seconds.",
    "cache.mode": "Stage-specific policies can override this default.",
    "cache.verify_hashes": "Check the contents of cached files before reuse.",
    "cache.bundle": "Keep files with the run if the cache is later cleared.",
    "resident.cpu_mb": "Bytes held by a configured session in host memory.",
    "resident.gpu_mb": "Per-device budget for live values. No automatic transfers.",
    "resident.max_cached": "Zero releases unpinned results after their last use.",
    "replay.cores": "CPU affinity and local budget inside a replay.",
    "replay.timeout_s": "Includes starting the isolated environment.",
    "replay.memory_mb": "Include thread stacks and library mappings.",
    "replay.scratch_mb": "Limits the temporary filesystem and each file.",
    "slurm.workers": "Maximum number of workers in the array.",
    "slurm.cpus": "Cores requested for each worker task.",
    "slurm.gpus": "Zero requests a CPU-only worker.",
    "slurm.mem": "Use a Slurm size such as 8G or 512M.",
    "slurm.time": "Use hours, minutes and seconds, for example 02:00:00.",
    "machine.max_cores": "Upper bound for local runs, queues and isolated replays.",
    "machine.memory_mb": "Admission limit for queues and configured resident sessions.",
    "machine.gpu_ids": "Comma-separated visible IDs. Use [] to disable GPUs.",
    "machine.resource_pool": "Use a dedicated local directory to share CPU, memory and GPU reservations across queues.",
    "machine.gpu_memory_mb": "Upper bound per GPU in configured resident sessions.",
    "machine.cache_dir": "Absolute path. Defaults to .praxic_cache in the working directory.",
    "machine.cache_max_gb": "Evict least recently used objects as space runs out.",
    "machine.lock_mode": "Existing caches keep their original locking method.",
    "machine.slurm_cache_dir": "Absolute path shared by all workers.",
    "machine.partition": "Scheduler partition for generated launch scripts.",
    "machine.account": "Scheduler account for generated launch scripts.",
}
PLACEHOLDERS = {
    "execution.max_branches": "All branches", "launch.max_new_stage_executions": "No limit",
    "launch.timeout_s": "No limit", "cache.mode": "Stage default", "cache.bundle": "Link final outputs",
    "machine.lock_mode": "Automatic", "machine.cache_dir": ".praxic_cache",
    "machine.max_cores": "Available cores", "machine.memory_mb": "Available memory",
    "machine.gpu_ids": "From allocation", "machine.gpu_memory_mb": "No limit",
    "machine.resource_pool": "Independent queues",
    "machine.cache_max_gb": "No limit", "slurm.mem": "e.g. 8G", "slurm.time": "e.g. 02:00:00",
}


def display(key: str, value) -> str:
    if value is None:
        return PLACEHOLDERS.get(key, "No limit" if key.startswith("resident.") else
                                "Not set" if key.startswith(("machine.", "slurm.")) else "Script default")
    if type(value) is bool:
        return "On" if value else "Off"
    if isinstance(value, list):
        return ", ".join(value) or "[]"
    return TITLES.get(key, {}).get(value, str(value))


def text(value: str, role="body", *, wrap=False) -> QLabel:
    label = QLabel()
    label.setObjectName(role)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(value)
    label.setWordWrap(wrap)
    return label


def symbol(name: str, color=MUTED, size=18) -> QLabel:
    label = text("")
    label.setFixedSize(size, size)
    label.setPixmap(icon(name, color, size).pixmap(QSize(size, size)))
    return label


def button(title: str, *, image=None, role="action", action=None) -> QPushButton:
    btn = QPushButton(title)
    btn.setObjectName(role)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setAccessibleName(title.strip())
    if image:
        btn.setIcon(icon(image, ACCENT if role == "link" else MUTED, 16))
        btn.setIconSize(QSize(16, 16))
    if action:
        btn.clicked.connect(action)
    return btn


def layout(parent=None, *, horizontal=False, margins=(0, 0, 0, 0), gap=0):
    box = (QHBoxLayout if horizontal else QVBoxLayout)(parent)
    box.setContentsMargins(*margins)
    box.setSpacing(gap)
    return box


def divider(vertical=False) -> QFrame:
    line = QFrame()
    line.setObjectName("divider")
    if vertical:
        line.setFixedWidth(1)
    else:
        line.setFixedHeight(1)
    return line


def panel(*, horizontal=False, margins=(20, 2, 20, 2), gap=0):
    frame = QFrame()
    frame.setObjectName("panel")
    return frame, layout(frame, horizontal=horizontal, margins=margins, gap=gap)


class Picker(QComboBox):
    def __init__(self):
        super().__init__()
        self.setObjectName("picker")
        self.setView(QListView())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            icon("drop", size=16).paint(painter, self.width() - 26, (self.height() - 16) // 2, 16, 16)

    def wheelEvent(self, event):
        # Scrolling a long preferences page must not change its values.
        event.ignore()


class FieldRow(QWidget):
    changed = Signal(str, object)
    invalid = Signal(str, str)

    def __init__(self, key: str):
        super().__init__()
        self.key = key
        field = FIELDS[key]
        self.setObjectName("row_" + key)
        row = layout(self, horizontal=True, margins=(0, 13, 0, 13), gap=12)
        labels = layout(gap=4)
        title = text(field.title, "label", wrap=True)
        self.hint = text(HELP.get(key, ""), "caption", wrap=True)
        labels.addWidget(title)
        labels.addWidget(self.hint)
        row.addLayout(labels, 5)
        entry = layout(horizontal=True, gap=7)
        if field.kind in ("choice", "bool"):
            self.control = Picker()
            self.control.addItem("Inherit", None)
            for value in (True, False) if field.kind == "bool" else field.choices:
                self.control.addItem(display(key, value), value)
            self.control.currentIndexChanged.connect(self._selection)
        else:
            self.control = QLineEdit()
            self.control.setClearButtonEnabled(True)
            self.control.textEdited.connect(self._typed)
        title.setBuddy(self.control)
        self.control.setAccessibleName(field.title)
        self.control.setProperty("field", key)
        self.control.setMinimumWidth(136)
        self.control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        entry.addWidget(self.control, 1)
        if field.unit:
            entry.addWidget(text(field.unit, "caption"))
        self.reset = QToolButton()
        self.reset.setObjectName("quiet")
        self.reset.setIcon(icon("reset", size=16))
        self.reset.setFixedSize(28, 32)
        self.reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset.setToolTip("Remove this override")
        self.reset.setAccessibleName(f"Reset {field.title}")
        self.reset.clicked.connect(lambda: self.changed.emit(key, None))
        entry.addWidget(self.reset)
        row.addLayout(entry, 3)

    def _selection(self, index):
        self.changed.emit(self.key, self.control.itemData(index))

    def _typed(self, raw):
        raw = raw.strip()
        try:
            if self.key == "machine.gpu_ids" and raw and not raw.startswith("["):
                raw = json.dumps([v.strip() for v in raw.split(",")])
            value = parse_setting(self.key, raw) if raw else None
        except ValueError as exc:
            self.invalid.emit(self.key, str(exc))
            return
        self.changed.emit(self.key, value)

    def refresh(self, local, inherited, settings, *, invalid=False, typing=False):
        key = self.key
        effective = settings.get(key)
        source = settings.sources[key]
        inherited_text = display(key, inherited)
        self.reset.setEnabled(local is not None or invalid)
        self.reset.setIcon(icon("reset", MUTED if self.reset.isEnabled() else "#48555d", 16))
        with QSignalBlocker(self.control):
            if isinstance(self.control, Picker):
                self.control.setItemText(0, "Inherit" if local is not None else inherited_text)
                self.control.setItemData(0, f"Inherit {inherited_text}", Qt.ItemDataRole.ToolTipRole)
                self.control.setCurrentIndex(0 if local is None else self.control.findData(local))
            else:
                self.control.setPlaceholderText(inherited_text)
                if not typing and not invalid:
                    self.control.setText(display(key, local) if local is not None else "")
                if self.control.property("invalid") != invalid:
                    self.control.setProperty("invalid", invalid)
                    self.control.style().unpolish(self.control)
                    self.control.style().polish(self.control)
        hint = PROFILES[effective][1] if key == "profile" else HELP[key]
        if key in settings.limits and settings.limits[key]["requested"] is not None:
            hint = f"Limited to {effective} by {settings.limits[key]['limit']}."
        elif source == "environment":
            hint = f"The environment currently sets this to {display(key, effective)}."
        self.hint.setText(hint)
        self.control.setAccessibleDescription(hint)
        self.control.setToolTip(f"{key}\nEffective value: {display(key, effective)}\nSource: {source}")
