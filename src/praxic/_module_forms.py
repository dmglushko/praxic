"""Dark declaration editors. Only the owner applies a proposed manifest."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QLineEdit, QPlainTextEdit, QScrollArea, QWidget,
)

from ._studio_widgets import button, layout, text
from ._workflow_forms import FD, ContractFields, Form, choice, compact, shape_text
from .modules import DIRECTIONS, RUNTIMES, Setting
from .resources import normalize_resources


def _line(value="", hint=""):
    field = QLineEdit()
    field.setMaxLength(2**31 - 1)
    field.setText(value)
    field.setPlaceholderText(hint)
    return field


def _area(value, hint="", height=78):
    field = QPlainTextEdit()
    field.setPlainText(value)
    field.initial = field.toPlainText()  # Qt normalizes paragraph separators and spaces.
    field.setPlaceholderText(hint)
    field.setTabChangesFocus(True)
    field.setFixedHeight(height)
    return field


def _optional(data, key, value, empty=""):
    if value == empty:
        data.pop(key, None)
    else:
        data[key] = value


def _update_text(data, key, control):
    if isinstance(control, QPlainTextEdit):
        value = control.toPlainText()
        if value == control.initial:
            return
    else:
        value = control.text()
    if value != (data.get(key) or ""):
        _optional(data, key, value)


def _item(value):
    # Quote exceptional strings so that each choice still occupies exactly one line.
    if isinstance(value, str) and (not value or value.startswith('"') or not value.isprintable()):
        return json.dumps(value)
    return compact(value)


def _unquote(value):
    if value.startswith('"'):
        return json.loads(value)
    return value


class _ModuleForm(Form):
    def __init__(self, owner, title, action="Apply"):
        super().__init__(owner, title, action)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        page = QWidget()
        page.setObjectName("page")
        box = self.layout()
        box.removeItem(self.body)
        page.setLayout(self.body)
        self.body.setContentsMargins(2, 2, 10, 2)
        self.scroll.setWidget(page)
        box.insertWidget(1, self.scroll, 1)

    def pair(self, *fields):
        row = layout(horizontal=True, gap=14)
        for title, control in fields:
            frame = self.field(title, control)
            row.addWidget(frame, 1)
        self.body.addLayout(row)

    def finish(self, first):
        self.body.addWidget(self.problem)
        self.body.addStretch()
        self.ensurePolished()
        height = self.screen().availableGeometry().height() - 70
        self.resize(556, min(height, self.body.sizeHint().height() + 125))
        first.setFocus()

    def apply(self):
        super().apply()
        if self.problem.isVisible():
            # A validator can echo a long, unbroken value. Keep the controls in view.
            message = re.sub(r"(\S{24})(?=\S)", r"\1" + "\u200b", self.problem.text())
            self.problem.setText(message)
            QTimer.singleShot(0, self, lambda: self.scroll.ensureVisible(0, self.problem.y(), 0, 60))


class IdentityForm(_ModuleForm):
    def __init__(self, owner):
        super().__init__(owner, "Module details")
        data = owner.draft.data
        self.name = _line(data["name"])
        self.version = _line(data["version"])
        self.pair(("Module name", self.name), ("Version", self.version))
        self.description = _area(data.get("description") or "")
        self.field("Description", self.description)
        self.category = _line(data.get("category") or "", "e.g. filter")
        self.runtime = choice([(k.capitalize(), k) for k in RUNTIMES], data.get("runtime", "python"))
        self.pair(("Category", self.category), ("Runtime", self.runtime))
        self.entry = _line(data["entry"])
        self.entry.setAccessibleName("Entry file")
        self.body.addWidget(text("Entry file", "label"))
        row = layout(horizontal=True, gap=8)
        row.addWidget(self.entry, 1)
        self.browse = button("Browse…", action=self.choose_file)
        self.browse.setAutoDefault(False)
        row.addWidget(self.browse)
        self.body.addLayout(row)
        self.body.addWidget(text("Choose a program inside the module folder.", "caption", wrap=True))
        self.finish(self.name)

    def choose_file(self):
        root = self.owner.draft.root
        path, _ = QFileDialog.getOpenFileName(self, "Choose entry file", str(root), "Files (*)", options=FD)
        if path:
            file = Path(path)
            self.entry.setText(str(file.relative_to(root) if file.is_relative_to(root) else file))

    def commit(self):
        data = deepcopy(self.owner.draft.data)
        data.update(name=self.name.text(), version=self.version.text(), entry=self.entry.text())
        _update_text(data, "category", self.category)
        _update_text(data, "description", self.description)
        if self.runtime.currentData() != data.get("runtime", "python"):
            data["runtime"] = self.runtime.currentData()
            if data["runtime"] != "python" and data.get("python_lock") == {}:
                del data["python_lock"]
        self.owner.apply_manifest(data)


class EntryForm(ContractFields, _ModuleForm):
    def __init__(self, owner, section, name=None):
        title = {"inputs": "input", "outputs": "output", "settings": "setting", "metrics": "metric"}[section]
        super().__init__(owner, ("Edit " if name else "Add ") + title, "Apply" if name else "Add")
        self.section, self.original = section, name
        raw = owner.draft.data[section][name] if name else {}
        spec = {"type": raw} if isinstance(raw, str) else raw
        self.name = _line(name or "")
        if section == "metrics":
            self.label = _line(spec.get("label", ""), "Use metric name")
            self.pair(("Metric name", self.name), ("Display label", self.label))
            self.unit = _line(spec.get("unit", ""))
            options = [("No preference", "")] + [(k.capitalize(), k) for k in DIRECTIONS]
            self.direction = choice(options, spec.get("direction") or "")
            self.pair(("Unit", self.unit), ("Better values", self.direction))
        elif section == "settings":
            self._setting_fields(spec)
        else:
            self._port_fields(spec)
        self.description = _area(spec.get("description", ""))
        self.field("Description", self.description)
        self.finish(self.name)

    def _port_fields(self, spec):
        kinds = ["file", "table/csv", "report/json"]
        self.kind = choice([(k, k) for k in kinds])
        self.kind.setEditable(True)
        self.kind.lineEdit().setMaxLength(2**31 - 1)
        self.kind.setEditText(spec.get("type", "file"))
        self.pair(("Name", self.name), ("File type", self.kind))
        if self.section == "inputs":
            row = layout(horizontal=True, gap=18)
            self.optional = QCheckBox("Optional input")
            self.multiple = QCheckBox("Allow multiple files")
            self.optional.setChecked(spec.get("optional", False))
            self.multiple.setChecked(spec.get("multiple", False))
            row.addWidget(self.optional)
            row.addWidget(self.multiple)
            self.body.addLayout(row)
        else:
            self.ext = _line(spec.get("ext", ""), ".csv")
            self.field("File extension", self.ext)
        self._contract_fields()
        for key, value in spec.get("contract", {}).items():
            self.properties[key].setText(shape_text(value) if key == "shape" else value)

    def _setting_fields(self, spec):
        self.kind = choice([("Integer", "int"), ("Decimal", "float"), ("Boolean", "bool"),
                            ("Text", "str")], spec.get("type", "int"))
        self.pair(("Name", self.name), ("Value type", self.kind))
        value = spec.get("default")
        mode = "required" if "default" not in spec else "omit" if value is None else "value"
        self.mode = choice([("Required", "required"), ("Optional, omit flag", "omit"),
                            ("Use a default", "value")], mode)
        self.default = _line("" if value is None else compact(value))
        self.boolean = choice([("False", False), ("True", True)], value is True)
        self.pair(("When unset", self.mode), ("Default value", self.default))
        self.default.parentWidget().layout().addWidget(self.boolean)
        self.boolean.setAccessibleName("Default value")
        self.minimum = _line(compact(spec["min"]) if spec.get("min") is not None else "")
        self.maximum = _line(compact(spec["max"]) if spec.get("max") is not None else "")
        self.pair(("Minimum", self.minimum), ("Maximum", self.maximum))
        self.choices = _area("\n".join(map(_item, spec.get("choices") or [])))
        self.field("Allowed values", self.choices, 'One per line. Leave blank for any value. Use "" for empty text.')
        self.kind.currentIndexChanged.connect(self._refresh)
        self.mode.currentIndexChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        numeric = self.kind.currentData() in ("int", "float")
        self.minimum.setEnabled(numeric)
        self.maximum.setEnabled(numeric)
        self.default.setVisible(self.kind.currentData() != "bool")
        self.boolean.setVisible(self.kind.currentData() == "bool")
        self.default.parentWidget().setEnabled(self.mode.currentData() == "value")

    def _setting(self, spec, name):
        kind = self.kind.currentData()
        setting = Setting(name, kind)
        changed = kind != spec.get("type")
        spec["type"] = kind
        for key, field in (("min", self.minimum), ("max", self.maximum)):
            value = field.text().strip() if kind in ("int", "float") else ""
            if value != (compact(spec[key]) if spec.get(key) is not None else ""):
                if not value:
                    spec.pop(key, None)
                else:
                    try:
                        spec[key] = int(value)
                    except ValueError:
                        spec[key] = Setting(key, "float").parse(value)
        raw = self.choices.toPlainText()
        if changed or raw != self.choices.initial:
            values = [setting.parse(_unquote(v) if kind == "str" else v) for v in raw.split("\n") if v]
            _optional(spec, "choices", values, [])
        mode = self.mode.currentData()
        if mode == "required":
            spec.pop("default", None)
        elif mode == "omit":
            spec["default"] = None
        elif kind == "bool":
            spec["default"] = self.boolean.currentData()
        elif changed or spec.get("default") is None or self.default.text() != compact(spec["default"]):
            spec["default"] = setting.parse(self.default.text())

    def commit(self):
        data = deepcopy(self.owner.draft.data)
        entries = data.setdefault(self.section, {})
        name = self.name.text()
        if name != self.original and name in entries:
            raise ValueError(f"{name!r} already exists. Choose another name.")
        raw = entries.get(self.original, {})
        spec = {"type": raw} if isinstance(raw, str) else raw
        _update_text(spec, "description", self.description)
        if self.section == "settings":
            self._setting(spec, name)
        elif self.section == "metrics":
            _update_text(spec, "label", self.label)
            _update_text(spec, "unit", self.unit)
            if self.direction.currentData() != (spec.get("direction") or ""):
                _optional(spec, "direction", self.direction.currentData())
        else:
            spec["type"] = self.kind.currentText().strip()
            contract = self._contract()
            if contract != spec.get("contract"):
                _optional(spec, "contract", contract, None)
            if self.section == "outputs":
                spec["ext"] = self.ext.text()
            else:
                for key, field in (("optional", self.optional), ("multiple", self.multiple)):
                    if field.isChecked() != spec.get(key, False):
                        spec[key] = field.isChecked()
                if isinstance(raw, str) and len(spec) == 1:
                    spec = spec["type"]
        if self.original is None:
            entries[name] = spec
        else:
            entries[self.original] = spec
            if name != self.original:
                data[self.section] = {name if k == self.original else k: v for k, v in entries.items()}
        self.owner.apply_manifest(data)


class ResourcesForm(_ModuleForm):
    def __init__(self, owner):
        super().__init__(owner, "Files and resources")
        data = owner.draft.data
        self.code = _area("\n".join(data.get("code", [])), "helpers.py")
        self.field("Additional code files", self.code, "One path per line, relative to the module folder.")
        self.requires = _area("\n".join(map(_item, data.get("requires", []))), "numpy")
        self.field("Requirements", self.requires, "Informational only. List one requirement per line.")
        pins = data.get("python_lock", {})
        self.python_lock = _area("\n".join(f"{k}=={v}" for k, v in pins.items()), "numpy==2.1.0")
        self.field("Exact Python versions", self.python_lock, "One package==version per line. Checked before running.")
        self.python_lock.setEnabled(data.get("runtime", "python") == "python")
        res = data.get("resources", {})
        self.cpus = _line(str(res.get("cpus", "")), "1")
        self.gpus = _line(str(res.get("gpus", "")), "0")
        self.mem = _line(res.get("mem", ""), "2G")
        self.time = _line(res.get("time", ""), "00:10:00")
        self.pair(("CPUs", self.cpus), ("GPUs", self.gpus))
        self.pair(("Total memory", self.mem), ("Time limit", self.time))
        self.finish(self.code)

    def commit(self):
        data = deepcopy(self.owner.draft.data)
        for key, field in (("code", self.code), ("requires", self.requires)):
            raw = field.toPlainText()
            if raw != field.initial:
                _optional(data, key, [_unquote(v) for v in raw.split("\n") if v], [])
        pins = {}
        for line in self.python_lock.toPlainText().splitlines():
            if line.strip():
                name, sep, version = line.partition("==")
                name = name.strip()
                if not sep or not name or not version.strip():
                    raise ValueError("Enter each Python package as package==version.")
                if name in pins:
                    raise ValueError(f"Duplicate Python package {name!r}.")
                pins[name] = version.strip()
        if self.python_lock.toPlainText() != self.python_lock.initial:
            _optional(data, "python_lock", pins, {})
        resources = data.get("resources", {})
        for key, field in (("cpus", self.cpus), ("gpus", self.gpus), ("mem", self.mem), ("time", self.time)):
            if field.text() != str(resources.get(key, "")):
                value = field.text().strip()
                if value:
                    resources.update(normalize_resources({key: value}, where="resources"))
                else:
                    resources.pop(key, None)
        if resources:
            data["resources"] = resources
        self.owner.apply_manifest(data)
