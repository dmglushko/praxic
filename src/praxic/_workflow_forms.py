"""Dark Studio forms that apply one checked operation to a workflow draft."""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QGridLayout, QLineEdit, QPlainTextEdit, QScrollArea, QWidget

from ._studio_widgets import Picker, button, layout, text

FD = QFileDialog.Option.DontUseNativeDialog
ERRORS = (ValueError, OSError, RuntimeError, OverflowError)


def count_text(n, name, suffix="s"):
    return f"{n:,} {name}{suffix if n != 1 else ''}"


def compact(value):
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def identifier(name):
    value = re.sub("[^a-z0-9_]+", "_", name.lower()).strip("_")
    return (value if value and value[0].isalpha() else "item_" + value)[:64]


def choice(options, selected=None):
    control = Picker()
    for title, value in options:
        control.addItem(title, value)
    if selected is not None:
        control.setCurrentIndex(control.findData(selected))
    return control


class Form(QDialog):
    """Keep edits in the dialog until they pass the same checks as Python edits."""

    def __init__(self, owner, title, action="Apply"):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle(title)
        self.setMinimumWidth(405)
        self.resize(452, 0)
        box = layout(self, gap=14, margins=(23, 21, 23, 19))
        box.addWidget(text(title, "section", wrap=True))
        self.body = layout(gap=13)
        box.addLayout(self.body, 1)
        self.problem = text("", "invalid", wrap=True)
        self.problem.hide()
        box.addWidget(self.problem)
        self.actions = actions = layout(horizontal=True, gap=8)
        actions.addStretch()
        self.cancel = button("Cancel", role="quiet", action=self.reject)
        actions.addWidget(self.cancel)
        self.submit = button(action, role="primary", action=self.apply)
        self.submit.setDefault(True)
        actions.addWidget(self.submit)
        box.addLayout(actions)

    def scroll_body(self):
        """Scroll long forms while keeping the title, error and actions visible."""
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        page = QWidget()
        page.setObjectName("page")
        self.layout().removeItem(self.body)
        page.setLayout(self.body)
        self.body.setContentsMargins(2, 1, 10, 2)
        self.scroll.setWidget(page)
        self.layout().insertWidget(1, self.scroll, 1)

    def field(self, title, control, help_text=""):
        frame = QWidget()
        column = layout(frame, gap=6)
        label = text(title, "label")
        label.setBuddy(control)
        control.setAccessibleName(title)
        control.setAccessibleDescription(help_text)
        column.addWidget(label)
        column.addWidget(control)
        if help_text:
            column.addWidget(text(help_text, "caption", wrap=True))
        self.body.addWidget(frame)
        return frame

    def apply(self):
        try:
            self.commit()
        except ERRORS as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        self.accept()

    def commit(self):
        """Read-only dialogs only need to close."""


def shape_text(values):
    return ", ".join("?" if v is None else str(v) for v in values) if values else "[]"


def contract_text(spec):
    if not spec:
        return ""
    return "  ·  ".join(
        ("shape " + shape_text(value) if key == "shape" else "frame " + value if key == "frame" else value)
        for key, value in spec.items()
    )


class ContractFields:
    def _contract_fields(self):
        self.body.addWidget(text("Declared file properties", "label"))
        self.body.addWidget(text("Optional. These describe the file. Praxic checks the declaration only.",
                                 "caption", wrap=True))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(7)
        self.properties = {}
        for i, (key, name, hint) in enumerate((
            ("unit", "Unit", "m/s"), ("dtype", "Data type", "float64"),
            ("shape", "Shape", "60, 3"), ("frame", "Coordinate frame", "lab"),
        )):
            field = QLineEdit()
            field.setMaxLength(2**31 - 1)
            field.setAccessibleName(name)
            field.setPlaceholderText(hint)
            row, col = divmod(i, 2)
            label = text(name, "caption")
            label.setBuddy(field)
            grid.addWidget(label, 2 * row, col)
            grid.addWidget(field, 2 * row + 1, col)
            self.properties[key] = field
        self.body.addLayout(grid)
        self.body.addWidget(text("For shape, separate sizes with commas. Use ? for an unknown size or [] for a scalar.",
                                 "caption", wrap=True))

    def _contract(self):
        values = {k: v.text().strip() for k, v in self.properties.items() if v.text().strip()}
        if "shape" in values:
            raw = values["shape"]
            if raw == "[]":
                values["shape"] = []
            else:
                try:
                    values["shape"] = [None if value.strip() == "?" else int(value) for value in raw.split(",")]
                except ValueError:
                    raise ValueError("Shape needs positive sizes, ? or [].") from None
        return values or None


class AddFile(ContractFields, Form):
    def __init__(self, owner, *, module, existing=None):
        title = "Add module" if module else "Edit input file" if existing else "Add input file"
        super().__init__(owner, title, "Apply" if existing else "Add")
        self.existing = existing
        self.module = module
        self.path = QLineEdit()
        self.path.setPlaceholderText("module.json" if module else "data/observations.csv")
        self.path.setAccessibleName("Path inside the workflow folder")
        row = layout(horizontal=True, gap=6)
        row.addWidget(self.path, 1)
        self.browse = button("Browse…", action=self.choose_file)
        self.browse.setAutoDefault(False)
        row.addWidget(self.browse)
        self.body.addWidget(text("Choose " + ("a module manifest" if module else "a file") +
                                 " inside this workflow folder.", "muted", wrap=True))
        self.body.addLayout(row)
        self.name = QLineEdit()
        self.name.setPlaceholderText("e.g. estimate")
        self.field("Node name" if module else "Input name", self.name,
                   "Start with a lowercase letter. Use letters, digits and underscores.")
        if not module:
            kinds = {p.type for m in owner.draft.modules.values() for p in m.inputs.values()}
            self.kind = choice([(k, k) for k in sorted(kinds | {"file"})])
            self.kind.setEditable(True)
            self.field("File type", self.kind, "Choose a port type or enter your own, e.g. table/csv.")
            self._contract_fields()
            if existing:
                spec = owner.draft.data["inputs"][existing]
                self.path.setText(spec["path"])
                self.name.setText(existing)
                self.name.setReadOnly(True)
                self.kind.setEditText(spec["type"])
                for key, value in spec.get("contract", {}).items():
                    self.properties[key].setText(shape_text(value) if key == "shape" else value)
        self.path.setFocus()

    def choose_file(self):
        root = self.owner.draft.root
        path, _ = QFileDialog.getOpenFileName(self, "Choose a file", str(root),
                                               "Module manifest (module.json)" if self.module else "Files (*)",
                                               options=FD)
        if not path:
            return
        file = Path(path)
        self.path.setText(str(file.relative_to(root) if file.is_relative_to(root) else file))
        if not self.name.text():
            self.name.setText(identifier(file.parent.name if self.module else file.stem))
        self.name.setFocus()

    def commit(self):
        value = self.path.text().strip()
        name = self.name.text().strip()
        if not value:
            raise ValueError("Choose a file first.")
        if self.module:
            self.owner.modify("add_node", name, value, select=name)
        else:
            self.owner.modify("update_input" if self.existing else "add_input", name, value,
                              self.kind.currentText().strip(), contract=self._contract(), select=f"inputs.{name}")


class ChooseResult(Form):
    def __init__(self, owner, section, ref):
        super().__init__(owner, "Record " + ("metric" if section == "metrics" else "artifact"), "Record")
        self.section, self.ref = section, ref
        self.body.addWidget(text(ref, "mono", wrap=True))
        self.alias = QLineEdit(identifier(ref.split(".", 1)[1]))
        self.field("Result name", self.alias, "This name appears in the saved report and review protocol.")
        self.alias.selectAll()
        self.alias.setFocus()

    def commit(self):
        name = self.alias.text().strip()
        if name in self.owner.draft.data.get(self.section, {}):
            raise ValueError(f"{name!r} is already recorded. Choose another name.")
        self.owner.modify("select", self.section, name, self.ref)


class SettingForm(Form):
    """Edit a fixed value, a sweep, a shared axis or a module default."""

    def __init__(self, owner, node, key):
        super().__init__(owner, f"Edit {key}")
        self.node, self.key = node, key
        self.setting = setting = owner.draft.modules[node].settings[key]
        doc = owner.draft.data
        axes = doc.get("sweeps", {})
        settings = doc["nodes"][node].get("settings", {})
        value = settings.get(key, setting.default)
        axis = value["sweep"] if isinstance(value, dict) else None
        values = axes[axis] if axis else []
        shared = axis and sum(v == value for n in doc["nodes"].values()
                              for v in n.get("settings", {}).values()) > 1
        modes = [("Fixed value", "value"), ("Parameter sweep", "sweep")]
        if axes:
            modes.append(("Use an existing sweep", "shared"))
        modes.append(("Clear override" if setting.required else "Use module default", "default"))
        current = ("shared" if shared else "sweep" if axis else "value" if key in settings or setting.required
                   else "default")
        self.mode = choice(modes, current)
        if setting.description:
            self.body.addWidget(text(setting.description, "muted", wrap=True))
        self.field("Mode", self.mode)
        choices = setting.choices or ((False, True) if setting.type == "bool" else None)
        first = values[0] if values else value
        if choices:
            self.single = choice([(compact(v), v) for v in choices], first)
        else:
            self.single = QLineEdit("" if first is None else compact(first))
        hint = setting.type
        if setting.min is not None:
            hint += f"  ·  minimum {setting.min}"
        if setting.max is not None:
            hint += f"  ·  maximum {setting.max}"
        if choices:
            hint += "  ·  " + ", ".join(map(compact, choices))
        self.fixed = self.field("Value", self.single, hint)
        self.axis = QLineEdit(axis if axis and not shared else key)
        self.axis_row = self.field("Sweep name", self.axis)
        self.values = QPlainTextEdit()
        self.values.setMaximumHeight(116)
        self.values.setPlainText("\n".join(map(compact, values or choices or ([] if value is None else [value]))))
        self.value_row = self.field("One value per line", self.values, hint)
        self.existing = choice([(f"{k}  ·  {len(v)} values", k) for k, v in axes.items()], axis)
        self.linked = self.field("Sweep", self.existing, "Linked settings use the same choice in each branch.")
        self.default = text("You will need a value before saving." if setting.required else
                            "Module default  ·  " + ("omitted" if setting.default is None else compact(setting.default)),
                            "muted", wrap=True)
        self.body.addWidget(self.default)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        mode = self.mode.currentData()
        self.fixed.setVisible(mode == "value")
        self.axis_row.setVisible(mode == "sweep")
        self.value_row.setVisible(mode == "sweep")
        self.linked.setVisible(mode == "shared")
        self.default.setVisible(mode == "default")
        self.problem.hide()
        self.adjustSize()

    def commit(self):
        mode = self.mode.currentData()
        if mode == "default":
            self.owner.modify("clear_setting", self.node, self.key)
        elif mode == "shared":
            self.owner.modify("set_sweep", self.node, self.key, self.existing.currentData())
        elif mode == "sweep":
            values = [self.setting.parse(v) for v in self.values.toPlainText().splitlines()]
            self.owner.modify("set_sweep", self.node, self.key, self.axis.text().strip(), values)
        else:
            value = (self.setting.parse(self.single.text()) if isinstance(self.single, QLineEdit)
                     else self.single.currentData())
            self.owner.modify("set_setting", self.node, self.key, value)


class LabelForm(Form):
    def __init__(self, owner, name=None):
        super().__init__(owner, "Edit label" if name else "Add label")
        self.name = QLineEdit(name or "")
        self.name.setReadOnly(name is not None)
        self.field("Label", self.name, "Included with every branch. Keep review case names in sync.")
        old = owner.draft.data.get("labels", {}).get(name, "")
        self.kind = choice([("Text", "str"), ("Integer", "int"), ("Decimal", "float"),
                            ("Boolean", "bool")], type(old).__name__)
        self.field("Type", self.kind)
        self.value = QLineEdit(compact(old))
        self.field("Value", self.value)
        if name:
            self.value.setFocus()
            self.value.selectAll()

    def commit(self):
        from .modules import Setting
        name = self.name.text().strip()
        if not self.name.isReadOnly() and name in self.owner.draft.data.get("labels", {}):
            raise ValueError(f"{name!r} exists. Edit the existing label or choose another name.")
        value = Setting(name, self.kind.currentData()).parse(self.value.text())
        self.owner.modify("set_label", name, value)
